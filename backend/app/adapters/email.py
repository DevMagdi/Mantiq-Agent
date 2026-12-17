"""Email adapters: the platform mailbox (real SMTP) and a recorder for tests.

Both classes speak the adapter contract in `app/adapters/base.py`, but only one of them is a transport.
`SmtpEmailProvider` hands the message to `app.services.email_provider`, the product's single SMTP
client, so a message sent through this adapter carries the same `Message-ID` the server received and
the same attachments the tenant's own mailbox would carry — the two used to be separate clients and
they disagreed (this one invented a provider id and silently dropped attachments).

`FakeEmailProvider` keeps what a test asked it to send and answers `ok=False`: nothing left the
process, and a result object may not say otherwise.
"""
from __future__ import annotations

import asyncio
import email
import imaplib
import logging
from typing import Any

from app.adapters.base import InboundMessage, SendResult, fake_id
from app.services import email_provider
from app.services.email_provider import EmailCredential, EmailError, SenderConfig

log = logging.getLogger("procureai.adapters.email")


class FakeEmailProvider:
    """An in-memory recorder for tests and offline runs. Not a transport, and it says so."""

    name = "fake"

    def __init__(self) -> None:
        self.outbox: list[dict[str, Any]] = []
        self.inbox: list[InboundMessage] = []

    async def send(self, *, to: str, subject: str, body: str, html: str = "",
                   attachments: list[dict[str, Any]] | None = None,
                   reply_to: str = "") -> SendResult:
        # The recording is useful (a test can inspect what would have gone out); the result is not
        # delivery. `ok=True` here is what let a fake adapter read as "sent" on every screen.
        self.outbox.append({
            "to": to, "subject": subject, "body": body, "html": html,
            "attachments": attachments or [], "reply_to": reply_to,
        })
        return SendResult(ok=False, provider_message_id="",
                          error="the fake email adapter is not a transport: nothing was delivered")

    async def poll_inbox(self, limit: int = 25) -> list[InboundMessage]:
        items, self.inbox = self.inbox[:limit], self.inbox[limit:]
        return items

    # --- test helper -----------------------------------------------------
    def queue_inbound(self, *, sender: str, subject: str, body: str,
                      attachments: list[dict[str, Any]] | None = None, in_reply_to: str = "") -> InboundMessage:
        msg = InboundMessage(
            channel="email", external_id=fake_id("in", sender, subject, body[:32]), sender=sender,
            subject=subject, body=body, attachments=attachments or [], in_reply_to=in_reply_to,
            received_at="",
        )
        self.inbox.append(msg)
        return msg

    def clear(self) -> None:
        self.outbox.clear()
        self.inbox.clear()


class SmtpEmailProvider:
    """Real SMTP send + IMAP poll (Microsoft 365 / Gmail / any provider).

    The send path is `email_provider.send`, the same client the purchase order and the notification
    outbox use. The address, the credential, the `Message-ID` and every attachment therefore match
    what a recipient's server actually received.
    """

    name = "smtp"

    def __init__(self, host: str, port: int, user: str, password: str, sender: str,
                 imap_host: str | None = None, *, use_tls: bool | None = None,
                 from_name: str = "") -> None:
        self.host = host
        self.port = int(port)
        self.user = user
        self.password = password
        self.sender = sender
        self.from_name = from_name
        self.imap_host = imap_host or host
        # One rule for the whole product: `email_provider.default_use_tls` (TLS everywhere except the
        # conventional plaintext ports, 25 and 1025).
        self.use_tls = (email_provider.default_use_tls(self.port)
                        if use_tls is None else bool(use_tls))

    def sender_config(self) -> SenderConfig:
        credential = (EmailCredential(kind="password", username=self.user, password=self.password)
                      if self.user else None)
        return SenderConfig(host=self.host, port=self.port, from_address=self.sender,
                            from_name=self.from_name, use_tls=self.use_tls, credential=credential)

    def _send_sync(self, to: str, subject: str, body: str, html: str, reply_to: str,
                   attachments: list[dict[str, Any]] | None) -> SendResult:
        files = [(str(item.get("filename") or "attachment"),
                  item.get("data") or b"",
                  str(item.get("mime") or "application/octet-stream"))
                 for item in (attachments or [])]
        try:
            result = email_provider.send(self.sender_config(), to=[to], subject=subject, body=body,
                                         html=html, reply_to=reply_to, attachments=files or None)
        except EmailError as exc:
            return SendResult(ok=False, error=str(exc)[:300])
        return SendResult(ok=True, provider_message_id=result.message_id,
                          raw={"response": result.response, "refused": result.refused})

    async def send(self, *, to: str, subject: str, body: str, html: str = "",
                   attachments: list[dict[str, Any]] | None = None,
                   reply_to: str = "") -> SendResult:
        return await asyncio.to_thread(self._send_sync, to, subject, body, html, reply_to, attachments)

    async def verify(self) -> tuple[bool, str]:
        return await asyncio.to_thread(email_provider.verify, self.sender_config())

    def _poll_sync(self, limit: int) -> list[InboundMessage]:
        out: list[InboundMessage] = []
        try:
            with imaplib.IMAP4_SSL(self.imap_host) as imap:
                imap.login(self.user, self.password)
                imap.select("INBOX")
                _typ, data = imap.search(None, "UNSEEN")
                ids = (data[0] or b"").split()[-limit:]
                for msg_id in ids:
                    _typ, payload = imap.fetch(msg_id, "(RFC822)")
                    if not payload or not isinstance(payload[0], tuple):
                        continue
                    parsed = email.message_from_bytes(payload[0][1])
                    body = ""
                    attachments: list[dict[str, Any]] = []
                    for part in parsed.walk():
                        ctype = part.get_content_type()
                        if ctype == "text/plain" and not part.get_filename():
                            body += part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8", "ignore")
                        elif part.get_filename():
                            attachments.append({
                                "filename": part.get_filename(),
                                "content": part.get_payload(decode=True),
                                "mime": ctype,
                            })
                    out.append(InboundMessage(
                        channel="email", external_id=parsed.get("Message-ID", str(msg_id)),
                        sender=parsed.get("From", ""), subject=parsed.get("Subject", ""), body=body,
                        attachments=attachments, in_reply_to=parsed.get("In-Reply-To", ""),
                    ))
                    imap.store(msg_id, "+FLAGS", "\\Seen")
        except Exception:  # pragma: no cover - network dependent
            return out
        return out

    async def poll_inbox(self, limit: int = 25) -> list[InboundMessage]:
        return await asyncio.to_thread(self._poll_sync, limit)
