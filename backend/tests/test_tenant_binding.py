"""Tenant context outside a request, and the two paths that silently did nothing without it.

Row-level security only knows which tenant a session belongs to because something told it. Inside a
request that is `api/deps.py`; a scheduled job, the outbox consumer and the CLI have no request to
inherit it from, and a session with no tenant bound reads zero rows from every tenant table. That
looks exactly like "there is no work to do", which is why it went unnoticed: the jobs ran, logged a
clean summary and changed nothing.
"""
from __future__ import annotations

import hmac
from datetime import UTC, datetime, timedelta
from hashlib import sha256

from sqlalchemy import select
from tenant_db import bind, bound_session, unbind

from app.core.config import settings
from app.db.models.entities import Notification, OutboxEvent, Tenant, User
from app.db.session import SessionLocal, active_tenant_ids, tenant_session
from app.services import common, outbox_dispatch


async def _tenant_and_user(session):
    tenant = (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()
    user = (await session.execute(select(User).where(User.email == "manager@nile.example.com"))).scalar_one()
    return tenant, user


async def test_binding_a_tenant_is_visible_to_the_session_and_can_be_released():
    async with SessionLocal() as session:
        # This test's subject is the binding itself, so it starts from a session with none.
        await unbind(session, purpose="the subject of this test is binding and releasing a session")
        await bind(session, "tenant-under-test")
        assert session.info["tenant_id"] == "tenant-under-test"
        await unbind(session, purpose="releasing the binding is the second half of this test")
        assert session.info["tenant_id"] is None


async def test_a_tenant_session_starts_bound():
    tenant_id = (await active_tenant_ids())[0]
    async with tenant_session(tenant_id) as session:
        assert session.info["tenant_id"] == tenant_id


async def test_the_worker_tenant_list_comes_from_the_unbound_tenant_table():
    ids = await active_tenant_ids()
    assert ids, "the demo tenant must be visible to a job that has to enumerate tenants"


async def test_a_notification_queues_the_email_that_announces_it():
    async with bound_session(slug="nile") as session:
        tenant, user = await _tenant_and_user(session)
        await common.notify(session, tenant_id=tenant.id, user_id=user.id, kind="approval_required",
                            title="Approval required: RFQ-1", body="An offer is ready.")
        event = (await session.execute(
            select(OutboxEvent).where(OutboxEvent.tenant_id == tenant.id,
                                      OutboxEvent.topic == "notification.email")
        )).scalars().first()
        assert event is not None, "nothing ever queued the e-mail the outbox consumer delivers"
        assert event.payload["user_id"] == user.id
        assert event.payload["key"] == "approval_required"
        note = (await session.execute(
            select(Notification).where(Notification.id == event.payload["notification_id"])
        )).scalar_one()
        assert note.title == "Approval required: RFQ-1"
        await session.rollback()


async def test_an_undelivered_event_from_last_week_expires_instead_of_arriving():
    async with bound_session(slug="nile") as session:
        tenant, user = await _tenant_and_user(session)
        stale = OutboxEvent(tenant_id=tenant.id, topic="notification.email", status="pending",
                            attempts=0, created_at=datetime.now(UTC) - timedelta(days=3),
                            payload={"user_id": user.id, "key": "po.sent"})
        fresh = OutboxEvent(tenant_id=tenant.id, topic="notification.email", status="pending",
                            attempts=0, created_at=datetime.now(UTC),
                            payload={"user_id": user.id, "key": "po.sent"})
        session.add_all([stale, fresh])
        await session.flush()
        expired = await outbox_dispatch.expire_stale(session)
        await session.flush()
        assert expired >= 1
        assert stale.status == outbox_dispatch.EXPIRED
        assert fresh.status == "pending"
        await session.rollback()


async def test_the_email_webhook_needs_its_signature_once_a_secret_is_set(client, monkeypatch):
    monkeypatch.setattr(settings, "inbound_email_secret", "relay-secret")
    body = b'{"from": "supplier@example.com", "subject": "quote", "body": "30 t rebar"}'
    unsigned = await client.post("/api/v1/inbound/email", content=body,
                                 headers={"x-tenant-slug": "nile",
                                          "content-type": "application/json"})
    assert unsigned.status_code == 401
    signed = await client.post("/api/v1/inbound/email", content=body,
                               headers={"x-tenant-slug": "nile",
                                        "content-type": "application/json",
                                        "x-inbound-signature": hmac.new(
                                            b"relay-secret", body, sha256).hexdigest()})
    assert signed.status_code == 200, signed.text
