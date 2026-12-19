"""The approval ceiling an administrator sets is the ceiling the decision path enforces.

The admin screen writes rows through `POST /limits`. Those rows are only worth a screen if the
approval chain reads them, so this test does what an auditor does: set a ceiling through the API,
then try to approve an award above it with the role that holds it, and watch the decision be refused
with a code rather than a sentence. Raising the same ceiling through the same route must then let the
same decision through, which proves the refusal came from the ceiling and not from something else.
"""
from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy import select
from tenant_db import bound_session

from app.db.models.entities import RFQ, Approval, Offer, Supplier, Tenant, User


@pytest.fixture(autouse=True)
async def _restore_approval_limits():
    """Put the tenant's ceilings back after each test.

    The suite shares one database and the other approval tests depend on the ceilings the seed
    created. Writing a ceiling is the point of this file, so the state is restored afterwards rather
    than left for the next test to trip over.
    """
    from app.db.models.entities import ApprovalLimit

    async with bound_session(slug="nile") as session:
        tenant = (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()
        snapshot = [(row.role_code, row.category_code, row.max_amount, row.currency)
                    for row in (await session.execute(
                        select(ApprovalLimit).where(ApprovalLimit.tenant_id == tenant.id)
                    )).scalars().all()]
    yield
    async with bound_session(slug="nile") as session:
        tenant = (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()
        for row in (await session.execute(
                select(ApprovalLimit).where(ApprovalLimit.tenant_id == tenant.id))).scalars().all():
            await session.delete(row)
        await session.flush()
        for role_code, category_code, max_amount, currency in snapshot:
            session.add(ApprovalLimit(tenant_id=tenant.id, role_code=role_code,
                                      category_code=category_code, max_amount=max_amount,
                                      currency=currency))
        # The fixture approvals are mine: leaving them behind would show up in another test's inbox.
        for rfq in (await session.execute(
                select(RFQ).where(RFQ.tenant_id == tenant.id, RFQ.code.like("RFQ-LIM-%")))).scalars().all():
            for approval in (await session.execute(
                    select(Approval).where(Approval.rfq_id == rfq.id))).scalars().all():
                await session.delete(approval)
            for offer in (await session.execute(
                    select(Offer).where(Offer.rfq_id == rfq.id))).scalars().all():
                await session.delete(offer)
            await session.delete(rfq)
        await session.commit()


async def _tenant() -> Tenant:
    async with bound_session(slug="nile") as session:
        return (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()


async def _pending_approval(*, role_code: str, amount: str) -> str:
    """A single-step approval waiting on `role_code`, on an RFQ somebody else owns."""
    async with bound_session(slug="nile") as session:
        tenant = (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()
        buyer = (await session.execute(
            select(User).where(User.tenant_id == tenant.id, User.email == "buyer@nile.example.com")
        )).scalar_one()
        rfq = RFQ(tenant_id=tenant.id, code=f"RFQ-LIM-{uuid.uuid4().hex[:6]}", title="Ceiling fixture",
                  status="replied", currency="EGP", buyer_id=buyer.id, deadline=datetime.now(UTC))
        session.add(rfq)
        await session.flush()
        supplier = (await session.execute(
            select(Supplier).where(Supplier.tenant_id == tenant.id).limit(1))).scalars().first()
        # The award needs an offer attached: the platform refuses to pick one by rank on its own.
        offer = Offer(tenant_id=tenant.id, rfq_id=rfq.id, supplier_id=supplier.id, currency="EGP",
                      subtotal=Decimal(amount), landed_cost_total=Decimal(amount),
                      tco_total=Decimal(amount), total_base=Decimal(amount), status="received")
        session.add(offer)
        await session.flush()
        approval = Approval(tenant_id=tenant.id, rfq_id=rfq.id, offer_id=offer.id, chain_id=None,
                            step_no=1, approver_role=role_code, status="pending",
                            amount=Decimal(amount), currency="EGP")
        session.add(approval)
        await session.commit()
        return approval.id


async def test_a_ceiling_set_through_the_api_governs_the_decision(client, admin, manager):
    approval_id = await _pending_approval(role_code="procurement_manager", amount="50000")

    # 1. The ceiling is written through the same route the screen uses.
    created = await client.post("/api/v1/limits", headers=admin["headers"],
                                json={"role_code": "procurement_manager", "category_code": None,
                                      "max_amount": "1000", "currency": "EGP"})
    assert created.status_code == 201, created.text
    listed = (await client.get("/api/v1/limits", headers=admin["headers"])).json()["items"]
    assert any(row["role_code"] == "procurement_manager" and row["max_amount"] == "1000.0000"
               for row in listed), listed

    # 2. The award is above it, so the holder of that role is refused, by code.
    refused = await client.post(f"/api/v1/approvals/{approval_id}/decide", headers=manager["headers"],
                                json={"decision": "approve", "comment": "Within budget"})
    assert refused.status_code == 422, refused.text
    body = refused.json()
    assert "APPROVAL_ABOVE_LIMIT" in (body.get("refusal_codes") or []), body
    assert body["code"] == "approval_above_limit"

    # 3. Raising the same ceiling through the same route lets the same decision through.
    raised = await client.post("/api/v1/limits", headers=admin["headers"],
                               json={"role_code": "procurement_manager", "category_code": None,
                                     "max_amount": "100000", "currency": "EGP"})
    assert raised.status_code == 201, raised.text
    decided = await client.post(f"/api/v1/approvals/{approval_id}/decide", headers=manager["headers"],
                                json={"decision": "approve", "comment": "Within budget"})
    assert decided.status_code == 200, decided.text


async def test_a_role_with_no_ceiling_cannot_approve_at_all(client, admin, finance):
    """No configured ceiling is a refusal, not a pass: an administrator must set the authority."""
    approval_id = await _pending_approval(role_code="controller", amount="10")
    async with bound_session(slug="nile") as session:
        from app.db.models.entities import ApprovalLimit

        tenant = (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()
        rows = list((await session.execute(
            select(ApprovalLimit).where(ApprovalLimit.tenant_id == tenant.id,
                                        ApprovalLimit.role_code == "controller"))).scalars().all())
        for row in rows:
            await session.delete(row)
        await session.commit()

    auditor_login = await client.post("/api/v1/auth/login",
                                      json={"email": "auditor@nile.example.com", "password": "Demo!Pilot2026"})
    assert auditor_login.status_code == 200, auditor_login.text
    headers = {"authorization": f"Bearer {auditor_login.json()['access_token']}"}
    refused = await client.post(f"/api/v1/approvals/{approval_id}/decide", headers=headers,
                                json={"decision": "approve", "comment": "Looks fine"})
    assert refused.status_code == 422, refused.text
    assert "APPROVAL_LIMIT_NOT_CONFIGURED" in (refused.json().get("refusal_codes") or []), refused.json()


async def test_the_limits_route_needs_the_admin_permission(client, buyer, manager):
    refused = await client.post("/api/v1/limits", headers=buyer["headers"],
                                json={"role_code": "buyer", "category_code": None,
                                      "max_amount": "999999", "currency": "EGP"})
    assert refused.status_code == 403
    # Reading the ceiling is open to anyone who may see settings; writing is not.
    assert (await client.get("/api/v1/limits", headers=buyer["headers"])).status_code in {200, 403}


async def test_the_users_and_roles_routes_serve_the_admin_screens(client, admin, manager):
    users = (await client.get("/api/v1/users", headers=admin["headers"])).json()["items"]
    assert users and all({"id", "email", "roles", "is_active"} <= set(row) for row in users)

    roles = (await client.get("/api/v1/roles", headers=admin["headers"])).json()["items"]
    codes = {row["code"] for row in roles}
    assert {"procurement_manager", "buyer", "requester", "finance_approver"} <= codes
    # The screen reads the same matrix the API enforces, so a role must come back with permissions.
    assert all(isinstance(row["permissions"], list) for row in roles)
    manager = next(row for row in roles if row["code"] == "procurement_manager")
    assert "approval:decide" in manager["permissions"]
    assert "budget:override" in manager["permissions"], "the budget permissions I added must be in the matrix"

    permissions = (await client.get("/api/v1/permissions", headers=admin["headers"])).json()
    assert {"items", "mine"} <= set(permissions)
    assert all(":" in row["code"] for row in permissions["items"])


async def test_deactivating_a_user_through_the_api_stops_them_signing_in(client, admin):
    email = f"temp-{uuid.uuid4().hex[:6]}@nile.example.com"
    created = await client.post("/api/v1/users", headers=admin["headers"],
                                json={"email": email, "full_name": "Temp Requester",
                                      "roles": ["buyer"], "password": "Temp!Passw0rd2026"})
    assert created.status_code == 201, created.text
    user_id = created.json()["id"]

    signed_in = await client.post("/api/v1/auth/login",
                                  json={"email": email, "password": "Temp!Passw0rd2026"})
    assert signed_in.status_code == 200, signed_in.text

    deactivated = await client.patch(f"/api/v1/users/{user_id}", headers=admin["headers"],
                                     json={"is_active": False})
    assert deactivated.status_code == 200, deactivated.text

    refused = await client.post("/api/v1/auth/login", json={"email": email, "password": "Temp!Passw0rd2026"})
    assert refused.status_code in {401, 403}, refused.text
