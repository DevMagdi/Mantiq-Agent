"""Sending email as the tenant: one interface, two auth shapes, an honest "not configured".

Each tenant sends from its own mailbox on its own domain, so the configuration is per tenant and the
credential is either a password (an app password for Google Workspace, say) or an OAuth2 token
(Microsoft 365 refuses basic SMTP auth). The provider takes a credential object that can be either, and
the transport is swappable so the OAuth path can be tested at the boundary without a real identity
provider.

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


@dataclass
class SendResult:
    accepted: list[str] = field(default_factory=list)
    refused: list[str] = field(default_factory=list)
    message_id: str = ""
    response: str = ""


def build_message(*, sender: SenderConfig, to: list[str], subject: str, body: str,
                  reply_to: str = "", attachment: tuple[str, bytes, str] | None = None) -> EmailMessage:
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
    if attachment is not None:
        filename, data, mime = attachment
        maintype, _, subtype = (mime or "application/octet-stream").partition("/")
        message.add_attachment(data, maintype=maintype or "application",
                               subtype=subtype or "octet-stream", filename=filename)
    return message


def send(sender: SenderConfig, *, to: list[str], subject: str, body: str, reply_to: str = "",
         attachment: tuple[str, bytes, str] | None = None,
         transport: smtplib.SMTP | None = None) -> SendResult:
    """Send one message. Raises NotConfigured when the tenant has no sender, EmailError on refusal.

    `transport` exists so the OAuth2 auth shape can be exercised at the boundary with a recording
    fake; production always builds its own SMTP connection.
    """
    sender.assert_usable()
    if not to:
        raise EmailError("no recipient")
    message = build_message(sender=sender, to=to, subject=subject, body=body, reply_to=reply_to,
                            attachment=attachment)
    own_transport = transport is None
    client = transport
    try:
        if own_transport:
            client = (smtplib.SMTP_SSL(sender.host, sender.port, timeout=sender.timeout)
                      if sender.use_tls else smtplib.SMTP(sender.host, sender.port, timeout=sender.timeout))
            if sender.use_tls:
                client.ehlo()
        credential = sender.credential
        if credential is not None:
            if credential.kind == "password":
                client.login(credential.username, credential.password)
            else:
                # XOAUTH2 is the shape both Google and Microsoft accept for SMTP with OAuth2.
                auth = f"user={credential.username}\x01auth=Bearer {credential.access_token}\x01\x01"
                code, response = client.docmd("AUTH", "XOAUTH2 " +
                                              base64.b64encode(auth.encode()).decode())
                if code not in (235, 503):
                    raise EmailError(f"provider refused the OAuth2 credential: {code} {response!r}")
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
