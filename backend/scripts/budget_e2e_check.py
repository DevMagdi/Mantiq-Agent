"""Prove the budget ledger reconciles across the whole procurement chain, on PostgreSQL.

requisition -> submit -> RFQ -> award -> PO -> partial receipt -> invoice -> cancel, plus the two
cases that are expensive to get wrong: a cancellation after partial consumption must return only
the remainder, and a second submission of the same document must not double-commit.

Every step asserts the same invariant before moving on:
    available == amount - committed - consumed
    sum(ledger) == committed + consumed
A step that leaves the numbers inconsistent fails here and names itself.

    DATABASE_URL='postgresql+asyncpg://postgres@/e2e?host=/tmp/pgdata' python scripts/budget_e2e_check.py
"""
from __future__ import annotations

import asyncio
import os
import sys
import types
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select

from app.db.models.entities import (Offer, OfferLine, PRLine, PurchaseOrder, PurchaseRequisition,
                                    Supplier, Tenant)
from app.db.session import SessionLocal
from app.services import budget as budget_service
from app.services import invoicing, po as po_service, receiving, rfq as rfq_service

FAILURES: list[str] = []
STEP = ["start"]


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"  {'ok  ' if ok else 'FAIL'} {label}{(' — ' + detail) if detail and not ok else ''}")
    if not ok:
        FAILURES.append(f"{STEP[0]}: {label} {detail}")


async def invariant(session, tenant, budget_id: str, label: str, *, amount: Decimal) -> dict:
    state = await budget_service.budget_state(session, tenant.id, budget_id)
    entries = await budget_service.budget_ledger(session, tenant.id, budget_id, limit=1000)
    committed, consumed = state["committed"], state["consumed"]
    # A commitment is held money; a consumption moves it to spent; a release gives it back.
    # So: commits minus releases == committed + consumed, and consumptions == consumed.
    held = sum((Decimal(str(entry["amount"])) * (1 if entry["kind"] == "commit" else
                 -1 if entry["kind"] == "release" else 0) for entry in entries), Decimal("0"))
    spent = sum((Decimal(str(entry["amount"])) for entry in entries if entry["kind"] == "consume"),
                Decimal("0"))
    total = held if held == spent else None
    check(f"{label}: available == amount - committed - consumed",
          state["available"] == state["amount"] - committed - consumed,
          f"{state['available']} vs {state['amount'] - committed - consumed}")
    check(f"{label}: commits - releases == committed + consumed",
          held == committed + consumed, f"ledger {held} vs {committed + consumed}")
    check(f"{label}: consumptions == consumed", spent == consumed, f"ledger {spent} vs {consumed}")
    return state


async def main() -> int:
    url = os.environ.get("DATABASE_URL", "")
    if not url.startswith("postgresql"):
        print(f"REFUSING: this check needs PostgreSQL, got {url.split(':')[0] or 'nothing'}")
        return 2

    category = f"E2E-{datetime.now(UTC).strftime('%H%M%S')}"
    async with SessionLocal() as session:
        tenant = (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()
        budget = await budget_service.create_budget(
            session, tenant, code=f"B-{category}", name="E2E chain", name_ar="سلسلة",
            period_start=datetime(2026, 1, 1, tzinfo=UTC), period_end=datetime(2026, 12, 31, tzinfo=UTC),
            cost_center_id=None, category_code=category, amount=Decimal("1000"),
            currency="EGP", actor_id=None,
        )
        supplier = Supplier(tenant_id=tenant.id, name=f"E2E Supplier {category}", status="active",
                            country="EG", city="Cairo", preferred_language="en")
        session.add(supplier)
        await session.flush()
        supplier_id = supplier.id
        await session.commit()
        budget_id, tenant_id = budget.id, tenant.id

    ctx = types.SimpleNamespace(session=None, tenant=None, tenant_id=tenant_id, user_id=None,
                                user=types.SimpleNamespace(email="e2e@example.com"))

    async def submit(pr_id: str):
        from app.api.v1.intake import submit_pr
        ctx.session, ctx.tenant = session, tenant
        return await submit_pr(pr_id, ctx)

    async def cancel(rfq_id: str):
        from app.api.v1.rfq import close as close_route
        ctx.session, ctx.tenant = session, tenant
        return await close_route(rfq_id, ctx)

    async with SessionLocal() as session:
        tenant = (await session.execute(select(Tenant).where(Tenant.id == tenant_id))).scalar_one()
        ctx.session, ctx.tenant = session, tenant

        # 1. Requisition coded to the budget.
        STEP[0] = "requisition"
        pr = PurchaseRequisition(tenant_id=tenant.id, code=f"PR-{category}", title="E2E cement",
                                 source="manual", status="draft", currency="EGP",
                                 total_estimate=Decimal("600"), cost_center_id=None,
                                 category_code=category, confidence=1.0)
        session.add(pr)
        await session.flush()
        session.add(PRLine(tenant_id=tenant.id, pr_id=pr.id, line_no=1, description="Cement 50kg",
                           quantity=Decimal("100"), uom="bag", target_price=Decimal("6"),
                           currency="EGP"))
        await session.commit()
        pr_id = pr.id

        # 2. Submit: the reservation is committed.
        STEP[0] = "submit"
        result = await submit(pr_id)
        await session.commit()
        check("submit allowed", bool(result.get("ok")), str(result))
        state = await invariant(session, tenant, budget_id, "after submit", amount=Decimal("1000"))
        check("committed == requisition estimate", state["committed"] == Decimal("600.0000"),
              str(state["committed"]))

        # 2b. The same document submitted again must not double-commit.
        STEP[0] = "resubmit"
        await submit(pr_id)
        await session.commit()
        again = await invariant(session, tenant, budget_id, "after resubmit", amount=Decimal("1000"))
        check("resubmit did not double-commit", again["committed"] == state["committed"],
              f"{again['committed']} vs {state['committed']}")

        # 3. RFQ + supplier offer, then award (PO hardens the commitment).
        STEP[0] = "rfq"
        rfq = await rfq_service.create_rfq_from_pr(session, tenant, pr, supplier_ids=[supplier_id],
                                                  mode="draft_only", channel="email")
        await session.flush()
        rfq_line = (await session.execute(
            select(__import__("app.db.models.entities", fromlist=["RFQLine"]).RFQLine)
            .where(__import__("app.db.models.entities", fromlist=["RFQLine"]).RFQLine.rfq_id == rfq.id)
        )).scalars().first()
        offer = Offer(tenant_id=tenant.id, rfq_id=rfq.id, supplier_id=supplier_id, currency="EGP",
                      status="received", round_no=1)
        session.add(offer)
        await session.flush()
        session.add(OfferLine(tenant_id=tenant.id, offer_id=offer.id,
                              rfq_line_id=rfq_line.id if rfq_line else None,
                              description="Cement 50kg", quantity=Decimal("100"), uom="bag",
                              unit_price=Decimal("5.50"), currency="EGP", line_total=Decimal("550.00")))
        await session.commit()

        STEP[0] = "award"
        purchase_order = await po_service.create_po_for_offer(session, tenant, rfq, offer,
                                                              created_by=None)
        await session.commit()
        state = await invariant(session, tenant, budget_id, "after PO", amount=Decimal("1000"))
        check("PO amount is the commitment", state["committed"] == Decimal("550.0000"),
              str(state["committed"]))
        check("requisition reservation released, not doubled",
              state["committed"] == purchase_order.amount, f"{state['committed']} vs {purchase_order.amount}")

        # 4. Partial receipt: half the order is accepted and consumed.
        STEP[0] = "receipt"
        created = await receiving.create_receipt(
            session, tenant, purchase_order,
            lines=[{"line_no": 1, "received_qty": "50", "rejected_qty": "0"}], received_by=None,
            delivery_note_ref="DN-1")
        await session.flush()
        receipt_id = (created.get("receipt") or {}).get("id") if isinstance(created, dict) else None
        if not receipt_id:
            receipt_id = created.get("receipt_id")
        check("receipt created", bool(receipt_id), str(created))
        from app.db.models.entities import GoodsReceipt
        receipt = (await session.execute(
            select(GoodsReceipt).where(GoodsReceipt.id == receipt_id))).scalar_one()
        state = await invariant(session, tenant, budget_id, "after receipt", amount=Decimal("1000"))
        check("half the order consumed when it arrived", state["consumed"] == Decimal("275.0000"),
              str(state["consumed"]))
        check("commitment dropped by what was consumed",
              state["committed"] == Decimal("275.0000"), str(state["committed"]))
        confirmed = await receiving.confirm_receipt(
            session, tenant, receipt, confirmed_by=None,
            checks={"quantity_ok": True, "quality_ok": True, "spec_ok": True, "documents_ok": True})
        await session.commit()
        check("receipt confirmed", bool(confirmed.get("ok")), str(confirmed))
        state = await invariant(session, tenant, budget_id, "after confirmation", amount=Decimal("1000"))
        check("confirmation did not consume a second time", state["consumed"] == Decimal("275.0000"),
              str(state["consumed"]))

        # 5. Invoice for what was received: no variance, no extra commitment.
        STEP[0] = "invoice"
        invoiced = await invoicing.create_invoice(
            session, tenant, purchase_order, number=f"INV-{category}",
            lines=[{"quantity": "50", "unit_price": "5.50", "description": "Cement 50kg"}],
            received_by=None, currency="EGP")
        await session.commit()
        check("invoice recorded", bool(invoiced.get("ok")), str(invoiced))
        state = await invariant(session, tenant, budget_id, "after invoice", amount=Decimal("1000"))
        check("invoice matched the receipt, no extra consumed",
              state["consumed"] == Decimal("275.0000"), str(state["consumed"]))

        # 6. Cancel the request: only the remainder comes back.
        STEP[0] = "cancel"
        await cancel(rfq.id)
        await session.commit()
        state = await invariant(session, tenant, budget_id, "after cancel", amount=Decimal("1000"))
        check("cancel did not refund consumed spend", state["consumed"] == Decimal("275.0000"),
              str(state["consumed"]))

        # 7. The remainder clamp, stated directly: releasing more than is still held returns only
        #    what is held, never a negative commitment.
        STEP[0] = "remainder-clamp"
        clamp_budget = await budget_service.create_budget(
            session, tenant, code=f"B-{category}-CLAMP", name="Clamp", name_ar="سقف",
            period_start=datetime(2026, 1, 1, tzinfo=UTC), period_end=datetime(2026, 12, 31, tzinfo=UTC),
            cost_center_id=None, category_code=f"{category}-CLAMP", amount=Decimal("1000"),
            currency="EGP", actor_id=None,
        )
        await session.flush()
        budget_row = clamp_budget
        clamp_id = clamp_budget.id
        await budget_service.commit(session, tenant, budget_row, amount=Decimal("300"),
                                    ref_type="requisition", ref_id="pr-clamp")
        await budget_service.consume(session, tenant, budget_row, amount=Decimal("100"),
                                     ref_type="receipt", ref_id="rc-clamp")
        await session.commit()
        before = await invariant(session, tenant, clamp_id, "before clamp", amount=Decimal("1000"))
        check("held before clamp", before["committed"] == Decimal("200.0000"), str(before["committed"]))
        # A raw release larger than what is held is refused, never clamped into a negative balance.
        try:
            await budget_service.release(session, tenant, budget_row, amount=Decimal("300"),
                                         ref_type="requisition", ref_id="pr-clamp")
            check("over-release refused", False, "no error raised")
        except budget_service.BudgetError:
            check("over-release refused", True)
        await session.rollback()
        # A rollback expires the objects this session loaded; reload before touching them again.
        tenant = (await session.execute(select(Tenant).where(Tenant.id == tenant_id))).scalar_one()
        budget_row = (await session.execute(select(__import__("app.db.models.entities",
                    fromlist=["Budget"]).Budget).where(
                    __import__("app.db.models.entities", fromlist=["Budget"]).Budget.id == clamp_id)
                    )).scalar_one()
        # The document-level release is what a cancellation calls: it gives back the remainder only.
        released = await budget_service.release_document(
            session, tenant, cost_center_id=None, category_code=f"{category}-CLAMP",
            ref_type="requisition", ref_id="pr-clamp", reason="cancel")
        await session.commit()
        after = await invariant(session, tenant, clamp_id, "after clamp", amount=Decimal("1000"))
        check("release returned only the remainder", after["committed"] == Decimal("0.0000"),
              str(after["committed"]))
        check("release never goes negative", after["committed"] >= Decimal("0"), str(after["committed"]))
        check("consumed spend survives the clamp", after["consumed"] == Decimal("100.0000"),
              str(after["consumed"]))
        check("available reflects the clamped release", after["available"] == Decimal("900.0000"),
              str(after["available"]))
        print(f"  (document release returned {released.get('amount') if isinstance(released, dict) else released} of 300 held)")

    print()
    if FAILURES:
        print(f"FAIL ({len(FAILURES)})")
        for failure in FAILURES:
            print("  -", failure)
        return 1
    print("PASS — ledger reconciled at every step")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
