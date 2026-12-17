"""Marking a notification read is the recipient's act, not anyone's in the tenant.

``POST /notifications/{id}/read`` filtered by tenant only, so any authenticated user who learned a
colleague's notification id could mark it read — the id travels in URLs, in logs and in the link field
of notifications themselves. The route now accepts the caller's own notifications and the tenant-wide
ones (``user_id`` null), which is exactly what the list already shows.
"""
from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from tenant_db import bound_session

from app.db.models.entities import Notification, Tenant, User


async def _nile_users() -> tuple[Tenant, User, User]:
    async with bound_session(slug="nile") as session:
        tenant = (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()
        users = (await session.execute(
            select(User).where(User.tenant_id == tenant.id).order_by(User.created_at)
        )).scalars().all()
        return tenant, users[0], users[-1]


async def _notification(tenant_id: str, user_id: str | None) -> str:
    async with bound_session(tenant_id) as session:
        row = Notification(tenant_id=tenant_id, user_id=user_id, kind="test",
                           title=f"Fixture {uuid.uuid4().hex[:6]}",
                           created_at=datetime.now(UTC))
        session.add(row)
        await session.commit()
        return row.id


async def _read_at(notification_id: str):
    async with bound_session(slug="nile") as session:
        return (await session.execute(
            select(Notification.read_at).where(Notification.id == notification_id)
        )).scalar_one()


async def test_a_colleagues_notification_cannot_be_marked_read(client, manager):
    tenant, owner, other = await _nile_users()
    notification_id = await _notification(tenant.id, owner.id)
    # `manager` is a different user in the same tenant.
    response = await client.post(f"/api/v1/notifications/{notification_id}/read",
                                 headers=manager["headers"])
    assert response.status_code == 404, response.text
    assert await _read_at(notification_id) is None


async def test_the_recipients_own_notification_can_be_marked_read(client, manager):
    tenant, _owner, _other = await _nile_users()
    me = (await client.get("/api/v1/auth/me", headers=manager["headers"])).json()
    notification_id = await _notification(tenant.id, me["id"])
    response = await client.post(f"/api/v1/notifications/{notification_id}/read",
                                 headers=manager["headers"])
    assert response.status_code == 200, response.text
    assert await _read_at(notification_id) is not None


async def test_a_tenant_wide_notification_can_be_marked_read_by_anyone(client, manager):
    tenant, _owner, _other = await _nile_users()
    notification_id = await _notification(tenant.id, None)
    response = await client.post(f"/api/v1/notifications/{notification_id}/read",
                                 headers=manager["headers"])
    assert response.status_code == 200, response.text
