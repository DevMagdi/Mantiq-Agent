"""A budget cannot be switched off while it still holds money.

Deactivating an envelope makes `resolve_for` stop finding it, so every later document on that scope
stops being checked against anything, while the commitments already made stay on a budget nobody
looks at. That is the same class as the other leaks: money that is held with nothing watching it.
"""
from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy import select
from tenant_db import bound_session

from app.db.models.entities import AuditLog, Budget, Tenant
from app.services import budget as budget_service


async def _tenant(session) -> Tenant:
    return (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()


async def _budget(session, tenant) -> Budget:
    category = f"LIFE-{uuid.uuid4().hex[:8]}"
    return await budget_service.create_budget(
        session, tenant, code=f"B-{category}", name="Lifecycle", name_ar="دورة",
        period_start=datetime(2026, 1, 1, tzinfo=UTC), period_end=datetime(2026, 12, 31, tzinfo=UTC),
        cost_center_id=None, category_code=category, amount=Decimal("1000"), currency="EGP",
        actor_id=None)


async def test_deactivating_a_budget_that_still_holds_money_is_refused():
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        budget = await _budget(session, tenant)
        await session.commit()
        row = (await session.execute(select(Budget).where(Budget.id == budget.id))).scalar_one()
        await budget_service.commit(session, tenant, row, amount=Decimal("600"),
                                    ref_type="requisition", ref_id="pr-life")
        await session.commit()
        with pytest.raises(budget_service.BudgetError) as raised:
            await budget_service.set_budget_status(session, tenant, row, status="inactive",
                                                   actor_id=None, reason="end of campaign")
        assert "still holds" in str(raised.value), str(raised.value)
        await session.rollback()


async def test_deactivating_after_the_money_comes_back_is_allowed_and_audited():
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        budget = await _budget(session, tenant)
        await session.commit()
        row = (await session.execute(select(Budget).where(Budget.id == budget.id))).scalar_one()
        await budget_service.commit(session, tenant, row, amount=Decimal("600"),
                                    ref_type="requisition", ref_id="pr-life")
        await budget_service.release_document(session, tenant, cost_center_id=None,
                                              category_code=row.category_code,
                                              ref_type="requisition", ref_id="pr-life")
        await session.commit()
        changed = await budget_service.set_budget_status(session, tenant, row, status="inactive",
                                                         actor_id=None, reason="end of campaign")
        await session.commit()
        assert changed["status"] == "inactive"
        trail = list((await session.execute(
            select(AuditLog).where(AuditLog.entity_id == budget.id))).scalars().all())
        assert any(row.action == "budget.status_changed" for row in trail), [r.action for r in trail]


async def test_voiding_an_invoice_returns_what_it_consumed():
    """A wrong invoice can be recorded today and never reversed: money moved with no way back."""
    import uuid

    from sqlalchemy import select

    from app.db.models.entities import AuditLog, Budget, SupplierInvoice
    from app.services import invoicing

    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        budget = await _budget(session, tenant)
        await session.commit()
        row = (await session.execute(select(Budget).where(Budget.id == budget.id))).scalar_one()
        await budget_service.commit(session, tenant, row, amount=Decimal("1000"),
                                    ref_type="purchase_order", ref_id="po-void")
        invoice = SupplierInvoice(tenant_id=tenant.id, po_id="po-void", supplier_id="s-1",
                                  number=f"INV-{uuid.uuid4().hex[:8]}", currency="EGP",
                                  total=Decimal("1000"), status="matched",
                                  lines=[{"description": "x", "quantity": "1", "unit_price": "1000",
                                          "line_total": "1000"}])
        session.add(invoice)
        await session.flush()
        await budget_service.consume(session, tenant, row, amount=Decimal("1000"),
                                     ref_type="invoice", ref_id=invoice.id)
        await session.commit()
        before = await budget_service.budget_state(session, tenant.id, budget.id)
        assert before["consumed"] == Decimal("1000.0000"), before

        result = await invoicing.void_invoice(session, tenant, invoice, actor_id=None,
                                              reason="supplier issued the wrong invoice")
        await session.commit()
        assert result["ok"] is True, result
        after = await budget_service.budget_state(session, tenant.id, budget.id)
        assert after["consumed"] == Decimal("0.0000"), after
        assert after["committed"] == Decimal("1000.0000"), after
        trail = list((await session.execute(
            select(AuditLog).where(AuditLog.entity_id == invoice.id))).scalars().all())
        assert any(row.action == "invoice.voided" for row in trail), [r.action for r in trail]
        assert invoice.status == "void"


async def test_a_credit_note_reduces_the_spend_without_reversing_the_invoice():
    """A credit is a distinct movement with its own document, not a negative invoice."""
    import uuid

    from sqlalchemy import select

    from app.db.models.entities import Budget, BudgetLedgerEntry, SupplierCreditNote, SupplierInvoice
    from app.services import invoicing

    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        budget = await _budget(session, tenant)
        await session.commit()
        row = (await session.execute(select(Budget).where(Budget.id == budget.id))).scalar_one()
        await budget_service.commit(session, tenant, row, amount=Decimal("1000"),
                                    ref_type="purchase_order", ref_id="po-credit")
        invoice = SupplierInvoice(tenant_id=tenant.id, po_id="po-credit", supplier_id="s-1",
                                  number=f"INV-{uuid.uuid4().hex[:8]}", currency="EGP",
                                  total=Decimal("1000"), status="matched",
                                  lines=[{"description": "x", "quantity": "1", "unit_price": "1000",
                                          "line_total": "1000"}])
        session.add(invoice)
        await session.flush()
        await budget_service.consume(session, tenant, row, amount=Decimal("1000"),
                                     ref_type="invoice", ref_id=invoice.id)
        await session.commit()

        note = await invoicing.issue_credit_note(
            session, tenant, invoice, number=f"CN-{uuid.uuid4().hex[:6]}", amount="250",
            reason="short delivery on the last load", actor_id=None)
        await session.commit()
        assert note["ok"] is True, note

        state = await budget_service.budget_state(session, tenant.id, budget.id)
        assert state["consumed"] == Decimal("750.0000"), state
        assert state["available"] == state["amount"] - state["committed"] - state["consumed"], state
        assert invoice.status == "matched", "a credit does not void the invoice"

        entries = list((await session.execute(
            select(BudgetLedgerEntry).where(BudgetLedgerEntry.budget_id == budget.id))).scalars().all())
        credits = [entry for entry in entries if entry.kind == "credit"]
        assert credits and credits[0].ref_type == "credit_note", [e.kind for e in entries]
        stored = (await session.execute(
            select(SupplierCreditNote).where(SupplierCreditNote.id == credits[0].ref_id))).scalar_one()
        assert stored.invoice_id == invoice.id

        too_much = await invoicing.issue_credit_note(
            session, tenant, invoice, number=f"CN-{uuid.uuid4().hex[:6]}", amount="900",
            reason="too much", actor_id=None)
        assert too_much["ok"] is False and "exceeds" in too_much["error"], too_much


async def test_releasing_a_cancelled_document_reads_the_ledger_not_the_requisition():
    """A cancellation has to work when the requisition behind the order is gone.

    `release_document` finds the budget through the requisition; if that row has been removed or
    recoded there is nothing to find and the order would keep holding its money for ever. The ledger
    the order itself wrote is the durable record, so `release_reference` reads that instead — and it
    gives back only what is still open once the receipts have consumed their share.
    """
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        budget = await _budget(session, tenant)
        await session.commit()
        # Reference ids of this run's own: the ledger rows are committed, so a fixed id would let the
        # previous run's consumption count towards this one's "kept" total.
        po_ref = f"po-cancel-{uuid.uuid4().hex[:8]}"
        receipt_ref = f"gr-cancel-{uuid.uuid4().hex[:8]}"
        row = (await session.execute(select(Budget).where(Budget.id == budget.id))).scalar_one()
        await budget_service.commit(session, tenant, row, amount=Decimal("1000"),
                                    ref_type="purchase_order", ref_id=po_ref)
        await budget_service.consume(session, tenant, row, amount=Decimal("400"),
                                     ref_type="receipt", ref_id=receipt_ref)
        await session.commit()

        released = await budget_service.release_reference(
            session, tenant, ref_type="purchase_order", ref_id=po_ref,
            consumed_refs=[("receipt", receipt_ref)], reason="order cancelled")
        await session.commit()

        assert released["released"] is True, released
        assert Decimal(released["amount"]) == Decimal("600"), released
        assert Decimal(released["consumed_kept"]) == Decimal("400"), released
        state = await budget_service.budget_state(session, tenant.id, budget.id)
        assert state["committed"] == Decimal("0"), state
        assert state["consumed"] == Decimal("400"), state
        assert state["available"] == state["amount"] - Decimal("400"), state

        # Twice is once: the second call finds nothing open and writes no second release.
        again = await budget_service.release_reference(
            session, tenant, ref_type="purchase_order", ref_id=po_ref,
            consumed_refs=[("receipt", receipt_ref)], reason="order cancelled")
        await session.commit()
        assert again["released"] is False, again
        state = await budget_service.budget_state(session, tenant.id, budget.id)
        assert state["committed"] == Decimal("0"), state
