"""A split award, end to end through the API: two suppliers, two purchase orders.

The comparison screen is not the contract. This walks the route a client uses - quote, request the
chain with shares, decide the chain, read the orders - and holds what makes a split a split: the
chain approves the shares rather than the whole quotes, and each awarded supplier gets one order of
its own, carrying its own share of the quantity and of the money.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from conftest import DEMO_PASSWORD
from tenant_db import bound_session

from app.core.config import settings
from app.db.models.entities import Approval, Offer, OfferLine, PurchaseOrder


async def _rfq_with_two_quotes(client, manager, requester, title: str) -> str:
    """A request, an RFQ to two suppliers, and a quote from each - all through the product's routes."""
    pr = await client.post("/api/v1/intake/text", headers=requester["headers"], json={
        "text": "Need 10 t rebar 16mm, target 20500 EGP per ton.", "title": title,
    })
    assert pr.status_code in {200, 201}, pr.text
    pr_id = pr.json()["id"]
    detail = (await client.get(f"/api/v1/requests/{pr_id}", headers=requester["headers"])).json()
    for question in detail.get("clarifications", []):
        if question["status"] == "open":
            await client.post(f"/api/v1/requests/{pr_id}/clarifications/{question['id']}/answer",
                              headers=requester["headers"], json={"answer": "ASTM A615 grade 60"})
    submitted = await client.post(f"/api/v1/requests/{pr_id}/submit", headers=requester["headers"])
    assert submitted.status_code in {200, 201}, submitted.text
    suppliers = (await client.get("/api/v1/suppliers", headers=manager["headers"],
                                  params={"page_size": 2})).json()["items"]
    assert len(suppliers) >= 2, "the demo tenant carries a supplier directory"
    created = await client.post("/api/v1/rfqs", headers=manager["headers"], json={
        "pr_id": pr_id, "supplier_ids": [row["id"] for row in suppliers[:2]],
        "deadline_days": 7, "title": title,
    })
    assert created.status_code in {200, 201}, created.text
    rfq_id = created.json()["id"]
    for supplier, price in ((suppliers[0], "20500"), (suppliers[1], "21000")):
        reply = await client.post(f"/api/v1/rfqs/{rfq_id}/simulate-reply",
                                  headers=manager["headers"],
                                  json={"supplier_id": supplier["id"], "unit_price": price,
                                        "lead_time_days": 10})
        assert reply.status_code in {200, 201}, reply.text
    return rfq_id


@pytest.mark.asyncio
async def test_a_split_award_issues_one_order_per_awarded_supplier(client, manager, finance, buyer,
                                                                  requester):
    rfq_id = await _rfq_with_two_quotes(client, manager, requester, "Split award")
    matrix = (await client.get(f"/api/v1/rfqs/{rfq_id}/comparison", headers=manager["headers"])).json()
    columns = matrix["columns"]
    assert len(columns) >= 2, "a split needs two quotes to divide between"
    shares = {columns[0]["offer_id"]: Decimal("0.4"), columns[1]["offer_id"]: Decimal("0.6")}

    # The chain is asked for the shares, with no amount: the ceiling is what the split orders.
    requested = await client.post(f"/api/v1/rfqs/{rfq_id}/request-approval",
                                  headers=manager["headers"], json={
                                      "offer_ids": list(shares),
                                      "split": [{"offer_id": offer_id, "share": str(share)}
                                                for offer_id, share in shares.items()],
                                  })
    assert requested.status_code == 200, requested.text

    async with bound_session(slug="nile") as session:
        found = (await session.execute(select(Offer).where(Offer.id.in_(list(shares))))).scalars().all()
        offers = {row.id: row for row in found}
        lines = list((await session.execute(
            select(OfferLine).where(OfferLine.offer_id.in_(list(shares))))).scalars().all())
        quoted_qty = {offer_id: sum(Decimal(str(line.quantity)) for line in lines
                                    if line.offer_id == offer_id) for offer_id in shares}
        expected = sum(Decimal(str(offers[offer_id].subtotal)) * share
                       for offer_id, share in shares.items())
        chain = list((await session.execute(
            select(Approval).where(Approval.rfq_id == rfq_id).order_by(Approval.step_no))).scalars().all())
        assert chain, "the request opened a chain"
        # Every step approves the split ceiling, not the sum of the two full quotes.
        assert all(Decimal(str(step.amount)) == pytest.approx(expected) for step in chain)
        assert Decimal(str(chain[0].amount)) < sum(
            Decimal(str(offer.subtotal)) for offer in offers.values())
        assert {entry["offer_id"] for entry in chain[0].split_award} == set(shares)

    # The manager sourced this RFQ, so segregation of duties keeps him out of its award: the
    # administrator decides that step and finance decides its own.
    login = await client.post("/api/v1/auth/login",
                              json={"email": settings.bootstrap_admin_email, "password": DEMO_PASSWORD})
    assert login.status_code == 200, login.text
    admin = {"headers": {"authorization": f"Bearer {login.json()['access_token']}"}}
    for actor in (admin, finance):
        pending = await client.get("/api/v1/approvals", headers=actor["headers"],
                                   params={"rfq_id": rfq_id})
        rows = [row for row in pending.json()["items"] if row["status"] == "pending"]
        if not rows:
            continue
        decided = await client.post(f"/api/v1/approvals/{rows[0]['id']}/decide",
                                    headers=actor["headers"],
                                    json={"decision": "approve", "comment": "split approved"})
        assert decided.status_code == 200, decided.text

    orders = (await client.get("/api/v1/purchase-orders", headers=manager["headers"],
                               params={"rfq_id": rfq_id})).json()["items"]
    assert len(orders) == 2, f"a split award issues one order per supplier, got {len(orders)}"
    async with bound_session(slug="nile") as session:
        rows = list((await session.execute(
            select(PurchaseOrder).where(PurchaseOrder.rfq_id == rfq_id))).scalars().all())
        assert {row.supplier_id for row in rows} == {
            offers[offer_id].supplier_id for offer_id in shares}, "the orders name the awarded suppliers"
        for row in rows:
            share = next(share for offer_id, share in shares.items()
                         if offers[offer_id].supplier_id == row.supplier_id)
            quoted = next(offer for offer_id, offer in offers.items()
                          if offer.supplier_id == row.supplier_id)
            assert Decimal(str(row.amount)) == pytest.approx(
                Decimal(str(quoted.subtotal)) * share), "the order is worth its share of the quote"
            assert row.award_approval_id, "each order records the approval that authorised it"

    # And the orders say the same thing the rows do, line by line: the quantity is the share.
    for order in orders:
        detail = (await client.get(f"/api/v1/purchase-orders/{order['id']}",
                                   headers=manager["headers"])).json()
        assert detail["lines"], "an order carries the quoted lines"
        offer_id = next(offer_id for offer_id, offer in offers.items()
                        if offer.supplier_id == detail["supplier"]["id"])
        quoted = offers[offer_id]
        share = shares[offer_id]
        ordered = sum(Decimal(line["quantity"]) for line in detail["lines"])
        assert ordered == pytest.approx(quoted_qty[offer_id] * share), "the order carries its share"
        assert Decimal(detail["amount"]) == pytest.approx(Decimal(str(quoted.subtotal)) * share)
