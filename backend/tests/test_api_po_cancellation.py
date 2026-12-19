"""Cancelling a purchase order after it was issued.

The order used to be final. These tests hold the replacement rule to what it promises: the order can
be cancelled in any state, the commitment it still holds comes back, what a receipt already spent
stays spent, the paper it produced is routed to a return or a credit rather than erased, and nobody
below the authority that approved the award can do it at all.

The five situations that decide whether this is real or decorative, in the order the task named them:

* the same cancellation fired twice (once in a row, once at the same instant);
* a cancellation after a partial receipt;
* a cancellation by someone without the award's authority;
* a cancellation of an order that already has an invoice;
* a cancelled order still counted in a budget or a dashboard total.
"""
from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select
from tenant_db import bound_session

from app.core.config import settings
from app.db.models.entities import (
    RFQ,
    Approval,
    ApprovalChain,
    AuditLog,
    Budget,
    BudgetLedgerEntry,
    BudgetOverride,
    Offer,
    PurchaseOrder,
    Tenant,
)
from app.services import budget as budget_service


async def _tenant(session) -> Tenant:
    return (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()


async def _budget(session, tenant, *, amount: str = "100000") -> Budget:
    category = f"CAT-{uuid.uuid4().hex[:8]}"
    return await budget_service.create_budget(
        session, tenant, code=f"B-{category}", name="Steel", name_ar="صلب",
        period_start=datetime(2026, 1, 1, tzinfo=UTC), period_end=datetime(2026, 12, 31, tzinfo=UTC),
        cost_center_id="cc-1", category_code=category, amount=Decimal(amount),
        currency="EGP", actor_id=None,
    )


async def _requisition(client, requester, *, total: str) -> str:
    created = await client.post("/api/v1/intake/text", headers=requester["headers"], json={
        "text": f"Need 10 t rebar 16mm, target {total} EGP per ton.", "title": "Cancellation fixture",
    })
    pr_id = created.json()["id"]
    detail = (await client.get(f"/api/v1/requests/{pr_id}", headers=requester["headers"])).json()
    for question in detail.get("clarifications", []):
        if question["status"] == "open":
            await client.post(f"/api/v1/requests/{pr_id}/clarifications/{question['id']}/answer",
                              headers=requester["headers"], json={"answer": "ASTM A615"})
    return pr_id


async def _order(client, manager, requester, buyer, *, unit_price: str = "1000",
                 approver_role: str = "procurement_manager") -> dict:
    """A real awarded order: coded requisition, budget, RFQ, offer, order, and the approving step.

    Built through the same services the product uses, so the commitment on the budget and the
    approval on record are the ones an award would really have left behind. Quantities come back from
    the order that was actually created rather than from the fixture text, because the extracted
    requisition decides them.
    """
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        budget = await _budget(session, tenant)
        await session.commit()
        budget_id, category = budget.id, budget.category_code

    pr_id = await _requisition(client, requester, total=unit_price)
    async with bound_session(slug="nile") as session:
        from app.db.models.entities import PurchaseRequisition

        pr = (await session.execute(
            select(PurchaseRequisition).where(PurchaseRequisition.id == pr_id))).scalar_one()
        pr.cost_center_id = "cc-1"
        pr.category_code = category
        pr.total_estimate = Decimal(unit_price)
        await session.commit()
    assert (await client.post(f"/api/v1/requests/{pr_id}/submit",
                              headers=requester["headers"])).status_code == 200

    suppliers = (await client.get("/api/v1/suppliers", headers=manager["headers"],
                                  params={"page_size": 1})).json()["items"]
    rfq = await client.post("/api/v1/rfqs", headers=manager["headers"], json={
        "pr_id": pr_id, "supplier_ids": [suppliers[0]["id"]], "deadline_days": 7,
    })
    rfq_id = rfq.json()["id"]
    await client.post(f"/api/v1/rfqs/{rfq_id}/dispatch", headers=manager["headers"], json={})
    detail = (await client.get(f"/api/v1/rfqs/{rfq_id}", headers=manager["headers"])).json()
    supplier_id = detail["suppliers"][0]["supplier_id"]
    await client.post(f"/api/v1/rfqs/{rfq_id}/simulate-reply", headers=manager["headers"],
                      json={"supplier_id": supplier_id, "unit_price": unit_price,
                            "lead_time_days": 10})
    offers = (await client.get(f"/api/v1/rfqs/{rfq_id}", headers=manager["headers"])).json()
    offer_id = next(row["id"] for row in offers["offers"] if row["supplier_id"] == supplier_id)

    from app.services import po as po_service

    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        rfq_row = (await session.execute(select(RFQ).where(RFQ.id == rfq_id))).scalar_one()
        offer_row = (await session.execute(select(Offer).where(Offer.id == offer_id))).scalar_one()
        po = await po_service.create_po_for_offer(session, tenant, rfq_row, offer_row, created_by=None)
        # The step that committed this award. Its role and its approver's limit are what a
        # cancellation is measured against, exactly as they were when the order was issued.
        session.add(Approval(tenant_id=tenant.id, rfq_id=rfq_id, offer_id=offer_id, step_no=1,
                             approver_role=approver_role, status="approved", amount=po.amount,
                             currency="EGP", decision="approve", decided_at=datetime.now(UTC)))
        await session.flush()
        # The award path passes this step to create_po_for_offer; the fixture needs the order's own
        # amount to build it, so it records the same link just after.
        po.award_approval_id = (await session.execute(
            select(Approval).where(Approval.rfq_id == rfq_id))).scalars().first().id
        await session.commit()
        qty = Decimal(str(po.lines[0]["quantity"]))
        price = Decimal(str(po.lines[0]["unit_price"]))
        return {"po_id": po.id, "code": po.code, "rfq_id": rfq_id, "budget_id": budget_id,
                "amount": Decimal(str(po.amount)), "qty": qty, "price": price,
                "half": (qty / 2), "half_value": (qty / 2) * price}


async def _state(budget_id: str) -> dict:
    async with bound_session(slug="nile") as session:
        budget = (await session.execute(select(Budget).where(Budget.id == budget_id))).scalar_one()
        return await budget_service.budget_state(session, budget.tenant_id, budget_id)


async def _releases(po_id: str) -> list[BudgetLedgerEntry]:
    async with bound_session(slug="nile") as session:
        return list((await session.execute(
            select(BudgetLedgerEntry).where(BudgetLedgerEntry.ref_type == "purchase_order",
                                            BudgetLedgerEntry.ref_id == po_id,
                                            BudgetLedgerEntry.kind == "release")
        )).scalars().all())


async def _cancel(client, po_id: str, actor, *, reason: str = "wrong supplier was awarded"):
    return await client.post(f"/api/v1/purchase-orders/{po_id}/cancel", headers=actor["headers"],
                             json={"reason": reason})


async def _receive(client, po_id: str, warehouse, *, accepted: Decimal) -> dict:
    detail = (await client.get(f"/api/v1/purchase-orders/{po_id}",
                              headers=warehouse["headers"])).json()
    body = {"lines": [{"line_no": detail["lines"][0]["line_no"], "received_qty": str(accepted),
                       "accepted_qty": str(accepted)}], "warehouse": "Cairo stores"}
    response = await client.post(f"/api/v1/purchase-orders/{po_id}/receipts",
                                 headers=warehouse["headers"], json=body)
    assert response.status_code == 201, response.text
    return response.json()


async def _confirm(client, receipt_id: str, requester) -> None:
    response = await client.post(f"/api/v1/receipts/{receipt_id}/confirm", headers=requester["headers"],
                                 json={"quantity_ok": True, "quality_ok": True, "spec_ok": True})
    assert response.status_code == 200, response.text


async def _invoice(client, order: dict, finance, *, quantity: Decimal) -> dict:
    response = await client.post(
        f"/api/v1/purchase-orders/{order['po_id']}/invoices", headers=finance["headers"],
        json={"number": f"INV-{uuid.uuid4().hex[:8]}",
              "lines": [{"line_no": 1, "quantity": str(quantity),
                         "unit_price": str(order["price"])}]})
    assert response.status_code == 201, response.text
    return response.json()


# ------------------------------------------------------------------ the plain case
async def test_cancelling_an_issued_order_gives_its_commitment_back(client, requester, buyer, manager):
    order = await _order(client, manager, requester, buyer)
    before = await _state(order["budget_id"])
    assert Decimal(before["committed"]) == order["amount"], before

    response = await _cancel(client, order["po_id"], admin)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "cancelled"
    assert body["from_status"] == "issued"
    assert body["route"] == "nothing_to_unwind", body["obligations"]
    assert Decimal(body["budget"]["released"]) == order["amount"]

    after = await _state(order["budget_id"])
    assert Decimal(after["committed"]) == Decimal("0"), after
    assert Decimal(after["consumed"]) == Decimal("0"), after
    assert Decimal(after["available"]) == Decimal(after["amount"]), after


async def test_the_cancellation_is_on_the_audit_trail_with_who_when_and_why(client, requester, buyer,
                                                                           manager):
    order = await _order(client, manager, requester, buyer)
    assert (await _cancel(client, order["po_id"], manager,
                          reason="the wrong supplier was awarded")).status_code == 200
    async with bound_session(slug="nile") as session:
        rows = list((await session.execute(
            select(AuditLog).where(AuditLog.entity_id == order["po_id"],
                                   AuditLog.action == "po.cancelled"))).scalars().all())
    assert len(rows) == 1, [row.action for row in rows]
    row = rows[0]
    assert row.actor_id and row.actor_label, "the trail has to say who cancelled it"
    assert row.created_at is not None
    assert "the wrong supplier was awarded" in str(row.after), row.after
    assert str(row.after.get("from_status")) == "issued"
    assert Decimal(str(row.after.get("released"))) == order["amount"]


async def test_a_cancellation_needs_a_reason(client, requester, buyer, manager, admin):
    order = await _order(client, manager, requester, buyer)
    empty = await client.post(f"/api/v1/purchase-orders/{order['po_id']}/cancel", headers=admin["headers"], json={"reason": "   "})
    assert empty.status_code == 422, empty.text
    async with bound_session(slug="nile") as session:
        po = (await session.execute(
            select(PurchaseOrder).where(PurchaseOrder.id == order["po_id"]))).scalar_one()
    assert po.status == "issued", "a refused cancellation must not half-apply"


# ------------------------------------------------------------------ twice, and twice at once
async def test_the_second_cancellation_is_refused_and_releases_nothing_more(client, requester, buyer,
                                                                           manager):
    order = await _order(client, manager, requester, buyer)
    first = await _cancel(client, order["po_id"], admin)
    assert first.status_code == 200, first.text
    second = await _cancel(client, order["po_id"], admin)
    assert second.status_code == 409, second.text
    assert "already cancelled" in second.text.lower(), second.text

    assert len(await _releases(order["po_id"])) == 1, "the commitment came back twice"
    after = await _state(order["budget_id"])
    assert Decimal(after["committed"]) == Decimal("0"), after
    assert Decimal(after["available"]) == Decimal(after["amount"]), after


@pytest.mark.skipif(
    settings.database_url.startswith("sqlite"),
    reason=(
        "row locks are a no-op on SQLite, and the suite only ever runs on SQLite: the CI `postgres` "
        "job runs migrations, RLS, the seed and scripts/concurrency_check.py, not pytest. So 'exactly "
        "one winner' is proven by scripts/concurrency_check.py scenario E, which that job does run, "
        "and this test is the same race stated for whoever runs the suite on PostgreSQL. What any "
        "engine can prove is in test_two_cancellations_at_once_never_release_the_money_twice"
    ),
)
async def test_cancellation_twice_at_once_lands_once(client, requester, buyer, manager):
    order = await _order(client, manager, requester, buyer)

    async def fire(_index: int):
        return await _cancel(client, order["po_id"], admin)

    answers = await asyncio.gather(*(fire(index) for index in range(5)), return_exceptions=True)
    statuses = [row.status_code if hasattr(row, "status_code") else repr(row) for row in answers]
    assert all(isinstance(code, int) for code in statuses), statuses
    assert all(code < 500 for code in statuses), statuses
    assert sum(1 for code in statuses if code == 200) == 1, statuses
    assert len(await _releases(order["po_id"])) == 1
    async with bound_session(slug="nile") as session:
        trail = (await session.execute(
            select(func.count()).select_from(AuditLog)
            .where(AuditLog.entity_id == order["po_id"], AuditLog.action == "po.cancelled")
        )).scalar_one()
    assert trail == 1, f"the order was cancelled {trail} times"


async def test_two_cancellations_at_once_never_release_the_money_twice(client, requester, buyer,
                                                                      manager):
    """The money invariant, on any engine: whatever the race does, the commitment returns once."""
    order = await _order(client, manager, requester, buyer)
    answers = await asyncio.gather(_cancel(client, order["po_id"], admin),
                                   _cancel(client, order["po_id"], admin),
                                   return_exceptions=True)
    for answer in answers:
        if hasattr(answer, "status_code"):
            assert answer.status_code < 500, answer.text
    releases = await _releases(order["po_id"])
    assert len(releases) <= 1, [str(row.amount) for row in releases]
    after = await _state(order["budget_id"])
    assert Decimal(after["available"]) <= Decimal(after["amount"]), after
    assert Decimal(after["committed"]) == Decimal("0"), after


# ------------------------------------------------------------------ authority
async def test_a_buyer_cannot_cancel_an_order(client, requester, buyer):
    order = await _order(client, manager, requester, buyer)
    response = await _cancel(client, order["po_id"], buyer)
    assert response.status_code == 403, response.text
    assert "po:cancel" in response.text or "Missing permission" in response.text, response.text
    async with bound_session(slug="nile") as session:
        po = (await session.execute(
            select(PurchaseOrder).where(PurchaseOrder.id == order["po_id"]))).scalar_one()
    assert po.status == "issued"


async def test_a_manager_below_the_amount_that_was_approved_cannot_cancel(client, requester, buyer,
                                                                         manager, finance):
    """The award was committed by a finance step, so procurement's own limit cannot give it back."""
    order = await _order(client, manager, requester, buyer, unit_price="1000",
                         approver_role="finance_approver")
    refused = await _cancel(client, order["po_id"], manager)
    assert refused.status_code == 403, refused.text
    assert "finance_approver" in refused.text or "limit" in refused.text.lower(), refused.text
    async with bound_session(slug="nile") as session:
        po = (await session.execute(
            select(PurchaseOrder).where(PurchaseOrder.id == order["po_id"]))).scalar_one()
    assert po.status == "issued", "a refused cancellation must not half-apply"

    allowed = await _cancel(client, order["po_id"], finance)
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["status"] == "cancelled"


async def test_the_refused_attempt_is_recorded_against_the_order(client, requester, buyer, manager):
    """An attempt to cancel without the award's authority is what an auditor looks for."""
    order = await _order(client, manager, requester, buyer, approver_role="finance_approver")
    assert (await _cancel(client, order["po_id"], manager)).status_code == 403
    async with bound_session(slug="nile") as session:
        rows = list((await session.execute(
            select(AuditLog).where(AuditLog.entity_id == order["po_id"],
                                   AuditLog.action == "po.cancel_refused"))).scalars().all())
    assert rows, "the refusal left no trace"
    assert "wrong_role" in str(rows[0].after).lower(), rows[0].after


async def test_a_cancellation_with_no_award_on_record_still_needs_the_limit(client, buyer, manager,
                                                                          admin):
    """A seeded or imported order has no approving step: the award's limit is still the bar."""
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        # An RFQ with no approved step at all: the premise of this test is an order that has no
        # award on record, so it must not borrow the demo RFQ's approvals.
        rfq = RFQ(tenant_id=tenant.id, code=f"RFQ-NOAWARD-{uuid.uuid4().hex[:6]}",
                  title="No award on record", status="closed", currency="EGP")
        session.add(rfq)
        await session.flush()
        po = PurchaseOrder(tenant_id=tenant.id, code=f"PO-SEED-{uuid.uuid4().hex[:6]}",
                           rfq_id=rfq.id, supplier_id="s-1", amount=Decimal("9000000"),
                           currency="EGP", status="issued", issued_at=datetime.now(UTC),
                           lines=[{"description": "x", "quantity": "1", "uom": "ea",
                                   "unit_price": "9000000", "line_total": "9000000"}])
        session.add(po)
        await session.commit()
        po_id = po.id
    refused = await _cancel(client, po_id, manager)
    assert refused.status_code == 403, refused.text
    # The administrator's limit covers it, so the order is not stranded.
    allowed = await _cancel(client, po_id, admin)
    assert allowed.status_code == 200, allowed.text


# ------------------------------------------------------------------ after a partial receipt
async def test_cancelling_after_a_partial_receipt_keeps_the_spend_and_asks_for_a_return(
        client, requester, buyer, manager, warehouse):
    order = await _order(client, manager, requester, buyer)
    receipt = await _receive(client, order["po_id"], warehouse, accepted=order["half"])
    before = await _state(order["budget_id"])
    assert Decimal(before["consumed"]) == order["half_value"], before

    response = await _cancel(client, order["po_id"], admin)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["from_status"] == "partially_received", body
    assert body["route"] == "return_goods", body["obligations"]
    assert Decimal(body["budget"]["released"]) == order["amount"] - order["half_value"], body["budget"]
    assert Decimal(body["budget"]["consumed_kept"]) == order["half_value"], body["budget"]

    after = await _state(order["budget_id"])
    # The goods are in the warehouse: the money they cost is spent, and only the undelivered
    # remainder comes back. Releasing the whole order would report money as free that is already gone.
    assert Decimal(after["consumed"]) == order["half_value"], after
    assert Decimal(after["committed"]) == Decimal("0"), after
    assert Decimal(after["available"]) == Decimal(after["amount"]) - order["half_value"], after

    returns = body["obligations"]["goods_returns"]
    assert len(returns) == 1 and returns[0]["code"] == receipt["code"], returns
    assert Decimal(returns[0]["value"]) == order["half_value"], returns


async def test_the_cancelled_screen_state_names_the_return_and_offers_no_second_cancel(
        client, requester, buyer, manager, warehouse):
    order = await _order(client, manager, requester, buyer)
    await _receive(client, order["po_id"], warehouse, accepted=order["half"])
    assert (await _cancel(client, order["po_id"], admin)).status_code == 200

    detail = (await client.get(f"/api/v1/purchase-orders/{order['po_id']}",
                              headers=manager["headers"])).json()
    assert detail["status"] == "cancelled"
    assert detail["status_label"] == "Cancelled" and detail["status_label_ar"]
    assert detail["can_cancel"] is False
    assert detail["cancel_blocked_reason"], "the screen has to say why there is no button"
    assert detail["next_status"] is None and detail["can_close"] is False
    assert detail["cancelled_at"] and detail["cancelled_by"]
    assert detail["cancel_reason"]
    assert detail["cancellation"]["route"] == "return_goods"
    assert detail["cancellation_obligations"]["goods_returns"][0]["code"]
    kinds = [event["kind"] for event in detail["timeline"]]
    assert "cancelled" in kinds, kinds


async def test_a_cancelled_order_cannot_be_shipped_received_closed_or_sent(client, requester, buyer,
                                                                         manager, warehouse):
    order = await _order(client, manager, requester, buyer)
    assert (await _cancel(client, order["po_id"], admin)).status_code == 200

    shipped = await client.post(f"/api/v1/purchase-orders/{order['po_id']}/ship",
                                headers=manager["headers"], params={"carrier": "Nile"})
    assert shipped.status_code == 409, shipped.text

    receipt = await client.post(
        f"/api/v1/purchase-orders/{order['po_id']}/receipts", headers=warehouse["headers"],
        json={"lines": [{"line_no": 1, "received_qty": "1", "accepted_qty": "1"}]})
    assert receipt.status_code == 422, receipt.text

    closed = await client.post(f"/api/v1/purchase-orders/{order['po_id']}/close",
                               headers=manager["headers"], params={"reason": "x"})
    assert closed.status_code == 409, closed.text

    sent = await client.get(f"/api/v1/purchase-orders/{order['po_id']}/send-status",
                            headers=manager["headers"])
    assert sent.status_code == 200
    assert sent.json()["allowed"] is False, sent.json()
    assert "cancelled" in sent.json()["reason"].lower(), sent.json()


# ------------------------------------------------------------------ with an invoice on record
async def test_cancelling_an_invoiced_order_asks_for_a_credit_and_blocks_approval(
        client, requester, buyer, manager, warehouse, finance):
    order = await _order(client, manager, requester, buyer)
    receipt = await _receive(client, order["po_id"], warehouse, accepted=order["qty"])
    await _confirm(client, receipt["receipt_id"], requester)
    invoice = await _invoice(client, order, finance, quantity=order["qty"])
    assert invoice["match"]["status"] == "matched", invoice["match"]

    response = await _cancel(client, order["po_id"], admin)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["route"] == "return_goods_and_credit_invoice", body["obligations"]
    credits = body["obligations"]["invoice_credits"]
    assert len(credits) == 1, credits
    assert Decimal(credits[0]["open_credit"]) == order["amount"], credits
    assert credits[0]["number"] == invoice["number"]

    # An invoice against a cancelled order is paper to be credited, never money to be paid.
    approved = await client.post(f"/api/v1/invoices/{invoice['invoice_id']}/approve",
                                 headers=finance["headers"], json={"comment": "pay it"})
    assert approved.status_code == 409, approved.text
    assert "cancelled" in approved.text.lower(), approved.text

    again = await client.post(
        f"/api/v1/purchase-orders/{order['po_id']}/invoices", headers=finance["headers"],
        json={"number": f"INV-{uuid.uuid4().hex[:8]}",
              "lines": [{"line_no": 1, "quantity": "1", "unit_price": "1000"}]})
    assert again.status_code == 409, again.text


async def test_a_credit_note_recorded_later_closes_its_obligation(client, requester, buyer, manager,
                                                                 warehouse, finance):
    """The obligation is derived, not frozen: crediting the invoice settles it on the same screen."""
    order = await _order(client, manager, requester, buyer)
    receipt = await _receive(client, order["po_id"], warehouse, accepted=order["qty"])
    await _confirm(client, receipt["receipt_id"], requester)
    invoice = await _invoice(client, order, finance, quantity=order["qty"])
    assert (await _cancel(client, order["po_id"], admin)).status_code == 200

    from app.db.models.entities import SupplierInvoice as InvoiceRow
    from app.services import invoicing

    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        row = (await session.execute(
            select(InvoiceRow).where(InvoiceRow.id == invoice["invoice_id"]))).scalar_one()
        note = await invoicing.issue_credit_note(session, tenant, row,
                                                 number=f"CN-{uuid.uuid4().hex[:6]}",
                                                 amount=str(order["amount"]),
                                                 reason="order cancelled")
        await session.commit()
    assert note["ok"] is True, note

    detail = (await client.get(f"/api/v1/purchase-orders/{order['po_id']}",
                              headers=manager["headers"])).json()
    assert detail["cancellation_obligations"]["invoice_credits"] == [], \
        detail["cancellation_obligations"]


# ------------------------------------------------------------------ the totals
async def test_a_cancelled_order_is_not_spend_on_the_dashboard(client, requester, buyer, manager):
    from app.services import analytics

    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        before = await analytics.spend_breakdown(session, tenant)
        kpis_before = await analytics.kpis(session, tenant)

    order = await _order(client, manager, requester, buyer)
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        during = await analytics.spend_breakdown(session, tenant)
    assert Decimal(during["total"]) == Decimal(before["total"]) + order["amount"], during

    assert (await _cancel(client, order["po_id"], admin)).status_code == 200

    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        after = await analytics.spend_breakdown(session, tenant)
        kpis_after = await analytics.kpis(session, tenant)
    assert Decimal(after["total"]) == Decimal(before["total"]), after
    assert kpis_after["purchase_orders_cancelled"] == kpis_before.get(
        "purchase_orders_cancelled", 0) + 1
    assert kpis_after["purchase_orders"] == kpis_before["purchase_orders"], \
        "a cancelled order must not count as an order that still stands"


async def test_a_cancelled_order_holds_nothing_on_its_budget(client, requester, buyer, manager):
    """The budget question the task named: the money is back, not merely marked cancelled."""
    order = await _order(client, manager, requester, buyer)
    assert (await _cancel(client, order["po_id"], admin)).status_code == 200
    async with bound_session(slug="nile") as session:
        budget = (await session.execute(
            select(Budget).where(Budget.id == order["budget_id"]))).scalar_one()
        state = await budget_service.budget_state(session, budget.tenant_id, budget.id)
        rows = list((await session.execute(
            select(BudgetLedgerEntry).where(BudgetLedgerEntry.budget_id == budget.id)
        )).scalars().all())
    assert Decimal(state["committed"]) == Decimal("0"), state
    assert Decimal(state["available"]) == Decimal(state["amount"]), state
    assert any(row.kind == "release" and row.ref_type == "purchase_order" for row in rows), \
        [(row.kind, row.ref_type) for row in rows]


async def test_cancelling_a_closed_order_is_possible_and_releases_nothing_more(client, requester,
                                                                            buyer, manager,
                                                                            warehouse):
    """`closed` is the end of a delivery, not the end of the company's ability to unwind it."""
    order = await _order(client, manager, requester, buyer)
    receipt = await _receive(client, order["po_id"], warehouse, accepted=order["qty"])
    await _confirm(client, receipt["receipt_id"], requester)
    closed = await client.post(f"/api/v1/purchase-orders/{order['po_id']}/close",
                               headers=manager["headers"], params={"reason": "delivered"})
    assert closed.status_code == 200, closed.text

    response = await _cancel(client, order["po_id"], admin)
    assert response.status_code == 200, response.text
    assert response.json()["from_status"] == "closed"
    assert Decimal(response.json()["budget"]["released"]) == Decimal("0")
    # The goods arrived, so the spend stays and the return is what has to happen.
    assert Decimal(response.json()["budget"]["consumed_kept"]) == order["amount"]


# ------------------------------------------------------------------ what a cancellation closes
async def test_an_invoice_approved_before_the_cancellation_can_no_longer_be_paid(
        client, requester, buyer, manager, warehouse, finance):
    """Approval happens before the cancellation; payment and posting happen after it.

    `approve_invoice` refusing on a cancelled order closes only the first door. The invoice was
    already approved, so `record_payment` and the posting path would still take it — money leaving
    against an order that no longer stands. Cancelling moves the still-open invoice to `disputed`,
    which is what both of them check.
    """
    order = await _order(client, manager, requester, buyer)
    receipt = await _receive(client, order["po_id"], warehouse, accepted=order["qty"])
    await _confirm(client, receipt["receipt_id"], requester)
    invoice = await _invoice(client, order, finance, quantity=order["qty"])
    approved = await client.post(f"/api/v1/invoices/{invoice['invoice_id']}/approve",
                                 headers=finance["headers"], json={"comment": "matched"})
    assert approved.status_code == 200, approved.text

    assert (await _cancel(client, order["po_id"], admin)).status_code == 200

    async with bound_session(slug="nile") as session:
        from app.db.models.entities import SupplierInvoice as InvoiceRow

        row = (await session.execute(
            select(InvoiceRow).where(InvoiceRow.id == invoice["invoice_id"]))).scalar_one()
        assert row.status == "disputed", row.status
        assert "[order cancelled]" in (row.notes or "")

    payment = await client.post(
        f"/api/v1/invoices/{invoice['invoice_id']}/payments", headers=finance["headers"],
        json={"amount": str(order["amount"]), "method": "bank_transfer",
              "reference": f"TRF-{uuid.uuid4().hex[:8]}"})
    assert payment.status_code == 422, payment.text
    assert "disputed" in payment.text.lower() or "approve" in payment.text.lower(), payment.text


async def test_a_cancelled_order_cannot_be_pushed_to_the_erp(client, requester, buyer, manager):
    order = await _order(client, manager, requester, buyer)
    assert (await _cancel(client, order["po_id"], admin)).status_code == 200
    export = await client.post(f"/api/v1/purchase-orders/{order['po_id']}/export-erp",
                               headers=manager["headers"])
    assert export.status_code == 409, export.text
    assert "cancelled" in export.text.lower(), export.text


async def test_the_erp_reversal_is_raised_when_the_order_had_already_been_exported(
        client, requester, buyer, manager):
    order = await _order(client, manager, requester, buyer)
    async with bound_session(slug="nile") as session:
        po = (await session.execute(
            select(PurchaseOrder).where(PurchaseOrder.id == order["po_id"]))).scalar_one()
        po.erp_status = "exported"
        await session.commit()

    assert (await _cancel(client, order["po_id"], admin)).status_code == 200
    async with bound_session(slug="nile") as session:
        rows = list((await session.execute(
            select(AuditLog).where(AuditLog.entity_id == order["po_id"],
                                   AuditLog.action == "po.cancel_erp_reversal_required"))).scalars().all())
    assert rows, "the ERP still holds an order the platform gave back, and nothing said so"


async def test_the_lifecycle_rail_says_cancelled_instead_of_in_progress(client, requester, buyer,
                                                                      manager, warehouse):
    order = await _order(client, manager, requester, buyer)
    await _receive(client, order["po_id"], warehouse, accepted=order["half"])
    assert (await _cancel(client, order["po_id"], admin)).status_code == 200

    view = (await client.get(f"/api/v1/purchase-orders/{order['po_id']}/lifecycle",
                             headers=manager["headers"])).json()
    assert view["cancelled"] is True, view
    assert view["current_label_en"] == "Cancelled", view
    assert view["current_label_ar"] == "ملغى", view
    assert "cancelled" in view["next_action_en"].lower(), view
    # A stage is done because it was recorded, not because the evidence reached further: the receipt
    # happened, and nothing after it did.
    states = {row["code"]: row["state"] for row in view["stages"]}
    assert states["received_by_warehouse"] == "done", states
    assert states["confirmed_by_requester"] == "pending", states
    assert "current" not in states.values(), states


async def test_the_obligations_carry_what_the_ledger_will_actually_hand_back(client, requester,
                                                                           buyer, manager,
                                                                           warehouse):
    """The dialog promises money back, so the number comes from the ledger, not from the amount."""
    order = await _order(client, manager, requester, buyer)
    detail = (await client.get(f"/api/v1/purchase-orders/{order['po_id']}",
                              headers=manager["headers"])).json()
    assert detail["cancellation_obligations"]["budgeted"] is True
    assert Decimal(detail["cancellation_obligations"]["open_commitment"]) == order["amount"]

    await _receive(client, order["po_id"], warehouse, accepted=order["half"])
    detail = (await client.get(f"/api/v1/purchase-orders/{order['po_id']}",
                              headers=manager["headers"])).json()
    assert Decimal(detail["cancellation_obligations"]["open_commitment"]) == (
        order["amount"] - order["half_value"])

    assert (await _cancel(client, order["po_id"], admin)).status_code == 200
    detail = (await client.get(f"/api/v1/purchase-orders/{order['po_id']}",
                              headers=manager["headers"])).json()
    # After the fact the snapshot says what moved, and the live figure says nothing is left.
    assert Decimal(detail["cancellation"]["budget"]["released"]) == (
        order["amount"] - order["half_value"])
    assert Decimal(detail["cancellation_obligations"]["open_commitment"]) == Decimal("0")


async def test_an_order_outside_any_budget_says_so_instead_of_promising_money(client, buyer,
                                                                             manager, requester):
    """An uncoded order releases nothing, and the preview has to say that rather than the amount."""
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        rfq = (await session.execute(
            select(RFQ).where(RFQ.tenant_id == tenant.id).order_by(RFQ.created_at))).scalars().first()
        po = PurchaseOrder(tenant_id=tenant.id, code=f"PO-NOBUD-{uuid.uuid4().hex[:6]}",
                           rfq_id=rfq.id, supplier_id="s-1", amount=Decimal("1000"),
                           currency="EGP", status="issued", issued_at=datetime.now(UTC),
                           lines=[{"description": "x", "quantity": "1", "uom": "ea",
                                   "unit_price": "1000", "line_total": "1000"}])
        session.add(po)
        await session.commit()
        po_id = po.id
    detail = (await client.get(f"/api/v1/purchase-orders/{po_id}",
                              headers=manager["headers"])).json()
    obligations = detail["cancellation_obligations"]
    assert obligations["budgeted"] is False, obligations
    assert Decimal(obligations["open_commitment"]) == Decimal("0"), obligations


async def test_the_cancelling_authority_comes_from_the_chain_that_produced_the_order(
        client, requester, buyer):
    """A second chain on the same RFQ must not lend its authority to this order.

    The committing step is the last step of the chain that awarded the order. Another chain on the
    same RFQ - a re-award, a chain for a different category or amount - can carry a higher step
    number, and if the authority is resolved across chains instead of within one, the cancel gate
    ends up demanding that chain's role: the people who actually committed this spend are refused,
    and whoever holds the foreign chain's role can unwind it. Two chains, one order, one answer.
    """
    order = await _order(client, manager, requester, buyer)
    issued = datetime.now(UTC) - timedelta(days=1)
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        po = (await session.execute(
            select(PurchaseOrder).where(PurchaseOrder.id == order["po_id"]))).scalar_one()
        # Start from the chains alone: the fixture's standalone step would make the answer ambiguous.
        for row in (await session.execute(
                select(Approval).where(Approval.rfq_id == po.rfq_id))).scalars().all():
            await session.delete(row)
        await session.flush()

        award_chain = ApprovalChain(tenant_id=tenant.id, name="Award chain",
                                    min_amount=Decimal("0"), currency="EGP", is_active=True)
        session.add(award_chain)
        await session.flush()
        session.add(Approval(tenant_id=tenant.id, rfq_id=po.rfq_id, chain_id=award_chain.id,
                             step_no=1, approver_role="controller", status="approved",
                             amount=po.amount, currency="EGP", decision="approve",
                             decided_at=issued - timedelta(days=2)))
        committing = Approval(tenant_id=tenant.id, rfq_id=po.rfq_id, chain_id=award_chain.id,
                              step_no=2, approver_role="procurement_manager", status="approved",
                              amount=po.amount, currency="EGP", decision="approve",
                              decided_at=issued - timedelta(days=1))
        session.add(committing)

        # A different award on the same RFQ: its own chain, a higher step number, another amount,
        # decided after this order was issued.
        other_chain = ApprovalChain(tenant_id=tenant.id, name="Re-award chain",
                                    min_amount=Decimal("0"), currency="EGP", is_active=True)
        session.add(other_chain)
        await session.flush()
        session.add(Approval(tenant_id=tenant.id, rfq_id=po.rfq_id, chain_id=other_chain.id,
                             step_no=9, approver_role="auditor", status="approved",
                             amount=Decimal(str(po.amount)) * 2, currency="EGP",
                             decision="approve", decided_at=datetime.now(UTC)))
        po.issued_at = issued
        po.award_approval_id = committing.id
        await session.commit()

        from app.services import po_cancel

        resolved = await po_cancel.award_approval(session, tenant, po)
        assert resolved is not None
        assert (resolved.chain_id, resolved.step_no, resolved.approver_role) == (
            award_chain.id, 2, "procurement_manager"), (
            "the cancelling authority was resolved outside the chain that produced this order: "
            f"step {resolved.step_no}, role {resolved.approver_role}, chain {resolved.chain_id}")


async def test_an_order_that_does_not_record_its_award_approval_is_refused_not_guessed(
        client, requester, buyer, manager):
    """The RFQ carries approved steps but the order does not say which one authorised it.

    The authority is knowable and was not recorded. Picking a chain for it is how the wrong person
    gets to give the money back, so the cancellation is refused with the missing fact named and
    nothing is released, rather than resolved by a guess.
    """
    order = await _order(client, manager, requester, buyer)
    async with bound_session(slug="nile") as session:
        po = (await session.execute(
            select(PurchaseOrder).where(PurchaseOrder.id == order["po_id"]))).scalar_one()
        po.award_approval_id = None
        await session.commit()
    refused = await _cancel(client, order["po_id"], manager)
    assert refused.status_code == 403, refused.text
    assert "does not record which approval" in refused.text, refused.text
    assert await _releases(order["po_id"]) == []


async def test_cancelling_an_order_revokes_the_budget_override_it_carried(
        client, requester, buyer, manager):
    """The commitment comes back, and the permission to spend past the cap does not stay behind.

    An override is a named grant on a document. Cancelling the document leaves the budget screen
    holding a live grant on a dead order, which is the release arithmetic's mirror image: the money
    is back and something still says it may be spent.
    """
    order = await _order(client, manager, requester, buyer)
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        budget = (await session.execute(
            select(Budget).where(Budget.id == order["budget_id"]))).scalar_one()
        granted = await budget_service.grant_override(
            session, tenant, budget, ref_type="purchase_order", ref_id=order["po_id"],
            amount=Decimal("5000"), reason="urgent spares, approved by the plant manager",
            granted_by="u-plant-manager")
        await session.commit()
        override_id = granted["override_id"]

    allowed = await _cancel(client, order["po_id"], admin)
    assert allowed.status_code == 200, allowed.text

    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        row = (await session.execute(
            select(BudgetOverride).where(BudgetOverride.id == override_id))).scalar_one()
        assert row.status == "revoked", row.status
        assert row.revoke_reason.startswith(f"order {order['code']}"), row.revoke_reason
        budget = (await session.execute(
            select(Budget).where(Budget.id == order["budget_id"]))).scalar_one()
        assert await budget_service.find_override(
            session, tenant, budget, ref_type="purchase_order", ref_id=order["po_id"]) is None


async def test_the_repair_command_links_what_it_can_and_names_what_it_cannot(
        client, requester, buyer, manager):
    """The refusal for an unlinked order tells an operator to record the approval; this is the tool.

    It applies the same rule the migration backfilled with, links the order it can resolve, and
    reports the ambiguous one with its id instead of picking a chain for it. Run with --dry-run it
    writes nothing.
    """
    from app.services import award_link

    resolvable = await _order(client, manager, requester, buyer)
    ambiguous = await _order(client, manager, requester, buyer)
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        po = (await session.execute(
            select(PurchaseOrder).where(PurchaseOrder.id == resolvable["po_id"]))).scalar_one()
        po.award_approval_id = None
        # Two chains decided at the same moment on the second order's RFQ: nothing separates them.
        other = (await session.execute(
            select(PurchaseOrder).where(PurchaseOrder.id == ambiguous["po_id"]))).scalar_one()
        other.award_approval_id = None
        decided = datetime.now(UTC) - timedelta(days=3)
        chains = []
        for role in ("procurement_manager", "auditor"):
            chain = ApprovalChain(tenant_id=tenant.id, name=f"Tie {role}", min_amount=Decimal("0"),
                                  currency="EGP", is_active=True)
            session.add(chain)
            await session.flush()
            chains.append(chain)
            session.add(Approval(tenant_id=tenant.id, rfq_id=other.rfq_id, chain_id=chain.id,
                                 step_no=1, approver_role=role, status="approved",
                                 amount=other.amount, currency="EGP", decision="approve",
                                 decided_at=decided))
        await session.commit()

        dry = await award_link.link_unlinked_orders(session, tenant=tenant, dry_run=True)
        await session.rollback()
        assert {row["order_id"] for row in dry["linked"]} >= {resolvable["po_id"]}, dry["linked"]
        assert any(row["order_id"] == ambiguous["po_id"] for row in dry["ambiguous"]), dry["ambiguous"]

    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        report = await award_link.link_unlinked_orders(session, tenant=tenant)
        await session.commit()
        assert any(row["order_id"] == resolvable["po_id"] for row in report["linked"]), report
        leftover = [row for row in report["ambiguous"] if row["order_id"] == ambiguous["po_id"]]
        assert leftover, report["ambiguous"]
        assert leftover[0]["candidate_approval_ids"], leftover[0]

    async with bound_session(slug="nile") as session:
        po = (await session.execute(
            select(PurchaseOrder).where(PurchaseOrder.id == resolvable["po_id"]))).scalar_one()
        assert po.award_approval_id, "the resolvable order was not linked"
        other = (await session.execute(
            select(PurchaseOrder).where(PurchaseOrder.id == ambiguous["po_id"]))).scalar_one()
        assert other.award_approval_id is None, "an ambiguous order was linked by a guess"
