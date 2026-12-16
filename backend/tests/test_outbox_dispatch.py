"""The outbox consumer: a queued notification leaves the process, and a failure is retried, not lost."""
from __future__ import annotations

import asyncore
import smtpd
import threading
import uuid
import email
from datetime import UTC, datetime
from email.header import decode_header

import pytest
from sqlalchemy import select

from app.db.models.entities import OutboxEvent, Tenant, User
from app.db.session import SessionLocal
from app.services import email_config, email_provider, outbox_dispatch


class _Sink(smtpd.SMTPServer):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.messages: list[bytes] = []

    def process_message(self, peer, mailfrom, rcpttos, data, **kwargs):  # noqa: ANN001
        self.messages.append(data)
        return None


@pytest.fixture()
def sink():
    server = _Sink(("127.0.0.1", 0), None)
    host, port = server.socket.getsockname()[:2]
    threading.Thread(target=asyncore.loop, kwargs={"timeout": 0.2}, daemon=True).start()
    try:
        yield server, host, port
    finally:
        server.close()


async def _tenant(session, host: str | None = None, port: int = 25):
    tenant = (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()
    from app.db.models.entities import TenantEmailConfig
    for row in (await session.execute(select(TenantEmailConfig))).scalars().all():
        await session.delete(row)
    await session.flush()
    if host:
        await email_config.save(session, tenant, host=host, port=port, from_address="buyer@nile.example.com",
                                from_name="شركة النيل", username="", secret="", use_tls=False)
    user = (await session.execute(select(User).where(User.email != ""))).scalars().first()
    assert user is not None
    return tenant, user


def _event(tenant, user) -> OutboxEvent:
    return OutboxEvent(tenant_id=tenant.id, topic="notification.email", status="pending", attempts=0,
                       payload={"user_id": user.id, "key": "po.sent",
                                "values": {"reference": "PO-1", "supplier": "Delta", "recipient": "sales@delta.example.com"}})


async def test_a_queued_notification_is_emailed_and_marked_published(sink):
    server, host, port = sink
    async with SessionLocal() as session:
        tenant, user = await _tenant(session, host, port)
        event = _event(tenant, user)
        session.add(event)
        await session.commit()
        counts = await outbox_dispatch.dispatch(session)
        assert counts["sent"] == 1, counts
        await session.refresh(event)
        assert event.status == "published" and event.published_at is not None
        assert event.attempts == 0
    assert len(server.messages) == 1, "the notification never reached the SMTP server"
    raw = server.messages[0]
    assert user.email.encode() in raw
    message = email.message_from_bytes(raw)
    subject = "".join(part.decode(enc or "utf-8") if isinstance(part, bytes) else part
                      for part, enc in decode_header(message["Subject"]))
    assert subject == "تم إرسال أمر شراء إلى المورد", subject
    body = message.get_payload(decode=True).decode("utf-8")
    assert "PO-1" in body and "Delta" in body, body


async def test_a_failed_send_is_retried_with_backoff_and_not_sent_twice(sink):
    server, host, port = sink
    async with SessionLocal() as session:
        tenant, user = await _tenant(session, host, port)
        event = _event(tenant, user)
        session.add(event)
        await session.commit()

        async def explode(session, event):  # noqa: ANN001
            raise email_provider.EmailError("connection refused")

        counts = await outbox_dispatch.dispatch(session, handler=explode)
        assert counts["retrying"] == 1, counts
        await session.refresh(event)
        assert event.status == "retrying" and event.attempts == 1
        assert event.available_at is not None and event.available_at > datetime.now(UTC)
        assert "connection refused" in event.last_error
        # The same pass over the outbox does not pick it up again before its backoff expires.
        again = await outbox_dispatch.dispatch(session, handler=explode)
        assert again == {"sent": 0, "retrying": 0, "dead": 0}, again
        await session.refresh(event)
        assert event.attempts == 1


async def test_attempts_are_capped_and_the_event_goes_dead(sink):
    server, host, port = sink
    async with SessionLocal() as session:
        tenant, user = await _tenant(session, host, port)
        event = _event(tenant, user)
        event.attempts = outbox_dispatch.MAX_ATTEMPTS - 1
        session.add(event)
        await session.commit()

        async def explode(session, event):  # noqa: ANN001
            raise email_provider.EmailError("still down")

        counts = await outbox_dispatch.dispatch(session, handler=explode)
        assert counts["dead"] == 1, counts
        await session.refresh(event)
        assert event.status == "dead" and event.attempts == outbox_dispatch.MAX_ATTEMPTS


async def test_a_tenant_without_a_sender_goes_dead_with_the_reason_instead_of_retrying():
    async with SessionLocal() as session:
        tenant, user = await _tenant(session, None)
        event = _event(tenant, user)
        session.add(event)
        await session.commit()
        counts = await outbox_dispatch.dispatch(session)
        assert counts["dead"] == 1, counts
        await session.refresh(event)
        assert event.status == "dead" and "not configured" in event.last_error
        assert event.attempts == 0


async def test_an_english_tenant_gets_the_english_template():
    from app.services import notifications
    subject, body = notifications.render("en", "budget.override",
                                         {"reference": "PR-7", "amount": "12,000 EGP"})
    assert subject == "A budget override was granted"
    assert "PR-7" in body and "12,000 EGP" in body
    ar_subject, ar_body = notifications.render("ar", "budget.override",
                                              {"reference": "PR-7", "amount": "12,000 EGP"})
    assert ar_subject != subject and "PR-7" in ar_body
    # An unknown key still produces a readable message rather than an empty one.
    subject, body = notifications.render("ar", "something.new", body="نص")
    assert subject and "نص" in body
