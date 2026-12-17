"""A notification is a pointer to something the reader may no longer be allowed to see.

It is written for whoever holds the role at the time, and roles change. Both halves are pinned here:
the inbox drops what the reader can no longer read, and one person cannot clear another's item.
"""
from __future__ import annotations

from sqlalchemy import select
from tenant_db import bound_session

from app.db.models.entities import Notification, Tenant, User


async def _ids(session):
    tenant = (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()
    finance = (await session.execute(
        select(User).where(User.email == "finance@nile.example.com"))).scalar_one()
    requester = (await session.execute(
        select(User).where(User.email == "requester@nile.example.com"))).scalar_one()
    return tenant, finance, requester


async def test_the_inbox_hides_an_approval_notice_from_a_role_that_lost_the_permission(client):
    async with bound_session(slug="nile") as session:
        tenant, finance, requester = await _ids(session)
        session.add_all([
            Notification(tenant_id=tenant.id, user_id=requester.id, kind="approval_required",
                         title="Approval required: RFQ-9", title_ar="", body="EGP 1,232,000",
                         link="/approvals", severity="warning"),
            Notification(tenant_id=tenant.id, user_id=requester.id, kind="po_created",
                         title="PO issued", title_ar="", body="", link="/purchase-orders",
                         severity="info"),
        ])
        await session.commit()
        token = (await client.post("/api/v1/auth/login",
                                   json={"email": "requester@nile.example.com",
                                         "password": "Demo!Pilot2026"})).json()["access_token"]
        headers = {"authorization": f"Bearer {token}"}
        inbox = await client.get("/api/v1/notifications", headers=headers)
        assert inbox.status_code == 200, inbox.text
        kinds = {item["kind"] for item in inbox.json()["items"]}
        assert "po_created" in kinds
        assert "approval_required" not in kinds, \
            "a requester cannot open an approval, so the inbox must not name one"
        await session.rollback()


async def test_one_person_cannot_mark_another_persons_notification_read(client):
    async with bound_session(slug="nile") as session:
        tenant, finance, requester = await _ids(session)
        note = Notification(tenant_id=tenant.id, user_id=finance.id, kind="approval_required",
                            title="Approval required: RFQ-9", title_ar="", body="", link="/approvals",
                            severity="warning")
        session.add(note)
        await session.commit()
        note_id = note.id
        token = (await client.post("/api/v1/auth/login",
                                   json={"email": "requester@nile.example.com",
                                         "password": "Demo!Pilot2026"})).json()["access_token"]
        response = await client.post(f"/api/v1/notifications/{note_id}/read",
                                     headers={"authorization": f"Bearer {token}"})
        assert response.status_code == 404, response.text
        await session.refresh(note)
        assert note.read_at is None
        await session.rollback()


async def test_a_role_removed_after_the_notification_was_written_hides_it(client):
    """The permission is taken away between the write and the read, which is the real sequence: the
    approval is raised while they hold the role, and the role is removed before they open the inbox."""
    async with bound_session(slug="nile") as session:
        tenant, finance, _requester = await _ids(session)
        session.add(Notification(tenant_id=tenant.id, user_id=finance.id, kind="approval_required",
                                 title="Approval required: RFQ-11", title_ar="",
                                 body="EGP 1,232,000", link="/approvals", severity="warning"))
        await session.commit()
        token = (await client.post("/api/v1/auth/login",
                                   json={"email": "finance@nile.example.com",
                                         "password": "Demo!Pilot2026"})).json()["access_token"]
        headers = {"authorization": f"Bearer {token}"}
        before = await client.get("/api/v1/notifications", headers=headers)
        assert any(item["kind"] == "approval_required" for item in before.json()["items"]), \
            "the person who must decide has to see it while they still hold the role"

        roles = list(finance.roles or [])
        finance.roles = [role for role in roles if role != "finance_approver"]
        await session.commit()
        try:
            after = await client.get("/api/v1/notifications", headers=headers)
            assert not any(item["kind"] == "approval_required" for item in after.json()["items"]), \
                "the role is gone, so the amount and the link it names must be gone from the inbox too"
        finally:
            # The suite shares one database, so the role goes back: a rollback would not undo the
            # commit above, and every later test that needs a finance approver would fail.
            finance.roles = roles
            await session.commit()
