"""Budget enforcement on the documents: a requisition is checked, a PO hardens the commitment.

The requisition is coded to a budget scope (cost centre + category) and the submit endpoint checks
it. With `BUDGET_ENFORCEMENT_ENABLED=false` the movement is recorded and nothing is refused, which is
what keeps an existing install working unchanged.
"""
from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy import select
from tenant_db import bound_session

from app.db.models.entities import (
    AuditLog,
    Budget,
    BudgetLedgerEntry,
    PurchaseOrder,
    PurchaseRequisition,
    Tenant,
)
from app.services import budget as budget_service


async def _tenant(session) -> Tenant:
    return (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()


async def _budget(session, tenant, *, amount: str, cost_center_id: str = "cc-1",
                  category: str | None = None) -> Budget:
    # A unique scope per call: the suite shares one database, and two envelopes cannot overlap.
    category = category or f"CAT-{uuid.uuid4().hex[:8]}"
    return await budget_service.create_budget(
        session, tenant, code=f"B-{category}-{amount}", name="Steel", name_ar="صلب",
        period_start=datetime(2026, 1, 1, tzinfo=UTC), period_end=datetime(2026, 12, 31, tzinfo=UTC),
        cost_center_id=cost_center_id, category_code=category, amount=Decimal(amount),
        currency="EGP", actor_id=None,
    )


async def _requisition(client, requester, *, total: str = "5000") -> str:
    created = await client.post("/api/v1/intake/text", headers=requester["headers"], json={
        "text": f"Need 10 t rebar 16mm, target {total} EGP per ton.", "title": "Budget fixture",
    })
    pr_id = created.json()["id"]
    detail = (await client.get(f"/api/v1/requests/{pr_id}", headers=requester["headers"])).json()
    for question in detail.get("clarifications", []):
        if question["status"] == "open":
            await client.post(f"/api/v1/requests/{pr_id}/clarifications/{question['id']}/answer",
                              headers=requester["headers"], json={"answer": "ASTM A615"})
    return pr_id


async def _code_to_budget(pr_id: str, *, cost_center_id: str = "cc-1", category: str,
                          total: str | None = None) -> None:
    """The scope coding step (cost centre + category). It has no screen yet; the API path is next."""
    async with bound_session(slug="nile") as session:
        pr = (await session.execute(
            select(PurchaseRequisition).where(PurchaseRequisition.id == pr_id))).scalar_one()
        pr.cost_center_id = cost_center_id
        pr.category_code = category
        if total is not None:
            pr.total_estimate = Decimal(total)
        await session.commit()


async def _ledger(budget_id: str) -> list[BudgetLedgerEntry]:
    async with bound_session(slug="nile") as session:
        return list((await session.execute(
            select(BudgetLedgerEntry).where(BudgetLedgerEntry.budget_id == budget_id))).scalars().all())


async def test_an_over_budget_requisition_is_refused_when_enforcement_is_on(client, requester,
                                                                           monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "budget_enforcement_enabled", True, raising=False)
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        budget = await _budget(session, tenant, amount="1000")
        await session.commit()
        budget_id, category = budget.id, budget.category_code
    pr_id = await _requisition(client, requester)
    await _code_to_budget(pr_id, category=category, total="5000")

    response = await client.post(f"/api/v1/requests/{pr_id}/submit", headers=requester["headers"])
    assert response.status_code == 409, response.text
    body = response.json()
    # The refusal has to be actionable at the moment it happens: the code a screen translates, the
    # numbers a buyer acts on (requested and remaining), the envelope, and the remedies that fix it.
    assert body["code"] == "budget_exceeded", body
    assert body["requested"] == "5000.0000", body
    assert body["available"] == "1000.0000", body
    assert body["shortfall"] == "4000.0000", body
    assert body["budget_code"].startswith("B-"), body
    assert {remedy["action"] for remedy in body["remedies"]} == {"grant_override", "raise_cap"}
    assert body["mode"] == "enforce", body
    assert "5000.0000" in body["detail"] and "1000.0000" in body["detail"], (
        "the sentence a person reads carries the numbers too")

    assert await _ledger(budget_id) == [], "a refused requisition must not move the ledger"


async def test_the_same_requisition_is_recorded_but_not_refused_with_enforcement_off(client, requester,
                                                                                    monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "budget_enforcement_enabled", False, raising=False)
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        budget = await _budget(session, tenant, amount="1000")
        await session.commit()
        budget_id, category = budget.id, budget.category_code
    pr_id = await _requisition(client, requester)
    await _code_to_budget(pr_id, category=category, total="5000")

    response = await client.post(f"/api/v1/requests/{pr_id}/submit", headers=requester["headers"])
    assert response.status_code == 200, response.text
    assert response.json()["budget"]["enforced"] is False
    entries = await _ledger(budget_id)
    assert [entry.kind for entry in entries] == ["commit"]
    assert entries[0].amount == Decimal("5000.0000")


async def test_an_uncoded_requisition_is_refused_when_enforced_and_untouched_when_off(
        client, requester, monkeypatch):
    """A budget you cannot identify is a budget you cannot check, so an enforced tenant is told so.

    With enforcement off the same requisition is untouched, which is what keeps an install that never
    turns budgets on behaving exactly as it did.
    """
    from app.core.config import settings

    monkeypatch.setattr(settings, "budget_enforcement_enabled", True, raising=False)
    pr_id = await _requisition(client, requester)
    response = await client.post(f"/api/v1/requests/{pr_id}/submit", headers=requester["headers"])
    assert response.status_code == 409, response.text
    body = response.json()
    assert body["code"] == "budget_uncoded", body
    assert body["cost_center_id"] is None and body["category_code"] is None, body
    assert [remedy["action"] for remedy in body["remedies"]] == ["code_document"], body
    assert body["remedies"][0]["endpoint"].endswith(f"/requests/{pr_id}/coding"), body

    monkeypatch.setattr(settings, "budget_enforcement_enabled", False, raising=False)
    again = await client.post(f"/api/v1/requests/{pr_id}/submit", headers=requester["headers"])
    assert again.status_code == 200, again.text
    assert again.json()["budget"]["recorded_only"] is True, again.text
    assert again.json()["budget"]["not_recorded"] == "uncoded", again.text


@pytest.mark.parametrize("enforcement", [True, False])
async def test_issuing_a_po_hardens_the_commitment(client, requester, buyer, monkeypatch, enforcement, manager):
    from app.core.config import settings

    monkeypatch.setattr(settings, "budget_enforcement_enabled", enforcement, raising=False)
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        budget = await _budget(session, tenant, amount="100000")
        await session.commit()
        budget_id, category = budget.id, budget.category_code
    pr_id = await _requisition(client, requester, total="1000")
    await _code_to_budget(pr_id, category=category, total="1000")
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
                      json={"supplier_id": supplier_id, "unit_price": "1000", "lead_time_days": 10})
    offers = (await client.get(f"/api/v1/rfqs/{rfq_id}", headers=manager["headers"])).json()
    offer_id = next(o["id"] for o in offers["offers"] if o["supplier_id"] == supplier_id)

    # Issuing the order is the hardening step (the approval path calls the same function).
    from app.db.models.entities import RFQ, Offer
    from app.services import po as po_service

    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        rfq_row = (await session.execute(select(RFQ).where(RFQ.id == rfq_id))).scalar_one()
        offer_row = (await session.execute(select(Offer).where(Offer.id == offer_id))).scalar_one()
        await po_service.create_po_for_offer(session, tenant, rfq_row, offer_row, created_by=None)
        await session.commit()

    entries = await _ledger(budget_id)
    kinds = [entry.kind for entry in entries]
    assert "commit" in kinds and "release" in kinds, kinds
    po_entries = [entry for entry in entries if entry.ref_type == "purchase_order"]
    assert po_entries, "the PO must carry its own commitment"
    released = [entry for entry in entries if entry.ref_type == "requisition" and entry.kind == "release"]
    assert released, "the requisition reservation must be released when the order hardens it"


async def test_a_goods_receipt_turns_the_commitment_into_actual_spend(client, requester, buyer, manager):
    """Receiving is the moment the money is spent: committed falls, consumed rises, available holds."""
    from app.db.models.entities import RFQ, Offer
    from app.services import po as po_service
    from app.services import receiving as receiving_service

    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        budget = await _budget(session, tenant, amount="100000")
        await session.commit()
        budget_id, category = budget.id, budget.category_code

    pr_id = await _requisition(client, requester, total="1000")
    await _code_to_budget(pr_id, category=category, total="1000")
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
                      json={"supplier_id": supplier_id, "unit_price": "1000", "lead_time_days": 10})
    offer_id = next(o["id"] for o in (await client.get(f"/api/v1/rfqs/{rfq_id}",
                                                       headers=manager["headers"])).json()["offers"]
                    if o["supplier_id"] == supplier_id)

    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        rfq_row = (await session.execute(select(RFQ).where(RFQ.id == rfq_id))).scalar_one()
        offer_row = (await session.execute(select(Offer).where(Offer.id == offer_id))).scalar_one()
        po = await po_service.create_po_for_offer(session, tenant, rfq_row, offer_row, created_by=None)
        await session.commit()
        po_id, po_lines = po.id, list(po.lines)

    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        po_row = (await session.execute(
            select(PurchaseOrder).where(PurchaseOrder.id == po_id))).scalar_one()
        received = await receiving_service.create_receipt(
            session, tenant, po_row,
            lines=[{"line_no": index + 1, "received_qty": line["quantity"],
                    "accepted_qty": line["quantity"]} for index, line in enumerate(po_lines)],
            received_by=None,
        )
        await session.commit()
    assert received.get("ok") is True, received

    entries = await _ledger(budget_id)
    consumed = [entry for entry in entries if entry.kind == "consume"]
    assert consumed, [entry.kind for entry in entries]
    assert consumed[0].ref_type == "receipt"
    async with bound_session(slug="nile") as session:
        state = await budget_service.budget_state(session, (await _tenant(session)).id, budget_id)
    assert state["consumed"] > 0
    assert state["committed"] >= 0
    assert state["available"] == state["amount"] - state["committed"] - state["consumed"]


async def test_an_override_lets_one_document_exceed_the_cap_and_records_who_and_why():
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        budget = await _budget(session, tenant, amount="1000")
        await session.commit()
        budget_id = budget.id
        row = (await session.execute(select(Budget).where(Budget.id == budget_id))).scalar_one()

        decision = await budget_service.override_commit(
            session, tenant, row, amount=Decimal("5000"), ref_type="requisition",
            ref_id="pr-override", reason="emergency safety stock for the shutdown", actor_id="user-1",
        )
        await session.commit()

    assert decision["overridden"] is True
    assert decision["reason"].startswith("emergency safety stock")
    entries = await _ledger(budget_id)
    assert entries[0].reason.startswith("OVERRIDE:")
    assert entries[0].actor_id == "user-1"
    async with bound_session(slug="nile") as session:
        state = await budget_service.budget_state(session, (await _tenant(session)).id, budget_id)
    assert state["available"] < 0, "an override may go past the cap, but only on the record"


async def test_an_override_without_a_reason_is_refused():
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        budget = await _budget(session, tenant, amount="1000")
        await session.commit()
        row = (await session.execute(select(Budget).where(Budget.id == budget.id))).scalar_one()
        with pytest.raises(budget_service.BudgetError):
            await budget_service.override_commit(
                session, tenant, row, amount=Decimal("5000"), ref_type="requisition",
                ref_id="pr-no-reason", reason="   ", actor_id="user-1",
            )


async def test_cancelling_the_request_releases_the_reservation(client, requester, buyer, admin, manager):
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        budget = await _budget(session, tenant, amount="10000")
        await session.commit()
        budget_id, category = budget.id, budget.category_code

    pr_id = await _requisition(client, requester, total="2000")
    await _code_to_budget(pr_id, category=category, total="2000")
    assert (await client.post(f"/api/v1/requests/{pr_id}/submit",
                              headers=requester["headers"])).status_code == 200
    async with bound_session(slug="nile") as session:
        state = await budget_service.budget_state(session, (await _tenant(session)).id, budget_id)
    assert state["committed"] > 0

    suppliers = (await client.get("/api/v1/suppliers", headers=manager["headers"],
                                  params={"page_size": 1})).json()["items"]
    rfq = await client.post("/api/v1/rfqs", headers=manager["headers"], json={
        "pr_id": pr_id, "supplier_ids": [suppliers[0]["id"]], "deadline_days": 7,
    })
    rfq_id = rfq.json()["id"]
    closed = await client.post(f"/api/v1/rfqs/{rfq_id}/close", headers=admin["headers"])
    assert closed.status_code == 200, closed.text

    async with bound_session(slug="nile") as session:
        state = await budget_service.budget_state(session, (await _tenant(session)).id, budget_id)
    assert state["committed"] == Decimal("0"), state
    assert state["available"] == Decimal("10000")
    entries = await _ledger(budget_id)
    assert any(entry.kind == "release" for entry in entries)


async def test_a_granted_override_lets_that_document_through_exactly_once(client, requester, monkeypatch):
    """The case the other agent found: a grant must be read before the refusal, and only once."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "budget_enforcement_enabled", True, raising=False)
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        budget = await _budget(session, tenant, amount="1000")
        await session.commit()
        budget_id, category = budget.id, budget.category_code

    pr_id = await _requisition(client, requester, total="5000")
    await _code_to_budget(pr_id, category=category, total="5000")

    refused = await client.post(f"/api/v1/requests/{pr_id}/submit", headers=requester["headers"])
    assert refused.status_code == 409, refused.text
    assert await _ledger(budget_id) == []

    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        row = (await session.execute(select(Budget).where(Budget.id == budget_id))).scalar_one()
        grant = await budget_service.grant_override(
            session, tenant, row, ref_type="requisition", ref_id=pr_id, amount=Decimal("5000"),
            reason="shutdown safety stock", granted_by="manager-1",
        )
        await session.commit()
    assert grant["granted"] is True

    allowed = await client.post(f"/api/v1/requests/{pr_id}/submit", headers=requester["headers"])
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["budget"]["overridden"] is True
    assert allowed.json()["budget"]["override_id"] == grant["override_id"]

    again = await client.post(f"/api/v1/requests/{pr_id}/submit", headers=requester["headers"])
    assert again.status_code == 200, again.text
    entries = await _ledger(budget_id)
    assert len(entries) == 1, [entry.kind for entry in entries]
    assert entries[0].reason.startswith("OVERRIDE: shutdown safety stock")
    assert entries[0].actor_id == "manager-1"

    other = await _requisition(client, requester, total="5000")
    await _code_to_budget(other, category=category, total="5000")
    blocked = await client.post(f"/api/v1/requests/{other}/submit", headers=requester["headers"])
    assert blocked.status_code == 409, blocked.text

    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        await budget_service.revoke_override(session, tenant, grant["override_id"], actor_id="manager-1",
                                            reason="no longer needed")
        await session.commit()
    third = await _requisition(client, requester, total="5000")
    await _code_to_budget(third, category=category, total="5000")
    after_revoke = await client.post(f"/api/v1/requests/{third}/submit", headers=requester["headers"])
    assert after_revoke.status_code == 409, after_revoke.text


async def test_the_grant_is_looked_up_before_the_refusal(monkeypatch):
    """Ordering guard: a live grant wins over a shortfall, and that is not allowed to regress."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "budget_enforcement_enabled", True, raising=False)
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        budget = await _budget(session, tenant, amount="100")
        row = (await session.execute(select(Budget).where(Budget.id == budget.id))).scalar_one()
        await budget_service.grant_override(session, tenant, row, ref_type="requisition",
                                            ref_id="pr-order", amount=Decimal("900"),
                                            reason="approved by the CFO", granted_by="cfo")
        decision = await budget_service.check_and_commit(
            session, tenant, row, amount=Decimal("900"), ref_type="requisition", ref_id="pr-order")
        assert decision["allowed"] is True, "the grant must be read before the availability refusal"
        assert decision["overridden"] is True
        assert decision["granted_by"] == "cfo"

        denied = await budget_service.check_and_commit(
            session, tenant, row, amount=Decimal("900"), ref_type="requisition", ref_id="pr-nogrant")
        assert denied["allowed"] is False
        assert "shortfall" in denied


async def test_the_ledger_drill_down_names_the_document_behind_each_movement():
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        budget = await _budget(session, tenant, amount="10000")
        await budget_service.commit(session, tenant, budget, amount=Decimal("3000"),
                                    ref_type="requisition", ref_id="pr-drill", reason="award")
        await budget_service.consume(session, tenant, budget, amount=Decimal("3000"),
                                     ref_type="receipt", ref_id="gr-drill", reason="delivered")
        await session.commit()
        budget_id = budget.id
    async with bound_session(slug="nile") as session:
        rows = await budget_service.budget_ledger(session, (await _tenant(session)).id, budget_id)
    assert [row["kind"] for row in rows] == ["consume", "commit"], "newest first"
    assert rows[0]["ref_type"] == "receipt" and rows[0]["ref_id"] == "gr-drill"
    assert rows[1]["ref_type"] == "requisition" and rows[1]["ref_id"] == "pr-drill"
    assert all(row["created_at"] for row in rows)


async def test_rejecting_a_delivery_returns_the_consumed_budget(client, requester, buyer, manager):
    """Goods can arrive and then be refused at inspection: the spend must go back, not stay spent."""
    from app.db.models.entities import RFQ, GoodsReceipt, Offer
    from app.services import po as po_service
    from app.services import receiving as receiving_service

    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        budget = await _budget(session, tenant, amount="100000")
        await session.commit()
        budget_id, category = budget.id, budget.category_code

    pr_id = await _requisition(client, requester, total="1000")
    await _code_to_budget(pr_id, category=category, total="1000")
    assert (await client.post(f"/api/v1/requests/{pr_id}/submit",
                              headers=requester["headers"])).status_code == 200
    suppliers = (await client.get("/api/v1/suppliers", headers=manager["headers"],
                                  params={"page_size": 1})).json()["items"]
    rfq_id = (await client.post("/api/v1/rfqs", headers=manager["headers"], json={
        "pr_id": pr_id, "supplier_ids": [suppliers[0]["id"]], "deadline_days": 7,
    })).json()["id"]
    await client.post(f"/api/v1/rfqs/{rfq_id}/dispatch", headers=manager["headers"], json={})
    detail = (await client.get(f"/api/v1/rfqs/{rfq_id}", headers=manager["headers"])).json()
    supplier_id = detail["suppliers"][0]["supplier_id"]
    await client.post(f"/api/v1/rfqs/{rfq_id}/simulate-reply", headers=manager["headers"],
                      json={"supplier_id": supplier_id, "unit_price": "1000", "lead_time_days": 10})
    offer_id = next(o["id"] for o in (await client.get(f"/api/v1/rfqs/{rfq_id}",
                                                       headers=manager["headers"])).json()["offers"]
                    if o["supplier_id"] == supplier_id)

    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        rfq_row = (await session.execute(select(RFQ).where(RFQ.id == rfq_id))).scalar_one()
        offer_row = (await session.execute(select(Offer).where(Offer.id == offer_id))).scalar_one()
        po = await po_service.create_po_for_offer(session, tenant, rfq_row, offer_row, created_by=None)
        await session.commit()
        po_id, po_lines, po_amount = po.id, list(po.lines), po.amount

    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        po_row = (await session.execute(
            select(PurchaseOrder).where(PurchaseOrder.id == po_id))).scalar_one()
        created = await receiving_service.create_receipt(
            session, tenant, po_row, received_by=None,
            lines=[{"line_no": index + 1, "received_qty": line["quantity"],
                    "accepted_qty": line["quantity"]} for index, line in enumerate(po_lines)])
        await session.commit()
    assert created.get("ok") is True, created
    receipt_id = created["receipt_id"]

    async with bound_session(slug="nile") as session:
        state = await budget_service.budget_state(session, (await _tenant(session)).id, budget_id)
    assert state["consumed"] == po_amount, state
    assert state["committed"] == Decimal("0"), state

    # The requester refuses what arrived at inspection.
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        receipt = (await session.execute(
            select(GoodsReceipt).where(GoodsReceipt.id == receipt_id))).scalar_one()
        rejected = await receiving_service.confirm_receipt(
            session, tenant, receipt, confirmed_by=None, decision="reject",
            comment="Wrong grade, supplier is collecting it.", checks={})
        await session.commit()
    assert rejected.get("ok") is True, rejected

    async with bound_session(slug="nile") as session:
        state = await budget_service.budget_state(session, (await _tenant(session)).id, budget_id)
    assert state["consumed"] == Decimal("0"), state
    assert state["committed"] == po_amount, state
    assert state["available"] == state["amount"] - state["committed"] - state["consumed"]

    entries = await _ledger(budget_id)
    reversals = [entry for entry in entries if entry.kind == "reversal"]
    assert reversals, [entry.kind for entry in entries]
    assert reversals[0].ref_type == "receipt" and reversals[0].ref_id == receipt_id

    async with bound_session(slug="nile") as session:
        trail = (await session.execute(
            select(AuditLog).where(AuditLog.entity_id == budget_id))).scalars().all()
    assert any(row.action == "budget.reversed_on_reject" for row in trail), [row.action for row in trail]


async def test_a_receipt_line_with_an_unknown_field_is_refused_loudly(client, requester, buyer, manager):
    """`quantity` instead of `received_qty` must not be silently ignored: the numbers must not lie."""
    from app.db.models.entities import RFQ, Offer
    from app.services import po as po_service
    from app.services import receiving as receiving_service

    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        budget = await _budget(session, tenant, amount="100000")
        await session.commit()
        category = budget.category_code

    pr_id = await _requisition(client, requester, total="1000")
    await _code_to_budget(pr_id, category=category, total="1000")
    assert (await client.post(f"/api/v1/requests/{pr_id}/submit",
                              headers=requester["headers"])).status_code == 200
    suppliers = (await client.get("/api/v1/suppliers", headers=manager["headers"],
                                  params={"page_size": 1})).json()["items"]
    rfq_id = (await client.post("/api/v1/rfqs", headers=manager["headers"], json={
        "pr_id": pr_id, "supplier_ids": [suppliers[0]["id"]], "deadline_days": 7,
    })).json()["id"]
    await client.post(f"/api/v1/rfqs/{rfq_id}/dispatch", headers=manager["headers"], json={})
    detail = (await client.get(f"/api/v1/rfqs/{rfq_id}", headers=manager["headers"])).json()
    supplier_id = detail["suppliers"][0]["supplier_id"]
    await client.post(f"/api/v1/rfqs/{rfq_id}/simulate-reply", headers=manager["headers"],
                      json={"supplier_id": supplier_id, "unit_price": "1000", "lead_time_days": 10})
    offer_id = next(o["id"] for o in (await client.get(f"/api/v1/rfqs/{rfq_id}",
                                                       headers=manager["headers"])).json()["offers"]
                    if o["supplier_id"] == supplier_id)

    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        rfq_row = (await session.execute(select(RFQ).where(RFQ.id == rfq_id))).scalar_one()
        offer_row = (await session.execute(select(Offer).where(Offer.id == offer_id))).scalar_one()
        po = await po_service.create_po_for_offer(session, tenant, rfq_row, offer_row, created_by=None)
        await session.commit()
        po_id = po.id

    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        po_row = (await session.execute(
            select(PurchaseOrder).where(PurchaseOrder.id == po_id))).scalar_one()
        result = await receiving_service.create_receipt(
            session, tenant, po_row, received_by=None,
            lines=[{"line_no": 1, "quantity": "5"}])
    assert result["ok"] is False, result
    codes = [issue["code"] for issue in result["issues"]]
    assert "UNKNOWN_FIELD" in codes, result
    assert "received_qty" in result["error"], result["error"]


async def _chain_fixture(client, requester, buyer, monkeypatch, manager, *, budget_amount: str,
                         requisition: str, unit_price: str, grant: str | None):
    """A requisition coded to a budget, a dispatched RFQ with one offer, ready to award."""
    from app.core.config import settings
    from app.db.models.entities import RFQ, Offer
    from app.services import po as po_service

    monkeypatch.setattr(settings, "budget_enforcement_enabled", True, raising=False)
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        budget = await _budget(session, tenant, amount=budget_amount, cost_center_id="cc-chain")
        await session.commit()
        budget_id, category = budget.id, budget.category_code

    pr_id = await _requisition(client, requester, total=requisition)
    await _code_to_budget(pr_id, cost_center_id="cc-chain", category=category, total=requisition)
    if grant:
        # The grant is what lets the over-cap need through at submit time, so it comes first.
        async with bound_session(slug="nile") as session:
            tenant = await _tenant(session)
            row = (await session.execute(select(Budget).where(Budget.id == budget_id))).scalar_one()
            await budget_service.grant_override(
                session, tenant, row, ref_type="requisition", ref_id=pr_id,
                amount=Decimal(grant), reason="approved for the shutdown", granted_by="checker")
            await session.commit()
    submitted = await client.post(f"/api/v1/requests/{pr_id}/submit", headers=requester["headers"])
    assert submitted.status_code == 200, submitted.text

    suppliers = (await client.get("/api/v1/suppliers", headers=manager["headers"],
                                  params={"page_size": 1})).json()["items"]
    rfq_id = (await client.post("/api/v1/rfqs", headers=manager["headers"], json={
        "pr_id": pr_id, "supplier_ids": [suppliers[0]["id"]], "deadline_days": 7,
    })).json()["id"]
    await client.post(f"/api/v1/rfqs/{rfq_id}/dispatch", headers=manager["headers"], json={})
    detail = (await client.get(f"/api/v1/rfqs/{rfq_id}", headers=manager["headers"])).json()
    supplier_id = detail["suppliers"][0]["supplier_id"]
    await client.post(f"/api/v1/rfqs/{rfq_id}/simulate-reply", headers=manager["headers"],
                      json={"supplier_id": supplier_id, "unit_price": unit_price,
                            "lead_time_days": 10})
    offer_id = next(o["id"] for o in (await client.get(f"/api/v1/rfqs/{rfq_id}",
                                                       headers=manager["headers"])).json()["offers"]
                    if o["supplier_id"] == supplier_id)
    return {"budget_id": budget_id, "pr_id": pr_id, "rfq_id": rfq_id, "offer_id": offer_id,
            "po_service": po_service, "RFQ": RFQ, "Offer": Offer}


async def _award(fixture):
    from app.db.models.entities import RFQ, Offer
    from app.services import po as po_service

    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        rfq_row = (await session.execute(select(RFQ).where(RFQ.id == fixture["rfq_id"]))).scalar_one()
        offer_row = (await session.execute(
            select(Offer).where(Offer.id == fixture["offer_id"]))).scalar_one()
        po = await po_service.create_po_for_offer(session, tenant, rfq_row, offer_row, created_by=None)
        await session.commit()
        return po.id, po.amount


async def test_an_order_inside_the_requisition_grant_is_awarded(client, requester, buyer,
                                                                  monkeypatch, manager):
    """The grant approves a purchase, not a document: an order under its ceiling needs no second grant."""
    fixture = await _chain_fixture(client, requester, buyer, monkeypatch, budget_amount="1000",
                                   requisition="1200", unit_price="800", grant="1200", manager=manager)
    po_id, amount = await _award(fixture)
    async with bound_session(slug="nile") as session:
        state = await budget_service.budget_state(session, (await _tenant(session)).id,
                                                  fixture["budget_id"])
    assert amount == Decimal("800.00"), amount
    assert state["committed"] == amount, state
    entries = await _ledger(fixture["budget_id"])
    po_entries = [entry for entry in entries if entry.ref_type == "purchase_order"]
    assert po_entries and "within the requisition grant" in po_entries[0].reason, po_entries


async def test_an_order_exactly_at_the_grant_ceiling_is_awarded(client, requester, buyer,
                                                                  monkeypatch, manager):
    fixture = await _chain_fixture(client, requester, buyer, monkeypatch, budget_amount="1000",
                                   requisition="1200", unit_price="1200", grant="1200", manager=manager)
    po_id, amount = await _award(fixture)
    assert amount == Decimal("1200.00"), amount
    async with bound_session(slug="nile") as session:
        state = await budget_service.budget_state(session, (await _tenant(session)).id,
                                                  fixture["budget_id"])
    assert state["committed"] == amount, state


async def test_an_order_above_the_grant_ceiling_is_refused_with_the_gap(client, requester,
                                                                      buyer, monkeypatch, manager):
    fixture = await _chain_fixture(client, requester, buyer, monkeypatch, budget_amount="1000",
                                   requisition="1200", unit_price="1500", grant="1200", manager=manager)
    with pytest.raises(budget_service.BudgetRefused) as raised:
        await _award(fixture)
    message = str(raised.value)
    assert raised.value.code == "budget_exceeded", message
    assert "exceeds the grant" in message and "needs its own grant" in message, message
    assert raised.value.detail["grant_ceiling"] == "1200.0000", raised.value.detail
    assert raised.value.detail["shortfall"] == "300.0000", raised.value.detail
    async with bound_session(slug="nile") as session:
        state = await budget_service.budget_state(session, (await _tenant(session)).id,
                                                  fixture["budget_id"])
    assert state["committed"] == Decimal("1200.0000"), state  # only the requisition is held
    entries = await _ledger(fixture["budget_id"])
    assert not [entry for entry in entries if entry.ref_type == "purchase_order"], \
        [entry.kind for entry in entries]


async def test_an_award_with_no_grant_and_no_room_fails_loudly(client, requester, buyer,
                                                            monkeypatch, manager):
    """The silent swallow: the order used to be issued with no commitment at all."""
    fixture = await _chain_fixture(client, requester, buyer, monkeypatch, budget_amount="1000",
                                   requisition="900", unit_price="1000", grant=None, manager=manager)
    with pytest.raises(budget_service.BudgetRefused) as raised:
        await _award(fixture)
    message = str(raised.value)
    assert raised.value.code == "budget_exceeded", message
    assert "short" in message, message
    assert raised.value.detail["remedies"], raised.value.detail
    entries = await _ledger(fixture["budget_id"])
    assert not [entry for entry in entries if entry.ref_type == "purchase_order"], \
        [entry.kind for entry in entries]


async def test_cancelling_the_rfq_after_the_order_holds_the_money_releases_nothing(
        client, requester, buyer, admin, monkeypatch, manager):
    """The order holds the money; cancelling the request must not quietly free it."""
    fixture = await _chain_fixture(client, requester, buyer, monkeypatch, budget_amount="5000",
                                   requisition="1000", unit_price="1000", grant=None, manager=manager)
    po_id, amount = await _award(fixture)
    async with bound_session(slug="nile") as session:
        before = await budget_service.budget_state(session, (await _tenant(session)).id,
                                                   fixture["budget_id"])
    assert before["committed"] == amount, before
    closed = await client.post(f"/api/v1/rfqs/{fixture['rfq_id']}/close", headers=admin["headers"])
    assert closed.status_code == 200, closed.text
    async with bound_session(slug="nile") as session:
        after = await budget_service.budget_state(session, (await _tenant(session)).id,
                                                  fixture["budget_id"])
    assert after["committed"] == amount, after
    assert after["available"] == before["available"], (before, after)


async def _receive(po_id: str, *, fraction: str) -> None:
    """Book and confirm a delivery of `fraction` of every line, at the order's own prices."""
    from app.db.models.entities import GoodsReceipt
    from app.services import receiving as receiving_service

    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        po = (await session.execute(
            select(PurchaseOrder).where(PurchaseOrder.id == po_id))).scalar_one()
        lines = [{"line_no": index + 1,
                  "received_qty": str(Decimal(line["quantity"]) * Decimal(fraction)),
                  "accepted_qty": str(Decimal(line["quantity"]) * Decimal(fraction))}
                 for index, line in enumerate(po.lines)]
        created = await receiving_service.create_receipt(session, tenant, po, lines=lines,
                                                         received_by=None)
        await session.commit()
        receipt = (await session.execute(
            select(GoodsReceipt).where(GoodsReceipt.id == created["receipt_id"]))).scalar_one()
        await receiving_service.confirm_receipt(
            session, tenant, receipt, confirmed_by=None,
            checks={"quantity_ok": True, "quality_ok": True, "spec_ok": True, "documents_ok": True})
        await session.commit()


async def _close(po_id: str, reason: str = "closing") -> dict:
    from app.services import receiving as receiving_service

    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        po = (await session.execute(
            select(PurchaseOrder).where(PurchaseOrder.id == po_id))).scalar_one()
        result = await receiving_service.close_po(session, tenant, po, actor_id=None, reason=reason)
        await session.commit()
        return result


async def _close_trail(po_id: str) -> list:
    async with bound_session(slug="nile") as session:
        return list((await session.execute(
            select(AuditLog).where(AuditLog.entity_id == po_id))).scalars().all())


async def test_closing_after_a_full_receipt_releases_nothing_and_records_no_shortfall(
        client, requester, buyer, monkeypatch, manager):
    fixture = await _chain_fixture(client, requester, buyer, monkeypatch, budget_amount="5000",
                                   requisition="1000", unit_price="900", grant=None, manager=manager)
    po_id, amount = await _award(fixture)
    await _receive(po_id, fraction="1")
    closed = await _close(po_id)
    assert closed["ok"] is True, closed
    assert Decimal(str(closed["shortfall"])) == Decimal("0"), closed
    async with bound_session(slug="nile") as session:
        state = await budget_service.budget_state(session, (await _tenant(session)).id,
                                                  fixture["budget_id"])
    assert state["consumed"] == amount, state
    assert state["committed"] == Decimal("0"), state
    actions = [row.action for row in await _close_trail(po_id)]
    assert "po.closed_with_shortfall" not in actions, actions


async def test_closing_after_a_short_delivery_releases_the_remainder_and_records_the_shortfall(
        client, requester, buyer, monkeypatch, manager):
    fixture = await _chain_fixture(client, requester, buyer, monkeypatch, budget_amount="5000",
                                   requisition="1000", unit_price="900", grant=None, manager=manager)
    po_id, amount = await _award(fixture)
    await _receive(po_id, fraction="0.5")
    closed = await _close(po_id, reason="supplier delivered short")
    assert closed["ok"] is True, closed
    assert Decimal(str(closed["ordered_value"])) == amount, closed
    assert Decimal(str(closed["received_value"])) == amount / 2, closed
    assert Decimal(str(closed["shortfall"])) == amount / 2, closed
    async with bound_session(slug="nile") as session:
        state = await budget_service.budget_state(session, (await _tenant(session)).id,
                                                  fixture["budget_id"])
    assert state["committed"] == Decimal("0"), state
    assert state["consumed"] == amount / 2, state
    assert state["available"] == state["amount"] - state["consumed"], state
    rows = await _close_trail(po_id)
    shortfall_rows = [row for row in rows if row.action == "po.closed_with_shortfall"]
    assert shortfall_rows, [row.action for row in rows]
    after = shortfall_rows[0].after or {}
    assert Decimal(str(after["shortfall"])) == amount / 2, after


async def test_closing_with_nothing_received_releases_the_whole_commitment(
        client, requester, buyer, monkeypatch, manager):
    fixture = await _chain_fixture(client, requester, buyer, monkeypatch, budget_amount="5000",
                                   requisition="1000", unit_price="900", grant=None, manager=manager)
    po_id, amount = await _award(fixture)
    closed = await _close(po_id, reason="supplier never delivered")
    assert closed["ok"] is True, closed
    assert Decimal(str(closed["shortfall"])) == amount, closed
    async with bound_session(slug="nile") as session:
        state = await budget_service.budget_state(session, (await _tenant(session)).id,
                                                  fixture["budget_id"])
    assert state["committed"] == Decimal("0"), state
    assert state["consumed"] == Decimal("0"), state
    assert state["available"] == state["amount"], state


async def test_closing_twice_releases_once(client, requester, buyer, monkeypatch, manager):
    fixture = await _chain_fixture(client, requester, buyer, monkeypatch, budget_amount="5000",
                                   requisition="1000", unit_price="900", grant=None, manager=manager)
    po_id, amount = await _award(fixture)
    first = await _close(po_id)
    second = await _close(po_id)
    assert first["ok"] is True and second["ok"] is False, (first, second)
    async with bound_session(slug="nile") as session:
        state = await budget_service.budget_state(session, (await _tenant(session)).id,
                                                  fixture["budget_id"])
    assert state["committed"] == Decimal("0"), state
    releases = [entry for entry in await _ledger(fixture["budget_id"])
                if entry.kind == "release" and entry.ref_type == "purchase_order"]
    assert len(releases) == 1, [entry.kind for entry in releases]


async def test_an_invoice_line_with_an_unknown_field_is_refused_loudly(client, requester, buyer,
                                                                      monkeypatch, manager):
    """`unitprice` next to `unit_price` used to be silently ignored: the invoice would read wrong."""
    from app.services import invoicing as invoicing_service

    fixture = await _chain_fixture(client, requester, buyer, monkeypatch, budget_amount="5000",
                                   requisition="1000", unit_price="900", grant=None, manager=manager)
    po_id, amount = await _award(fixture)
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        po = (await session.execute(
            select(PurchaseOrder).where(PurchaseOrder.id == po_id))).scalar_one()
        result = await invoicing_service.create_invoice(
            session, tenant, po, number=f"INV-BAD-{uuid.uuid4().hex[:6]}",
            lines=[{"quantity": "1", "unit_price": "900", "unitprice": "1"}], received_by=None,
            currency="EGP")
    assert result["ok"] is False, result
    assert any(issue["code"] == "UNKNOWN_FIELD" for issue in result["issues"]), result
    assert "unit_price" in result["error"], result["error"]
