"""The number that authorises a spend is the number the award records.

``POST /rfqs/{id}/request-approval`` used to pass the client's own ``amount`` into
``approval.request_approval``: the chain was selected from it and ``decide`` compared it with the
approver's limit. ``amount: "1"`` on a two-million award therefore collapsed the chain and passed the
limit gate. The amount is now derived from the named offers' ``total_base`` — the field the award writes
onto the purchase order — and a declared amount that disagrees is refused.

``POST /rfqs/{id}/reminders`` used to run the tenant-wide sweep behind a per-RFQ URL: it reminded the
suppliers of every due RFQ and auto-closed every expired one. It is scoped to its RFQ now and closes
nothing.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from conftest import rfq_fixture
from sqlalchemy import delete, func, select
from tenant_db import bound_session

from app.db.models.entities import RFQ, Approval, RFQSupplier, Tenant

_CREATED: list[str] = []


@pytest.fixture(autouse=True)
async def _clean_approvals():
    """Leave no pending approval behind: the inbox is tenant-wide, and another flow test reads it."""
    _CREATED.clear()
    yield
    if not _CREATED:
        return
    async with bound_session(slug="nile") as session:
        await session.execute(delete(Approval).where(Approval.rfq_id.in_(_CREATED)))
        await session.commit()
    _CREATED.clear()


async def _rfq_with_offer(client, buyer, requester):
    from app.services import portal

    rfq_id, supplier_id, _name = await rfq_fixture(client, buyer, requester, title="Approval fixture")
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
    async with bound_session(slug="nile") as session:
        from app.db.models.entities import Offer

        offer = (await session.execute(select(Offer).where(Offer.id == offer_id))).scalar_one()
        return rfq_id, offer_id, offer.total_base


async def _approval_count(rfq_id: str) -> int:
    async with bound_session(slug="nile") as session:
        return int((await session.execute(
            select(func.count()).select_from(Approval).where(Approval.rfq_id == rfq_id))).scalar_one())


async def test_a_client_amount_below_the_award_is_refused(client, buyer, requester, manager):
    rfq_id, offer_id, total = await _rfq_with_offer(client, buyer, requester)
    assert total and total > 0
    response = await client.post(f"/api/v1/rfqs/{rfq_id}/request-approval", headers=manager["headers"],
                                 json={"offer_ids": [offer_id], "amount": "1"})
    assert response.status_code == 422, response.text
    # The service refuses a request that asks for less than the offers commit, and names the ceiling.
    assert response.json()["code"] == "approval_award_exceeds_approved_amount"
    assert await _approval_count(rfq_id) == 0


async def test_the_chain_authorises_the_offers_own_total(client, buyer, requester, manager):
    rfq_id, offer_id, total = await _rfq_with_offer(client, buyer, requester)
    response = await client.post(f"/api/v1/rfqs/{rfq_id}/request-approval", headers=manager["headers"],
                                 json={"offer_ids": [offer_id], "amount": str(total)})
    assert response.status_code == 200, response.text
    async with bound_session(slug="nile") as session:
        amounts = [row.amount for row in (await session.execute(
            select(Approval).where(Approval.rfq_id == rfq_id))).scalars().all()]
    assert amounts and all(Decimal(str(a)) == Decimal(str(total)) for a in amounts)


async def test_the_amount_is_derived_when_the_client_sends_none(client, buyer, requester, manager):
    rfq_id, offer_id, total = await _rfq_with_offer(client, buyer, requester)
    response = await client.post(f"/api/v1/rfqs/{rfq_id}/request-approval", headers=manager["headers"],
                                 json={"offer_ids": [offer_id]})
    assert response.status_code == 200, response.text
    async with bound_session(slug="nile") as session:
        row = (await session.execute(select(Approval).where(Approval.rfq_id == rfq_id))).scalars().first()
    assert Decimal(str(row.amount)) == Decimal(str(total))


async def _due_and_expired_rfqs(client, buyer, requester) -> tuple[str, str]:
    due_id, _offer, _total = await _rfq_with_offer(client, buyer, requester)
    expired_id, _offer2, _total2 = await _rfq_with_offer(client, buyer, requester)
    async with bound_session(slug="nile") as session:
        due = (await session.execute(select(RFQ).where(RFQ.id == due_id))).scalar_one()
        expired = (await session.execute(select(RFQ).where(RFQ.id == expired_id))).scalar_one()
        due.deadline = datetime.now(UTC) + timedelta(days=1)
        expired.deadline = datetime.now(UTC) - timedelta(days=1)
        # The cadence waits two days after the invitation before reminding, so the fixture moves the
        # invitation back in time; otherwise the test would prove nothing about scoping.
        for row in (await session.execute(
                select(RFQSupplier).where(RFQSupplier.rfq_id == due_id))).scalars().all():
            row.sent_at = datetime.now(UTC) - timedelta(days=3)
            row.status = "sent"
        await session.commit()
    return due_id, expired_id


async def test_a_reminder_for_one_rfq_leaves_another_alone(client, buyer, requester, manager):
    due_id, expired_id = await _due_and_expired_rfqs(client, buyer, requester)

    response = await client.post(f"/api/v1/rfqs/{due_id}/reminders", headers=manager["headers"])
    assert response.status_code == 200, response.text

    async with bound_session(slug="nile") as session:
        due_invites = (await session.execute(
            select(RFQSupplier).where(RFQSupplier.rfq_id == due_id))).scalars().all()
        expired_invites = (await session.execute(
            select(RFQSupplier).where(RFQSupplier.rfq_id == expired_id))).scalars().all()
        expired = (await session.execute(select(RFQ).where(RFQ.id == expired_id))).scalar_one()
    assert any((row.reminder_count or 0) > 0 for row in due_invites), "the named RFQ is reminded"
    assert all((row.reminder_count or 0) == 0 for row in expired_invites), "another RFQ is untouched"
    assert expired.status != "expired", "a per-RFQ reminder must not close anything"
