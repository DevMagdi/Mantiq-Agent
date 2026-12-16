"""The outbox consumer: what turns a queued notification into a message that leaves the process.

`notify` writes a Notification and an outbox event; nothing read the outbox, so an approver only found
out about an approval by opening the screen. This consumer reads the outbox, sends the email through the
tenant's own sender, and records the outcome:

* success  -> status `published`, `published_at` set, attempts left as they were;
* failure  -> attempts + 1, a backoff delay before the next attempt, and `dead` after MAX_ATTEMPTS so a
              broken configuration is visible instead of retried for ever;
* no sender -> the event is marked `dead` with the reason, because retrying a tenant that has not
              configured email will never succeed.
"""
from __future__ import annotations

import logging
import time
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.entities import Notification, OutboxEvent, Tenant, User
from app.services import documents, email_config, email_provider, notifications

log = logging.getLogger("procureai.outbox")

MAX_ATTEMPTS = 5
# A pass stops claiming new events after this long and leaves the rest pending for the next pass, so one
# slow mail server cannot turn a pass into an hour of silence. With SMTP_TIMEOUT_SECONDS at 20 this is
# three hanging sends; anything still queued is picked up on the next fire.
PASS_DEADLINE_SECONDS = 60
BACKOFF_SECONDS = (60, 300, 900, 3600, 7200)  # one step per attempt


def _next_attempt(attempts: int) -> datetime:
    delay = BACKOFF_SECONDS[min(max(attempts - 1, 0), len(BACKOFF_SECONDS) - 1)]
    return datetime.now(UTC) + timedelta(seconds=delay)


async def claim(session: AsyncSession, limit: int = 50) -> list[OutboxEvent]:
    """Events that are due now. Locked with SKIP LOCKED so two workers do not send the same one."""
    now = datetime.now(UTC)
    query = (select(OutboxEvent)
             .where(OutboxEvent.status.in_(("pending", "retrying")),
                    (OutboxEvent.available_at.is_(None)) | (OutboxEvent.available_at <= now))
             .order_by(OutboxEvent.created_at).limit(limit))
    try:
        query = query.with_for_update(skip_locked=True)
    except Exception:  # noqa: BLE001 - SQLite has no row locks; the suite runs there
        pass
    return list((await session.execute(query)).scalars().all())


async def deliver_notification(session: AsyncSession, event: OutboxEvent) -> None:
    """Email one notification to the person it is for, in the tenant's language."""
    tenant = (await session.execute(
        select(Tenant).where(Tenant.id == event.tenant_id))).scalar_one()
    payload = event.payload or {}
    user = None
    if payload.get("user_id"):
        user = (await session.execute(
            select(User).where(User.id == payload["user_id"]))).scalar_one_or_none()
    if user is None and payload.get("notification_id"):
        note = (await session.execute(
            select(Notification).where(Notification.id == payload["notification_id"]))).scalar_one_or_none()
        if note is not None and note.user_id:
            user = (await session.execute(
                select(User).where(User.id == note.user_id))).scalar_one_or_none()
    if user is None or not (user.email or "").strip():
        raise email_provider.EmailError("the notification has no recipient with an email address")
    language = documents.language(tenant)
    subject, body = notifications.render(language, payload.get("key") or event.topic,
                                         payload.get("values") or {}, payload.get("body") or "")
    sender = await email_config.sender_for(session, tenant)  # NotConfigured when the tenant has none
    email_provider.send(sender, to=[user.email], subject=subject, body=body,
                        reply_to=sender.reply_to)


async def dispatch(session: AsyncSession, *, limit: int = 50, handler=None,
                   deadline_seconds: float | None = PASS_DEADLINE_SECONDS) -> dict:
    """One pass over the outbox. Returns counts so a worker log says what happened."""
    handler = handler or deliver_notification
    sent = failed = dead = deferred = 0
    stop_at = (time.monotonic() + deadline_seconds) if deadline_seconds else None
    for event in await claim(session, limit):
        if stop_at is not None and time.monotonic() > stop_at:
            deferred += 1
            continue
        try:
            await handler(session, event)
        except email_provider.NotConfigured as exc:
            # Retrying cannot fix a tenant that has not configured email: say so and stop.
            event.status, event.last_error = "dead", str(exc)[:400]
            dead += 1
        except Exception as exc:  # noqa: BLE001 - any provider failure is a retryable event
            event.attempts = (event.attempts or 0) + 1
            event.last_error = str(exc)[:400]
            if event.attempts >= MAX_ATTEMPTS:
                event.status, dead = "dead", dead + 1
            else:
                event.status, event.available_at, failed = "retrying", _next_attempt(event.attempts), failed + 1
        else:
            event.status, event.published_at = "published", datetime.now(UTC)
            sent += 1
        await session.flush()
    await session.commit()
    return {"sent": sent, "retrying": failed, "dead": dead, "deferred": deferred}
