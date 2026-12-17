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

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.entities import Notification, OutboxEvent, Tenant, User
from app.services import documents, email_config, email_provider, text_catalog

log = logging.getLogger("procureai.outbox")

# Only these topics are ours to deliver. `messaging.py` writes `message.sent` events *after* the message has
# already gone out through the channel provider; a consumer that dispatched those would send every supplier
# message a second time. Anything not listed here is left exactly as it was written.
HANDLED_TOPICS = ("notification.email",)

MAX_ATTEMPTS = 5
#: A queued notification that is a day old is not late, it is wrong: an approval reminder for
#: something decided last week, or a PO notice for an order already cancelled. It is expired instead of
#: delivered, so binding the workers to their tenants cannot flush a backlog at a customer.
MAX_AGE = timedelta(hours=24)
EXPIRED = "expired"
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
                    OutboxEvent.topic.in_(HANDLED_TOPICS),
                    (OutboxEvent.available_at.is_(None)) | (OutboxEvent.available_at <= now))
             .order_by(OutboxEvent.created_at).limit(limit))
    try:
        query = query.with_for_update(skip_locked=True)
    except Exception:  # noqa: BLE001 - SQLite has no row locks; the suite runs there
        pass
    return list((await session.execute(query)).scalars().all())


class Suppressed(Exception):
    """The recipient asked not to receive this: not a failure, so it is not retried."""


class Deferred(Exception):
    """Quiet hours: the message is due later, not now."""

    def __init__(self, until: datetime) -> None:
        super().__init__(f"quiet hours until {until.isoformat()}")
        self.until = until


def quiet_hours_window(prefs: dict) -> tuple[str, str] | None:
    """The recipient's quiet window as ("HH:MM", "HH:MM"), or None when they have not set one."""
    quiet = (prefs or {}).get("quiet_hours") or {}
    if not quiet.get("enabled", bool(quiet.get("start") and quiet.get("end"))):
        return None
    start, end = str(quiet.get("start", "")), str(quiet.get("end", ""))
    if not (len(start) == 5 and len(end) == 5 and start[2] == ":" and end[2] == ":"):
        return None
    return start, end


def _in_window(now_local, start: str, end: str) -> bool:  # noqa: ANN001
    current = now_local.strftime("%H:%M")
    if start <= end:
        return start <= current < end
    return current >= start or current < end  # window crosses midnight


def _window_end(now_local, start: str, end: str):  # noqa: ANN001
    hour, minute = (int(part) for part in end.split(":"))
    candidate = now_local.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate <= now_local:
        candidate = candidate + timedelta(days=1)
    return candidate


def recipient_allows(prefs: dict, key: str) -> bool:
    """Whether the recipient wants this notification by email.

    `notification_prefs` is a free-form dict written by the identity API and, until now, read by nothing, so
    the shape is defined here: {"email": false} turns email off entirely, {"kinds": {"po.sent": false}} turns
    off one notification type, and anything absent means "yes". Sending is the default because the person
    who never opened the preferences screen has not opted out.
    """
    prefs = prefs or {}
    if prefs.get("email") is False:
        return False
    kinds = prefs.get("kinds") or {}
    return kinds.get(key, True) is not False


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
    key = payload.get("key") or event.topic
    prefs = user.notification_prefs or {}
    if not recipient_allows(prefs, key):
        raise Suppressed(f"{user.email} has email notifications turned off for {key}")
    window = quiet_hours_window(prefs)
    if window is not None:
        tz_name = (prefs.get("quiet_hours") or {}).get("timezone") or getattr(tenant, "timezone", "") or "UTC"
        try:
            from zoneinfo import ZoneInfo

            zone = ZoneInfo(tz_name)
        except Exception:  # noqa: BLE001 - an unknown zone must not stop the notification
            from datetime import UTC as _UTC

            zone = _UTC
        now_local = datetime.now(zone)
        if _in_window(now_local, *window):
            raise Deferred(_window_end(now_local, *window))
    language = documents.language(tenant)
    subject, body = text_catalog.notification(language, payload.get("key") or event.topic,
                                         payload.get("values") or {}, payload.get("body") or "")
    sender = await email_config.sender_for(session, tenant)  # NotConfigured when the tenant has none
    email_provider.send(sender, to=[user.email], subject=subject, body=body,
                        reply_to=sender.reply_to)


async def expire_stale(session: AsyncSession, *, now: datetime | None = None) -> int:
    """Retire events that are too old to be worth sending. Returns how many."""
    now = now or datetime.now(UTC)
    result = await session.execute(
        update(OutboxEvent)
        .where(OutboxEvent.status.in_(("pending", "retrying")),
               OutboxEvent.created_at < now - MAX_AGE)
        .values(status=EXPIRED, last_error=f"expired: older than {MAX_AGE} and never delivered")
    )
    return int(result.rowcount or 0)


async def dispatch(session: AsyncSession, *, limit: int = 50, handler=None,
                   deadline_seconds: float | None = PASS_DEADLINE_SECONDS) -> dict:
    """One pass over the outbox. Returns counts so a worker log says what happened.

    This is the one service that commits, and only per event: the send has already left the process
    when the row is marked published, so a crash between the two would make the next pass re-send the
    whole batch. Everything else in the pass (claims, expirations) is the caller's transaction.
    tests/test_outbox_commit_boundary.py pins it with a pass that dies mid-way.
    """
    handler = handler or deliver_notification
    sent = failed = dead = deferred = 0
    expired = await expire_stale(session)
    stop_at = (time.monotonic() + deadline_seconds) if deadline_seconds else None
    for event in await claim(session, limit):
        if stop_at is not None and time.monotonic() > stop_at:
            deferred += 1
            continue
        try:
            await handler(session, event)
        except Suppressed as exc:
            event.status, event.last_error = "suppressed", str(exc)[:400]
            dead += 1
        except Deferred as exc:
            # Not an attempt: the recipient's quiet hours end later, so the message waits rather than fails.
            event.status, event.available_at = "retrying", exc.until.astimezone(UTC)
            deferred += 1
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
        # One commit per event, not one per pass: the send has already left the process, so a crash
        # between the send and the commit would re-send the whole batch on the next pass.
        await session.commit()
    await session.commit()
    return {"sent": sent, "retrying": failed, "dead": dead, "deferred": deferred,
            "expired": expired}
