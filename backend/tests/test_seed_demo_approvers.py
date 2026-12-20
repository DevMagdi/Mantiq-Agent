"""The demo seeds a second procurement manager, so the award path is not a dead end.

The product refuses to let the person who raised or bought a request approve its award. With one
procurement manager in the demo, anyone who walks the demo to the award step hits that rule and stops
there: the buyer cannot approve, and there is nobody else. The seed therefore carries two people with
that role, and this test proves the second one exists and can sign in to the approval inbox.
"""
from __future__ import annotations

from sqlalchemy import select

from app.db.models.entities import Tenant, User
from tenant_db import bound_session

SECOND_MANAGER = "manager2@nile.example.com"


async def _managers() -> list[User]:
    async with bound_session(slug="nile") as session:
        tenant = (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()
        rows = (await session.execute(select(User).where(User.tenant_id == tenant.id))).scalars().all()
    return [user for user in rows if "procurement_manager" in (user.roles or [])]


async def test_the_demo_has_two_procurement_managers():
    managers = await _managers()
    assert len(managers) >= 2, "one manager makes the demo's award step impossible to complete"
    assert any(user.email == SECOND_MANAGER for user in managers), (
        "the second manager must be a seeded account a prospect can sign in with")


async def test_the_second_manager_can_sign_in_and_open_the_approval_inbox(client):
    login = await client.post("/api/v1/auth/login",
                              json={"email": SECOND_MANAGER, "password": "Demo!Pilot2026"})
    assert login.status_code == 200, login.text
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    inbox = await client.get("/api/v1/approvals", headers=headers)
    assert inbox.status_code == 200, inbox.text
    assert "items" in inbox.json()
