"""What actually sends a tenant's email — and what to record when nothing can.

The product has one SMTP client (`app.services.email_provider`) and this module is the only place that
decides which mailbox it speaks for:

1. the tenant's own sender (`/admin/email-config`, `TenantEmailConfig`) — the normal case, and the
   only one a buyer configures;
2. the deployment's mailbox (`EMAIL_PROVIDER=smtp` with `SMTP_HOST`/`SMTP_FROM`) — for a deployment
   that sends on behalf of tenants that have not set one up;
3. nothing. Then the answer is `not_configured`: no message was attempted, and no row may claim one
   was. A fake adapter is never a transport here, whatever the environment.

`deliver()` returns a :class:`DeliveryAttempt` instead of raising, because every caller has to store
the outcome: a supplier message that was not accepted by a server is a fact about the row, not an
exception to log.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.core.config import settings
from app.core.providers import FAKE_PROVIDERS
from app.db.models.entities import Tenant
from app.services import email_config, email_provider
from app.services.email_provider import EmailCredential, EmailError, NotConfigured, SenderConfig

log = logging.getLogger("procureai.email_delivery")

#: The three outcomes a delivery attempt can have. `sent` means a server accepted the message for
#: delivery; it is not a receipt, and nothing here claims one.
SENT = "sent"
FAILED = "failed"
NOT_CONFIGURED = "not_configured"
OUTCOMES = (SENT, FAILED, NOT_CONFIGURED)

#: Where the transport came from, recorded with the attempt so a row can be explained later.
TENANT_TRANSPORT = "tenant_smtp"
PLATFORM_TRANSPORT = "platform_smtp"

NO_SENDER = ("No email mailbox is configured, so nothing was sent. Set the sender under "
             "Settings → Email: host, port, from address and credential.")


@dataclass
class DeliveryAttempt:
    """One attempt, with the server's own answer kept for the screen."""

    outcome: str
    transport: str = ""
    from_address: str = ""
    to: list[str] = field(default_factory=list)
    provider_message_id: str = ""
    response: str = ""
    error: str = ""
    at: str = ""

    @property
    def ok(self) -> bool:
        return self.outcome == SENT

    def as_dict(self) -> dict:
        return {"outcome": self.outcome, "transport": self.transport, "from": self.from_address,
                "to": list(self.to), "provider_message_id": self.provider_message_id,
                "response": self.response, "error": self.error, "at": self.at}


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _platform_sender() -> SenderConfig | None:
    """The deployment's mailbox, when it has one. Never a fake adapter."""
    provider = (settings.email_provider or "").lower()
    if provider in FAKE_PROVIDERS or not (settings.smtp_host or "").strip():
        return None
    if not (settings.smtp_from or "").strip():
        return None
    credential = None
    if (settings.smtp_user or "").strip():
        if not (settings.smtp_password or "").strip():
            # Half a credential is not a mailbox: the send would fail inside the client, after the
            # screen had already said email was configured.
            return None
        credential = EmailCredential(kind="password", username=settings.smtp_user,
                                     password=settings.smtp_password)
    tls = (bool(settings.smtp_use_tls) if settings.smtp_use_tls is not None
           else email_provider.default_use_tls(settings.smtp_port))
    return SenderConfig(host=settings.smtp_host, port=int(settings.smtp_port),
                        from_address=settings.smtp_from, credential=credential, use_tls=tls)


async def sender_for(session: AsyncSession, tenant: Tenant) -> tuple[SenderConfig, str]:
    """(sender, transport). Raises NotConfigured with a message a buyer can act on."""
    try:
        return await email_config.sender_for(session, tenant), TENANT_TRANSPORT
    except NotConfigured:
        pass
    platform = _platform_sender()
    if platform is not None:
        return platform, PLATFORM_TRANSPORT
    raise NotConfigured(NO_SENDER)


async def state(session: AsyncSession, tenant: Tenant) -> dict:
    """Whether email can leave at all right now, for the screen that has to say so."""
    try:
        sender, transport = await sender_for(session, tenant)
    except NotConfigured as exc:
        return {"configured": False, "transport": "", "from_address": "", "reason": str(exc)}
    return {"configured": True, "transport": transport, "from_address": sender.from_address,
            "reason": ""}


async def deliver(session: AsyncSession, tenant: Tenant, *, to: str, subject: str, body: str,
                  html: str = "", reply_to: str = "",
                  attachments: list[dict] | None = None) -> DeliveryAttempt:
    """Attempt one send and report what happened. Never raises for a provider failure."""
    try:
        sender, transport = await sender_for(session, tenant)
    except NotConfigured as exc:
        return DeliveryAttempt(outcome=NOT_CONFIGURED, to=[to], error=str(exc), at=_now())
    files: list[tuple[str, bytes, str]] = []
    for item in attachments or []:
        filename = str(item.get("filename") or "attachment")
        data = item.get("data") or b""
        files.append((filename, data if isinstance(data, bytes) else bytes(data),
                      str(item.get("mime") or "application/octet-stream")))
    try:
        # smtplib is blocking: a conversation can take the whole timeout, and running it on the event
        # loop stalls every other request on the worker for that long.
        result = await run_in_threadpool(
            email_provider.send, sender, to=[to], subject=subject, body=body, html=html,
            reply_to=reply_to or sender.reply_to, attachments=files or None,
        )
    except (EmailError, ValueError) as exc:
        # ValueError covers a credential the client refuses to build; it is a failed attempt, not a
        # crash that loses the row.
        log.warning("email delivery failed via %s: %s", transport, str(exc)[:200])
        return DeliveryAttempt(outcome=FAILED, transport=transport,
                               from_address=sender.from_address, to=[to],
                               error=str(exc)[:300], at=_now())
    return DeliveryAttempt(outcome=SENT, transport=transport, from_address=sender.from_address,
                           to=list(result.accepted or [to]), provider_message_id=result.message_id,
                           response=result.response, at=_now())
