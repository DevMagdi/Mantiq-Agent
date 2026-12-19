"""An approval chain can only be opened on something that can be awarded.

``POST /rfqs/{id}/request-approval`` required ``comparison:read`` and ``rfq:update``, derived the
amount from the named offers, and was idempotent while a chain was open - but it never asked whether
the request could still be awarded. So a closed, cancelled or expired RFQ could have a chain opened on
it, and an RFQ nobody answered could have a zero-amount chain opened on it, which only failed later
inside ``decide`` when an approver tried to act on it. On the RFQ screen the only thing standing
between a cancelled request and an approval was the label on a button.

The guard is an allowlist of the statuses an RFQ can be awarded in, plus the offers that exist to
award. Both refuse with a stable code the UI can show, and neither writes a row.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from conftest import rfq_fixture
from sqlalchemy import delete, func, select
from tenant_db import bound_session

from app.db.models.entities import RFQ, Approval, Offer, Tenant
from app.services import approval as approval_service
from app.services import rfq as rfq_service

_CREATED: list[str] = []


@pytest.fixture(autouse=True)
async def _clean_approvals():
    """Leave no approval behind: the queue is tenant-wide and other flow tests read it."""
    _CREATED.clear()
    yield
    if not _CREATED:
        return
    async with bound_session(slug="nile") as session:
        await session.execute(delete(Approval).where(Approval.rfq_id.in_(_CREATED)))
        await session.commit()
    _CREATED.clear()


async def _rfq_with_offer(client, buyer, requester, *, title: str = "Awardable fixture"):
    """An RFQ plus one real offer, submitted the way a supplier submits it."""
    from app.services import portal

    rfq_id, supplier_id, _name = await rfq_fixture(client, buyer, requester, title=title)
    _CREATED.append(rfq_id)
    # Bound to the tenant: on the production shape an unbound session is refused its write, and the
    # suite runs both shapes (ci.yml job postgres-suite). See tests/tenant_db.py.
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
    return rfq_id, submitted.json()["offer_id"]


async def _set_rfq_status(rfq_id: str, status: str) -> None:
    async with bound_session(slug="nile") as session:
        rfq = (await session.execute(select(RFQ).where(RFQ.id == rfq_id))).scalar_one()
        rfq.status = status
        await session.commit()


async def _set_offer_status(offer_id: str, status: str) -> None:
    async with bound_session(slug="nile") as session:
        offer = (await session.execute(select(Offer).where(Offer.id == offer_id))).scalar_one()
        offer.status = status
        await session.commit()


async def _approval_count(rfq_id: str) -> int:
    async with bound_session(slug="nile") as session:
        return int((await session.execute(
            select(func.count()).select_from(Approval).where(Approval.rfq_id == rfq_id))).scalar_one())


def test_the_guard_and_the_board_agree_about_which_statuses_are_open():
    """Two allowlists answer the same question; if they drift, one of them is lying."""
    assert set(approval_service.AWARDABLE_RFQ_STATUSES) == set(rfq_service.OPEN_RFQ_STATUSES)


@pytest.mark.parametrize("status", ["closed", "cancelled", "expired"])
async def test_a_finished_rfq_cannot_start_an_approval_chain(client, buyer, requester, manager, status):
    rfq_id, offer_id = await _rfq_with_offer(client, buyer, requester, title=f"{status} fixture")
    await _set_rfq_status(rfq_id, status)
    response = await client.post(f"/api/v1/rfqs/{rfq_id}/request-approval", headers=manager["headers"],
                                 json={"offer_ids": [offer_id]})
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "approval_rfq_not_open"
    assert response.json()["status"] == status
    assert await _approval_count(rfq_id) == 0


async def test_an_rfq_nobody_answered_cannot_start_a_zero_amount_chain(client, buyer, requester, manager):
    rfq_id, _supplier, _name = await rfq_fixture(client, buyer, requester, title="No answer fixture")
    _CREATED.append(rfq_id)
    response = await client.post(f"/api/v1/rfqs/{rfq_id}/request-approval", headers=manager["headers"],
                                 json={"offer_ids": ["no-such-offer"]})
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "approval_rfq_has_no_awardable_offer"
    assert await _approval_count(rfq_id) == 0


async def test_an_rfq_whose_only_offer_was_rejected_has_nothing_to_award(client, buyer, requester, manager):
    rfq_id, offer_id = await _rfq_with_offer(client, buyer, requester, title="Rejected fixture")
    await _set_offer_status(offer_id, "rejected")
    response = await client.post(f"/api/v1/rfqs/{rfq_id}/request-approval", headers=manager["headers"],
                                 json={"offer_ids": [offer_id]})
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "approval_rfq_has_no_awardable_offer"
    assert await _approval_count(rfq_id) == 0


async def test_an_offer_that_commits_nothing_cannot_be_approved(client, buyer, requester, manager):
    """A zero-value quote is not an amount to authorise; the chain would approve no money at all."""
    rfq_id, offer_id = await _rfq_with_offer(client, buyer, requester, title="Zero-value fixture")
    await _set_offer_status(offer_id, "verified")
    async with bound_session(slug="nile") as session:
        offer = (await session.execute(select(Offer).where(Offer.id == offer_id))).scalar_one()
        offer.subtotal = Decimal("0")
        offer.total_base = Decimal("0")
        offer.tco_total = Decimal("0")
        await session.commit()
    response = await client.post(f"/api/v1/rfqs/{rfq_id}/request-approval", headers=manager["headers"],
                                 json={"offer_ids": [offer_id]})
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "approval_offer_commits_nothing"
    assert await _approval_count(rfq_id) == 0


async def test_a_rejected_offer_cannot_be_the_one_the_chain_approves(client, buyer, requester, manager):
    """A rejected quote is still a column on the comparison; naming it is not an award."""
    rfq_id, offer_id = await _rfq_with_offer(client, buyer, requester, title="Two offers fixture")
    # A second, live offer, so the RFQ itself has something awardable and the refusal can only be
    # about the offer that was named.
    async with bound_session(slug="nile") as session:
        first = (await session.execute(select(Offer).where(Offer.id == offer_id))).scalar_one()
        live = Offer(tenant_id=first.tenant_id, rfq_id=rfq_id, supplier_id=first.supplier_id,
                     currency=first.currency, subtotal=first.subtotal, total_base=first.total_base,
                     tco_total=first.tco_total, status="received")
        session.add(live)
        await session.commit()
        live_id = live.id
    await _set_offer_status(offer_id, "rejected")

    refused = await client.post(f"/api/v1/rfqs/{rfq_id}/request-approval", headers=manager["headers"],
                                json={"offer_ids": [offer_id]})
    assert refused.status_code == 409, refused.text
    assert refused.json()["code"] == "approval_offer_rejected"
    assert await _approval_count(rfq_id) == 0

    # The same RFQ, the same buyer, the live offer: the guard refuses the rejected one only.
    accepted = await client.post(f"/api/v1/rfqs/{rfq_id}/request-approval", headers=manager["headers"],
                                 json={"offer_ids": [live_id]})
    assert accepted.status_code == 200, accepted.text
    assert await _approval_count(rfq_id) > 0
