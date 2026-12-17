"""What the consumer must refuse to do: re-send a sent message, or ignore the recipient's wishes.

`messaging.py` writes `message.sent` events after the message has already gone out; a consumer that read
those would send every supplier message twice. And `notification_prefs` is written by the identity API but
was read by nothing, so a person who turned email off still received it. Both are pinned here.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from smtp_sink import SmtpSink
from sqlalchemy import select
from tenant_db import bound_session

from app.db.models.entities import OutboxEvent, Tenant, User
from app.services import email_config, outbox_dispatch


async def _tenant_and_user(session):
    tenant = (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()
    user = (await session.execute(select(User).where(User.email != ""))).scalars().first()
    return tenant, user


async def _configure(session, tenant, sink) -> None:  # noqa: ANN001
    await email_config.save(session, tenant, host=sink.host, port=sink.port,
                            from_address="buyer@nile.example.com", from_name="شركة النيل",
                            username="", secret="", use_tls=False)


async def test_a_message_sent_event_is_never_dispatched_again():
    with SmtpSink() as sink:
        async with bound_session(slug="nile") as session:
            tenant, user = await _tenant_and_user(session)
            await _configure(session, tenant, sink)
            event = OutboxEvent(tenant_id=tenant.id, topic="message.sent", status="pending", attempts=0,
                                payload={"message_id": "m1", "channel": "email", "supplier_id": "s1"})
            session.add(event)
            await session.commit()
            counts = await outbox_dispatch.dispatch(session)
            assert counts == {"sent": 0, "retrying": 0, "dead": 0, "deferred": 0, "expired": 0}, counts
            await session.refresh(event)
            assert event.status == "pending" and event.attempts == 0
        assert not sink.messages, "a message.sent event was delivered a second time"


async def test_a_recipient_who_turned_email_off_is_not_emailed():
    with SmtpSink() as sink:
        async with bound_session(slug="nile") as session:
            tenant, user = await _tenant_and_user(session)
            await _configure(session, tenant, sink)
            user.notification_prefs = {"email": False}
            event = OutboxEvent(tenant_id=tenant.id, topic="notification.email", status="pending",
                                attempts=0, payload={"user_id": user.id, "key": "po.sent",
                                                     "values": {"reference": "PO-1"}})
            session.add(event)
            await session.commit()
            await outbox_dispatch.dispatch(session)
            await session.refresh(event)
            assert event.status == "suppressed", event.status
            assert "turned off" in event.last_error
        assert not sink.messages, "an opted-out recipient was emailed anyway"


async def test_one_notification_kind_can_be_turned_off_on_its_own():
    with SmtpSink() as sink:
        async with bound_session(slug="nile") as session:
            tenant, user = await _tenant_and_user(session)
            await _configure(session, tenant, sink)
            user.notification_prefs = {"kinds": {"approval.pending": False}}
            event = OutboxEvent(tenant_id=tenant.id, topic="notification.email", status="pending",
                                attempts=0, payload={"user_id": user.id, "key": "approval.pending",
                                                     "values": {"reference": "PR-1"}})
            session.add(event)
            await session.commit()
            await outbox_dispatch.dispatch(session)
            await session.refresh(event)
            assert event.status == "suppressed"
        assert not sink.messages


async def test_quiet_hours_hold_the_message_until_the_window_ends():
    with SmtpSink() as sink:
        async with bound_session(slug="nile") as session:
            tenant, user = await _tenant_and_user(session)
            await _configure(session, tenant, sink)
            now = datetime.now(UTC)
            # A window that certainly contains "now", in the tenant's zone.
            start = (now - timedelta(hours=1)).strftime("%H:%M")
            end = (now + timedelta(hours=1)).strftime("%H:%M")
            user.notification_prefs = {"quiet_hours": {"enabled": True, "start": start, "end": end,
                                                       "timezone": "UTC"}}
            event = OutboxEvent(tenant_id=tenant.id, topic="notification.email", status="pending",
                                attempts=0, payload={"user_id": user.id, "key": "po.sent",
                                                     "values": {"reference": "PO-2"}})
            session.add(event)
            await session.commit()
            counts = await outbox_dispatch.dispatch(session)
            assert counts["deferred"] == 1, counts
            await session.refresh(event)
            assert event.status == "retrying" and event.attempts == 0, "quiet hours must not count as a failure"
            assert event.available_at is not None and event.available_at > now
        assert not sink.messages, "a message was sent during the recipient's quiet hours"


def test_the_quiet_window_handles_a_window_that_crosses_midnight():
    night = ("22:00", "07:00")
    assert outbox_dispatch._in_window(datetime(2026, 12, 16, 23, 30), *night)
    assert outbox_dispatch._in_window(datetime(2026, 12, 17, 6, 30), *night)
    assert not outbox_dispatch._in_window(datetime(2026, 12, 17, 12, 0), *night)
    assert outbox_dispatch.quiet_hours_window({}) is None
    assert outbox_dispatch.quiet_hours_window({"quiet_hours": {"start": "22:00", "end": "07:00"}}) == night
