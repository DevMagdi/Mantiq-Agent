"""Sending email as the tenant: one interface, two auth shapes, an honest "not configured".

Each tenant sends from its own mailbox on its own domain, so the configuration is per tenant and the
credential is either a password (an app password for Google Workspace, say) or an OAuth2 token
(Microsoft 365 refuses basic SMTP auth). The provider takes a credential object that can be either, and
the transport is swappable so the OAuth path can be tested at the boundary without a real identity
provider.

This is the product's only SMTP client: the purchase-order send, the notification outbox and the
supplier (RFQ) messages all leave through `send()` here, so "email is configured" means one thing.

Nothing here holds a secret in plain text: the caller passes a credential it decrypted for this send,
and the provider never logs it.
"""
from __future__ import annotations

import base64
import smtplib
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import formataddr, make_msgid


class EmailError(RuntimeError):
    """Sending failed, with the provider's own words kept for the admin screen."""


class NotConfigured(EmailError):
    """This tenant has no sender configured. Never a silent skip."""


@dataclass(frozen=True)
class EmailCredential:
    """A credential shape the provider accepts: a password or an OAuth2 access token."""

    kind: str  # "password" | "oauth2"
    username: str
    password: str = ""
    access_token: str = ""

    def __post_init__(self) -> None:
        if self.kind not in {"password", "oauth2"}:
            raise ValueError(f"unknown credential kind {self.kind!r}")
        if self.kind == "password" and not self.password:
            raise ValueError("a password credential needs a password")
        if self.kind == "oauth2" and not self.access_token:
            raise ValueError("an oauth2 credential needs an access token")


# How long one SMTP conversation may take before the send is abandoned. A hanging mail server is bounded
# by this, not left to hold a worker for ever: 20 seconds to connect, greet, authenticate and hand over the
# message. Named here so the bound is a number in the code rather than a claim in a report.
SMTP_TIMEOUT_SECONDS = 20

#: Implicit TLS port. Every other TLS port (587, 2525) negotiates STARTTLS instead.
IMPLICIT_TLS_PORT = 465

#: Ports conventionally spoken in the clear: 25 for a relay that does its own policy, 1025 for the
#: local development mailbox. Everywhere else the default is TLS, because a mailbox password must not
#: cross the network in the clear because someone left a port at its default.
PLAINTEXT_PORTS = (25, 1025)


def default_use_tls(port: int) -> bool:
    """TLS unless the port is one of the conventional plaintext ones."""
    return int(port) not in PLAINTEXT_PORTS


@dataclass(frozen=True)
class SenderConfig:
    """The tenant's sender: its own mailbox, its own domain."""

    host: str
    port: int
    from_address: str
    from_name: str = ""
    use_tls: bool = True
    reply_to: str = ""
    credential: EmailCredential | None = None
    timeout: int = SMTP_TIMEOUT_SECONDS

    def assert_usable(self) -> None:
        if not (self.host or "").strip() or not (self.from_address or "").strip():
            raise NotConfigured("email is not configured for this tenant")

    @property
    def tls_mode(self) -> str:
        """`ssl` on 465, `starttls` everywhere else, `none` only when TLS was turned off on purpose.

        STARTTLS is negotiated *and required*: a server that does not offer it fails the send rather
        than quietly taking the mailbox password over a cleartext connection.
        """
        if not self.use_tls:
            return "none"
        return "ssl" if int(self.port) == IMPLICIT_TLS_PORT else "starttls"


@dataclass
class SendResult:
    accepted: list[str] = field(default_factory=list)
    refused: list[str] = field(default_factory=list)
    message_id: str = ""
    response: str = ""


def build_message(*, sender: SenderConfig, to: list[str], subject: str, body: str,
                  reply_to: str = "", html: str = "",
                  attachment: tuple[str, bytes, str] | None = None,
                  attachments: list[tuple[str, bytes, str]] | None = None) -> EmailMessage:
    """A message with the tenant as From, the person who triggered it as Reply-To."""
    message = EmailMessage()
    message["From"] = formataddr((sender.from_name or "", sender.from_address))
    message["To"] = ", ".join(to)
    reply = reply_to or sender.reply_to
    if reply:
        message["Reply-To"] = reply
    message["Subject"] = subject
    message["Message-ID"] = make_msgid(domain=sender.from_address.split("@")[-1] or None)
    message.set_content(body)
    if html:
        message.add_alternative(html, subtype="html")
    every: list[tuple[str, bytes, str]] = list(attachments or [])
    if attachment is not None:
        every.append(attachment)
    for filename, data, mime in every:
        maintype, _, subtype = (mime or "application/octet-stream").partition("/")
        message.add_attachment(data, maintype=maintype or "application",
                               subtype=subtype or "octet-stream", filename=filename)
    return message


def _connect(sender: SenderConfig) -> smtplib.SMTP:
    """Open the conversation the sender asked for: implicit TLS, STARTTLS, or (tests only) plaintext."""
    mode = sender.tls_mode
    if mode == "ssl":
        return smtplib.SMTP_SSL(sender.host, sender.port, timeout=sender.timeout)
    client = smtplib.SMTP(sender.host, sender.port, timeout=sender.timeout)
    if mode == "starttls":
        client.ehlo()
        # Raises SMTPNotSupportedError when the server does not offer STARTTLS; the caller turns that
        # into an EmailError, so the message is never handed over in the clear.
        client.starttls()
        client.ehlo()
    return client


def _authenticate(client: smtplib.SMTP, credential: EmailCredential | None) -> None:
    if credential is None:
        return
    if credential.kind == "password":
        client.login(credential.username, credential.password)
        return
    # XOAUTH2 is the shape both Google and Microsoft accept for SMTP with OAuth2.
    auth = f"user={credential.username}\x01auth=Bearer {credential.access_token}\x01\x01"
    code, response = client.docmd("AUTH", "XOAUTH2 " + base64.b64encode(auth.encode()).decode())
    if code not in (235, 503):
        raise EmailError(f"provider refused the OAuth2 credential: {code} {response!r}")


def send(sender: SenderConfig, *, to: list[str], subject: str, body: str, reply_to: str = "",
         html: str = "", attachment: tuple[str, bytes, str] | None = None,
         attachments: list[tuple[str, bytes, str]] | None = None,
         transport: smtplib.SMTP | None = None) -> SendResult:
    """Send one message. Raises NotConfigured when the tenant has no sender, EmailError on refusal.

    `transport` exists so the OAuth2 auth shape can be exercised at the boundary with a recording
    fake; production always builds its own SMTP connection.
    """
    sender.assert_usable()
    if not to:
        raise EmailError("no recipient")
    message = build_message(sender=sender, to=to, subject=subject, body=body, reply_to=reply_to,
                            html=html, attachment=attachment, attachments=attachments)
    own_transport = transport is None
    client = transport
    try:
        if own_transport:
            client = _connect(sender)
        _authenticate(client, sender.credential)
        refused = client.send_message(message)
    except (smtplib.SMTPException, OSError) as exc:
        raise EmailError(str(exc)) from exc
    finally:
        if own_transport and client is not None:
            try:
                client.quit()
            except (smtplib.SMTPException, OSError):
                pass
    return SendResult(accepted=to, refused=list(refused or []),
                      message_id=message["Message-ID"], response="accepted")


def verify(sender: SenderConfig) -> tuple[bool, str]:
    """Connect, greet, negotiate TLS, authenticate and NOOP — without sending a message.

    The integrations screen and the RFQ banner use this to answer "is the mailbox actually reachable",
    and it reports the server's own words instead of a guess.
    """
    try:
        sender.assert_usable()
        client = _connect(sender)
    except NotConfigured as exc:
        return False, str(exc)
    except Exception as exc:  # noqa: BLE001 - a probe reports, it never raises
        return False, f"{type(exc).__name__}: {exc}"[:300]
    try:
        _authenticate(client, sender.credential)
        code, _response = client.noop()
        return True, f"SMTP {sender.host}:{sender.port} reachable ({sender.tls_mode}, {code})"
    except Exception as exc:  # noqa: BLE001 - the probe must report, never raise
        return False, f"{type(exc).__name__}: {exc}"[:300]
    finally:
        try:
            client.quit()
        except (smtplib.SMTPException, OSError):
            pass
