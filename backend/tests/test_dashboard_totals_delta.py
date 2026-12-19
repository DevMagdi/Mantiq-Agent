"""The dashboard total has to move by exactly what the documents say.

A static assertion on a total proves the screen renders a number. It does not prove the number is
right, because the demo dataset's figure changes and nobody remembers what it should be. This test
takes the total before the work, runs one requisition all the way to a purchase order, and asserts
the total moved by the order's amount - no more, no less.

That is the assertion that catches a broken ledger: a double-posted order moves it by twice the
amount, a dropped one by nothing, and a mis-keyed currency by something nobody predicted.
"""
from __future__ import annotations

import uuid
from decimal import Decimal

import pytest

pytestmark = pytest.mark.asyncio

UNIT_PRICE = Decimal("20500")
QUANTITY = Decimal("6")


async def _spend(client, headers) -> dict:
    response = await client.get("/api/v1/analytics/spend", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def _total(spend: dict) -> Decimal:
    """The tenant's total spend, whichever shape the breakdown reports it in."""
    for key in ("total", "total_spend", "grand_total"):
        if key in spend and spend[key] is not None:
            return Decimal(str(spend[key]))
    rows = spend.get("by_supplier") or []
    return sum((Decimal(str(row.get("value", "0"))) for row in rows), Decimal("0"))


def _supplier_spend(spend: dict, supplier_name: str) -> Decimal:
    """One supplier's row from the breakdown, which is a list of {label, value} buckets."""
    for row in spend.get("by_supplier") or []:
        if row.get("label") == supplier_name:
            return Decimal(str(row.get("value", "0")))
    return Decimal("0")


async def test_one_order_moves_the_total_by_exactly_its_amount(
        client, requester, buyer, manager, finance, admin) -> None:
    # The chain has a step per role; each step is decided by the person who holds it.
    deciders = {"procurement_manager": admin, "finance_approver": finance}
    suppliers = (await client.get("/api/v1/suppliers", headers=manager["headers"],
                                  params={"page_size": 1})).json()["items"]
    assert suppliers, "the demo tenant needs a supplier for this to run"
    supplier = suppliers[0]

    before = await _spend(client, manager["headers"])
    before_total = _total(before)
    before_supplier = _supplier_spend(before, supplier["name"])

    # 1. A need becomes a requisition, clarified and submitted.
    created = await client.post("/api/v1/intake/text", headers=requester["headers"], json={
        "text": f"Need {QUANTITY} t rebar 12mm, target {UNIT_PRICE} EGP per ton. delta {uuid.uuid4().hex[:6]}",
        "title": "Dashboard delta",
    })
    assert created.status_code in {200, 201}, created.text
    pr_id = created.json()["id"]
    detail = (await client.get(f"/api/v1/requests/{pr_id}", headers=requester["headers"])).json()
    for question in detail.get("clarifications", []):
        if question.get("status") == "open":
            await client.post(f"/api/v1/requests/{pr_id}/clarifications/{question['id']}/answer",
                              headers=requester["headers"], json={"answer": "ASTM A615"})
    submitted = await client.post(f"/api/v1/requests/{pr_id}/submit", headers=requester["headers"])
    assert submitted.status_code in {200, 201}, submitted.text

    # 2. An RFQ goes out and a supplier answers.
    rfq = await client.post("/api/v1/rfqs", headers=manager["headers"], json={
        "pr_id": pr_id, "supplier_ids": [supplier["id"]], "deadline_days": 7})
    assert rfq.status_code in {200, 201}, rfq.text
    rfq_id = rfq.json()["id"]
    assert (await client.post(f"/api/v1/rfqs/{rfq_id}/dispatch",
                              headers=manager["headers"], json={})).status_code in {200, 201}
    assert (await client.post(f"/api/v1/rfqs/{rfq_id}/simulate-reply", headers=manager["headers"], json={
        "supplier_id": supplier["id"], "unit_price": str(UNIT_PRICE), "lead_time_days": 14,
    })).status_code in {200, 201}

    # 3. The award goes through the approval chain, which is what creates the order.
    detail = (await client.get(f"/api/v1/rfqs/{rfq_id}", headers=manager["headers"])).json()
    offer_ids = [row["id"] for row in detail.get("offers", [])] or [
        row.get("offer_id") for row in detail.get("suppliers", []) if row.get("offer_id")]
    started = await client.post(f"/api/v1/rfqs/{rfq_id}/request-approval",
                                headers=manager["headers"], json={"offer_ids": offer_ids})
    assert started.status_code in {200, 201}, started.text

    pending = [row for row in (await client.get("/api/v1/approvals", headers=manager["headers"]))
               .json()["items"] if row["rfq_id"] == rfq_id and row["status"] == "pending"]
    assert pending, "the approval chain has no pending step for the award"
    while pending:
        step = pending[0]
        decider = deciders.get(step.get("approver_role"), manager)
        decided = await client.post(f"/api/v1/approvals/{step['id']}/decide",
                                    headers=decider["headers"],
                                    json={"decision": "approve", "comment": "delta"})
        assert decided.status_code == 200, decided.text
        pending = [row for row in (await client.get("/api/v1/approvals", headers=manager["headers"]))
                   .json()["items"] if row["rfq_id"] == rfq_id and row["status"] == "pending"]

    orders = (await client.get("/api/v1/purchase-orders", headers=manager["headers"],
                               params={"page_size": 50})).json()["items"]
    order = next((row for row in orders if row.get("rfq_id") == rfq_id), None)
    assert order is not None, "the approval chain finished but no purchase order was created"
    amount = Decimal(str(order["amount"]))

    # 4. The books moved by that amount, and by no other amount.
    after = await _spend(client, manager["headers"])
    after_total = _total(after)
    after_supplier = _supplier_spend(after, supplier["name"])

    assert after_total - before_total == amount, (
        f"the total moved by {after_total - before_total} for an order of {amount}")
    assert after_supplier - before_supplier == amount, (
        f"the supplier's spend moved by {after_supplier - before_supplier} for an order of {amount}")
