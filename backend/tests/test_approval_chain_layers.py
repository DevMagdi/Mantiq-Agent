"""The approval chain across the role layers.

Two things Mo asked for, proven at the API:

* a role cannot approve a step it does not own, and
* the administrator approves at any stage, so the chain never stalls waiting for a second person.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from conftest import rfq_fixture
from sqlalchemy import select
from tenant_db import bound_session

from app.core.config import settings
from app.db.models.entities import Approval, PurchaseOrder, Tenant
from tests.conftest import DEMO_PASSWORD

_CREATED: list[str] = []


@pytest.fixture(autouse=True)
async def _cleanup():
    _CREATED.clear()
    yield
    if not _CREATED:
        return
    from sqlalchemy import delete

    async with bound_session(slug="nile") as session:
        await session.execute(delete(Approval).where(Approval.rfq_id.in_(_CREATED)))
        await session.commit()
    _CREATED.clear()


async def _chain(client, buyer, requester, manager) -> tuple[str, list[Approval]]:
    """A fresh RFQ with one offer, and the approval chain the platform derives for its total."""
    from app.services import portal

    rfq_id, supplier_id, _name = await rfq_fixture(client, buyer, requester, title="Chain layering fixture")
    _CREATED.append(rfq_id)
    async with bound_session(slug="nile") as session:
        tenant = (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()
        token = (await portal.form_token_for(session, tenant.id, rfq_id, supplier_id, days=7)).token
        await session.commit()
    view = (await client.get(f"/api/v1/public/form/{token}")).json()
    submitted = await client.post(f"/api/v1/public/form/{token}", json={
        "currency": view["rfq"]["currency"], "lead_time_days": 14, "validity_days": 30,
        "payment_terms": "Net 30", "incoterm": "DAP",
        "lines": [{"description": view["lines"][0]["description"],
                   "quantity": view["lines"][0]["quantity"],
                   "uom": view["lines"][0]["uom"], "unit_price": "20950"}],
    })
    assert submitted.status_code == 200, submitted.text
    offer_id = submitted.json()["offer_id"]

    started = await client.post(f"/api/v1/rfqs/{rfq_id}/request-approval", headers=manager["headers"],
                                json={"offer_ids": [offer_id]})
    assert started.status_code == 200, started.text

    async with bound_session(slug="nile") as session:
        rows = (await session.execute(
            select(Approval).where(Approval.rfq_id == rfq_id).order_by(Approval.step_no)
        )).scalars().all()
    assert rows, "the chain was not written"
    return rfq_id, rows


async def _admin_headers(client) -> dict:
    response = await client.post("/api/v1/auth/login",
                                 json={"email": settings.bootstrap_admin_email, "password": DEMO_PASSWORD})
    assert response.status_code == 200, "the demo tenant's administrator account must sign in"
    return {"authorization": f"Bearer {response.json()['access_token']}"}


async def _order_count(rfq_id: str) -> int:
    async with bound_session(slug="nile") as session:
        rows = (await session.execute(select(PurchaseOrder).where(PurchaseOrder.rfq_id == rfq_id))).scalars().all()
        return len(rows)


async def test_a_role_cannot_approve_a_step_it_does_not_own(client, buyer, requester, manager, finance):
    rfq_id, rows = await _chain(client, buyer, requester, manager)
    step = rows[0]
    if step.approver_role == "finance_approver":
        pytest.skip("this chain's first step is finance's own")

    # The buyer holds no approval authority at all: the route refuses before the service is reached.
    refused = await client.post(f"/api/v1/approvals/{step.id}/decide", headers=buyer["headers"],
                                json={"decision": "approve"})
    assert refused.status_code == 403, refused.text

    # Finance may decide approvals, but not this one: the step belongs to procurement.
    wrong_role = await client.post(f"/api/v1/approvals/{step.id}/decide", headers=finance["headers"],
                                   json={"decision": "approve"})
    assert wrong_role.status_code == 422, wrong_role.text
    body = wrong_role.json()
    assert "approval_wrong_role" in (body.get("extra", {}).get("refusal_codes") or []) \
        or body.get("code") == "approval_wrong_role", body

    # Nothing was awarded by a refused decision.
    assert await _order_count(rfq_id) == 0


async def test_the_administrator_walks_the_whole_chain(client, buyer, requester, manager):
    rfq_id, rows = await _chain(client, buyer, requester, manager)
    admin = await _admin_headers(client)

    # The inbox offers the administrator the button on a step that is not its own.
    inbox = await client.get("/api/v1/approvals?status=pending", headers=admin)
    assert inbox.status_code == 200
    mine = [item for item in inbox.json()["items"] if item["rfq_id"] == rfq_id]
    assert mine, "the chain is not in the administrator's inbox"
    assert all(item["can_decide"] for item in mine), mine

    for row in rows:
        decided = await client.post(f"/api/v1/approvals/{row.id}/decide", headers=admin,
                                    json={"decision": "approve", "comment": "administrator approval"})
        assert decided.status_code == 200, decided.text

    async with bound_session(slug="nile") as session:
        final = (await session.execute(
            select(Approval).where(Approval.rfq_id == rfq_id).order_by(Approval.step_no)
        )).scalars().all()
    assert all(row.status == "approved" for row in final), [(r.step_no, r.status) for r in final]
    assert await _order_count(rfq_id) == 1, "the approved award did not issue its purchase order"


async def test_the_administrator_is_still_bound_by_segregation_of_duties(client, buyer, requester, manager):
    """Full approval authority is not the same as approving your own request."""
    rfq_id, rows = await _chain(client, buyer, requester, manager)
    admin = await _admin_headers(client)
    async with bound_session(slug="nile") as session:
        tenant = (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()
        from app.db.models.entities import User

        me = (await session.execute(
            select(User).where(User.email == settings.bootstrap_admin_email)
        )).scalar_one()
        rfq = (await session.execute(select(Approval).where(Approval.rfq_id == rfq_id))).scalars().first()
        # The administrator buys this one: the person who raises or buys a request never approves it.
        from app.db.models.entities import RFQ

        row = (await session.execute(select(RFQ).where(RFQ.id == rfq_id))).scalar_one()
        row.buyer_id = me.id
        await session.commit()

    refused = await client.post(f"/api/v1/approvals/{rfq.id}/decide", headers=admin,
                                json={"decision": "approve"})
    assert refused.status_code == 422, refused.text
    assert "approval_self_approval" in (refused.json().get("extra", {}).get("refusal_codes") or []) \
        or refused.json().get("code") == "approval_self_approval", refused.json()
    assert Decimal("0") <= Decimal(str(rows[0].amount))
