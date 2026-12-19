"""Two defects found by walking the demo, proved through HTTP.

1. A split award request against an RFQ that already had a single-winner approval open returned
   ``200`` with that older approval. The screen reported success, the manager believed a split award
   was waiting for approval, and the approval that was actually decided issued one purchase order to
   one supplier at 100%. The guard compared only offer ids, and only when *both* sides carried a
   split, so a request that named a split fell straight through to a single-winner approval.
2. ``amount``, ``unit_price`` and ``line_total`` came back ``null`` for every role, including the
   procurement manager and the administrator, because the masking was gated on ``cost:read`` - an
   accounting-module permission that is stripped from every caller when that module is off, which is
   how the pilot deployment runs. Hiding money from the warehouse and the requester is deliberate;
   hiding it from the people who award and approve it is not.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from conftest import rfq_fixture
from sqlalchemy import select
from tenant_db import bound_session

from app.core.config import settings
from app.db.models.entities import Approval, Offer, Tenant

_CREATED: list[str] = []


@pytest.fixture(autouse=True)
async def _clean_approvals():
    _CREATED.clear()
    yield
    if not _CREATED:
        return
    from sqlalchemy import delete

    async with bound_session(slug="nile") as session:
        await session.execute(delete(Approval).where(Approval.rfq_id.in_(_CREATED)))
        await session.commit()
    _CREATED.clear()


async def _rfq_with_two_offers(client, buyer, requester, *, title: str) -> tuple[str, str, str]:
    """An RFQ and two real offers, one submitted through the supplier form and one stored."""
    from app.services import portal

    rfq_id, supplier_id, _name = await rfq_fixture(client, buyer, requester, title=title)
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
                   "uom": view["lines"][0]["uom"], "unit_price": "100"}],
    })
    assert submitted.status_code == 200, submitted.text
    first_id = submitted.json()["offer_id"]
    # A second supplier's quote on the same request, stored the way an imported quote lands.
    async with bound_session(slug="nile") as session:
        first = (await session.execute(select(Offer).where(Offer.id == first_id))).scalar_one()
        second = Offer(tenant_id=first.tenant_id, rfq_id=rfq_id, supplier_id=first.supplier_id,
                       currency=first.currency, subtotal=Decimal("200"), total_base=Decimal("200"),
                       tco_total=Decimal("200"), status="received")
        session.add(second)
        await session.commit()
        second_id = second.id
    return rfq_id, first_id, second_id


async def _approvals(rfq_id: str) -> list[Approval]:
    async with bound_session(slug="nile") as session:
        return list((await session.execute(
            select(Approval).where(Approval.rfq_id == rfq_id).order_by(Approval.step_no)
        )).scalars().all())


async def test_a_split_request_is_refused_while_a_single_winner_approval_is_open(
        client, buyer, requester, manager):
    rfq_id, first_id, second_id = await _rfq_with_two_offers(client, buyer, requester,
                                                            title="Conflict fixture")
    opened = await client.post(f"/api/v1/rfqs/{rfq_id}/request-approval", headers=manager["headers"],
                               json={"offer_ids": [first_id]})
    assert opened.status_code == 200, opened.text
    before = await _approvals(rfq_id)
    assert before, "the single-winner request should have opened a chain"
    assert before[0].split_award == []

    refused = await client.post(f"/api/v1/rfqs/{rfq_id}/request-approval", headers=manager["headers"],
                                json={"offer_ids": [first_id, second_id],
                                      "split": [{"offer_id": first_id, "share": 0.4},
                                                {"offer_id": second_id, "share": 0.6}]})
    assert refused.status_code == 409, refused.text
    assert refused.json()["code"] == "approval_already_open"
    assert refused.json()["open_approval_id"] == before[0].id

    # The open approval is untouched: same rows, same single offer, still no split.
    after = await _approvals(rfq_id)
    assert [row.id for row in after] == [row.id for row in before]
    assert after[0].split_award == []
    assert after[0].offer_id == first_id


async def test_the_same_split_request_twice_stays_idempotent(client, buyer, requester, manager):
    rfq_id, first_id, second_id = await _rfq_with_two_offers(client, buyer, requester,
                                                            title="Idempotent split fixture")
    payload = {"offer_ids": [first_id, second_id],
               "split": [{"offer_id": first_id, "share": 0.4},
                         {"offer_id": second_id, "share": 0.6}]}
    first = await client.post(f"/api/v1/rfqs/{rfq_id}/request-approval",
                              headers=manager["headers"], json=payload)
    assert first.status_code == 200, first.text
    again = await client.post(f"/api/v1/rfqs/{rfq_id}/request-approval",
                              headers=manager["headers"], json=payload)
    assert again.status_code == 200, again.text
    assert again.json()["approvals"][0]["id"] == first.json()["approvals"][0]["id"]


async def _approved_po(client, buyer, requester, manager, admin, *, title: str) -> str:
    rfq_id, offer_id, _second = await _rfq_with_two_offers(client, buyer, requester, title=title)
    opened = await client.post(f"/api/v1/rfqs/{rfq_id}/request-approval", headers=manager["headers"],
                               json={"offer_ids": [offer_id]})
    assert opened.status_code == 200, opened.text
    for row in await _approvals(rfq_id):
        decided = await client.post(f"/api/v1/approvals/{row.id}/decide", headers=admin["headers"],
                                    json={"decision": "approve", "comment": ""})
        assert decided.status_code == 200, decided.text
        orders = decided.json().get("purchase_orders") or []
        if orders:
            return orders[0]
    raise AssertionError("the final approval issued no purchase order")


async def test_po_money_is_visible_to_the_manager_and_hidden_from_the_warehouse(
        client, buyer, requester, manager, admin, warehouse, monkeypatch):
    po_id = await _approved_po(client, buyer, requester, manager, admin, title="PO money fixture")
    # The pilot deployment runs with the accounting module off, and that is the shape this defect
    # appeared in: `cost:read` is an accounting permission, so switching the module off stripped it
    # from every caller and the masking then hid the money from the manager and the administrator as
    # well. The suite runs with the module on by default, so the deployment condition is set here.
    monkeypatch.setattr(settings, "accounting_enabled", False, raising=True)

    for account in (manager, admin):
        view = await client.get(f"/api/v1/purchase-orders/{po_id}", headers=account["headers"])
        assert view.status_code == 200, view.text
        body = view.json()
        assert body["amount"] is not None, f"{account} should see the order amount"
        assert body["lines"][0]["unit_price"] is not None, "the line price should be visible"
        assert body["lines"][0]["line_total"] is not None, "the line total should be visible"

    for account in (warehouse, requester):
        view = await client.get(f"/api/v1/purchase-orders/{po_id}", headers=account["headers"])
        assert view.status_code == 200, view.text
        body = view.json()
        assert body["amount"] is None, f"{account} must not see the order amount"
        assert body["lines"][0]["unit_price"] is None
        assert body["lines"][0]["line_total"] is None
        # The quantity and the description stay: the warehouse still has to receive the goods.
        assert body["lines"][0]["quantity"]
