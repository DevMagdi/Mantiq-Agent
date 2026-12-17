#!/usr/bin/env python
"""Race-condition proof: fire the same dangerous request many times at once, then check the books.

The load test proves the platform stays *fast* under 50 users. This script proves it stays *correct*
when several people press the button that must only work once:

    A. goods receipt      — eight warehouses each receive half the order: at most two may succeed
                            (100 ordered, 50 each), and the total received may never exceed 100;
    B. journal posting    — six identical "post" calls on one draft: exactly one may win, and the
                            entry must have exactly one set of journal lines;
    C. supplier payment   — five identical "record payment" calls for the outstanding amount: exactly
                            one may win, and `paid_amount` may never exceed the invoice total;
    D. approval decision  — five identical approvals of one step: exactly one may win;
    E. order cancellation — five identical cancellations of one order: exactly one may win, and the
                            commitment it held may come back exactly once.

Every scenario seeds its own rows, fires the burst through the real HTTP API (so the real service,
session and transaction boundaries are exercised) and then reads the database to check the
invariant. Run it against PostgreSQL — SQLite has no row locks, so the locks themselves are a no-op
there:

    DATABASE_URL=postgresql+asyncpg://... SECRET_KEY=... \
        python scripts/concurrency_check.py --base-url http://localhost:8000

Scenario B posts a journal entry, so the server under test must run with ``ACCOUNTING_ENABLED=true``;
a pilot build hides the accounting module and the endpoint would answer 404 (CI sets the switch for
this step explicitly, it does not skip the check).

Exit code 0 means every invariant held.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
from sqlalchemy import func, select

from app.db.models.entities import (
    RFQ,
    Approval,
    ApprovalChain,
    BudgetLedgerEntry,
    GLAccount,
    JournalEntry,
    JournalLine,
    Offer,
    PurchaseOrder,
    Supplier,
    SupplierInvoice,
    SupplierLedgerEntry,
    Tenant,
)
from app.db.session import SessionLocal

DEMO_PASSWORD = "Demo!Pilot2026"
PERSONAS = {
    "admin": "admin@pilot.procureai",
    "manager": "manager@nile.example.com",
    "warehouse": "storekeeper@nile.example.com",
    "finance": "finance@nile.example.com",
    "controller": "controller@nile.example.com",
    "buyer": "buyer@nile.example.com",
}

results: list[tuple[str, bool, str]] = []


def record(name: str, ok: bool, detail: str) -> None:
    results.append((name, ok, detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name} — {detail}")


async def login(client: httpx.AsyncClient) -> dict[str, dict[str, str]]:
    headers: dict[str, dict[str, str]] = {}
    for role, email in PERSONAS.items():
        response = await client.post("/api/v1/auth/login",
                                     json={"email": email, "password": DEMO_PASSWORD})
        if response.status_code != 200:
            raise SystemExit(f"login failed for {email}: HTTP {response.status_code}")
        headers[role] = {"authorization": f"Bearer {response.json()['access_token']}"}
    return headers


async def _tenant_context():
    async with SessionLocal() as session:
        tenant = (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()
        rfq = (await session.execute(
            select(RFQ).where(RFQ.tenant_id == tenant.id).order_by(RFQ.created_at)
        )).scalars().first()
        supplier = (await session.execute(
            select(Supplier).where(Supplier.tenant_id == tenant.id).order_by(Supplier.created_at)
        )).scalars().first()
        return tenant, rfq, supplier


async def _seed_po(quantity: str = "100", unit_price: str = "1000",
                   award_role: str | None = None) -> PurchaseOrder:
    """A purchase order on its own RFQ, so no two scenarios share an approval chain.

    The scenarios used to attach to the demo RFQ, and two of them seeded approved steps on it: a
    later scenario then inherited an earlier one's chain and failed for a reason that had nothing to
    do with what it was proving. One RFQ per order keeps the proofs independent.

    With `award_role` the order also carries the approval that authorised it - the committing step of
    its own single-step chain - recorded the way the award path records it.
    """
    tenant, _, supplier = await _tenant_context()
    async with SessionLocal() as session:
        rfq = RFQ(tenant_id=tenant.id, code=f"RFQ-RACE-{uuid.uuid4().hex[:6]}",
                  title="Race-condition fixture", status="closed", currency="EGP")
        session.add(rfq)
        await session.flush()
        po = PurchaseOrder(
            tenant_id=tenant.id, code=f"PO-RACE-{uuid.uuid4().hex[:6]}", rfq_id=rfq.id,
            supplier_id=supplier.id, amount=Decimal(quantity) * Decimal(unit_price),
            currency="EGP", status="issued", issued_at=datetime.now(UTC),
            lines=[{"description": "Race-condition test item", "quantity": quantity, "uom": "t",
                    "unit_price": unit_price,
                    "line_total": str(Decimal(quantity) * Decimal(unit_price))}],
        )
        session.add(po)
        await session.flush()
        if award_role:
            chain = ApprovalChain(tenant_id=tenant.id, name="Race award", min_amount=Decimal("0"),
                                  currency="EGP", is_active=True)
            session.add(chain)
            await session.flush()
            step = Approval(tenant_id=tenant.id, rfq_id=rfq.id, chain_id=chain.id, step_no=1,
                            approver_role=award_role, status="approved",
                            amount=Decimal(str(po.amount)), currency="EGP", decision="approve",
                            decided_at=datetime.now(UTC))
            session.add(step)
            await session.flush()
            po.award_approval_id = step.id
        await session.commit()
        return po


async def scenario_receipt(client, headers) -> None:
    """A: two half-deliveries fit, eight simultaneous ones may not."""
    po = await _seed_po("100")
    half = "50"
    body = {"lines": [{"line_no": 1, "received_qty": half, "accepted_qty": half}],
            "warehouse": "Race stores"}

    async def post(index: int) -> int:
        response = await client.post(f"/api/v1/purchase-orders/{po.id}/receipts",
                                     headers=headers["warehouse"], json=body)
        return response.status_code

    statuses = await asyncio.gather(*(post(index) for index in range(8)))
    accepted = sum(1 for code in statuses if code == 201)
    async with SessionLocal() as session:
        rows = (await session.execute(
            select(func.count()).select_from(PurchaseOrder).where(PurchaseOrder.id == po.id)
        )).scalar_one()
        assert rows == 1
        from app.services import receiving

        receipts = await receiving.list_receipts(session, po.tenant_id, po.id)
        received = sum(
            (Decimal(str(line.get("accepted_qty") or "0"))
             for receipt in receipts for line in (receipt.lines or [])), Decimal("0"))
    record("goods receipt: no cumulative over-delivery",
           accepted == 2 and received <= Decimal("100"),
           f"{accepted}/8 receipts accepted, {received} of 100 received "
           f"(statuses {sorted(set(statuses))})")


async def scenario_journal_posting(client, headers) -> None:
    """B: one draft, six posters — exactly one posting, one set of lines."""
    tenant, rfq, supplier = await _tenant_context()
    async with SessionLocal() as session:
        accounts = {row.code: row for row in (await session.execute(
            select(GLAccount).where(GLAccount.tenant_id == tenant.id))).scalars().all()}
        assert {"510100", "210100"} <= set(accounts), sorted(accounts)[:6]
        entry = JournalEntry(
            tenant_id=tenant.id, number=f"JE-RACE-{uuid.uuid4().hex[:6]}",
            entry_date=datetime.now(UTC), memo="Concurrency probe", status="draft",
            source_type="manual", currency="EGP", total_debit=Decimal("100"),
            total_credit=Decimal("100"),
            lines=[{"line_no": 1, "account_code": "510100", "description": "probe",
                    "debit": "100", "credit": "0"},
                   {"line_no": 2, "account_code": "210100", "description": "probe",
                    "debit": "0", "credit": "100"}],
        )
        session.add(entry)
        await session.commit()
        entry_id = entry.id

    async def post(_index: int) -> int:
        response = await client.post(f"/api/v1/accounting/journal-entries/{entry_id}/post",
                                     headers=headers["admin"])
        return response.status_code

    statuses = await asyncio.gather(*(post(index) for index in range(6)))
    successes = sum(1 for code in statuses if code == 200)
    async with SessionLocal() as session:
        line_count = (await session.execute(
            select(func.count()).select_from(JournalLine).where(JournalLine.entry_id == entry_id)
        )).scalar_one()
        stored = (await session.execute(
            select(JournalEntry).where(JournalEntry.id == entry_id))).scalar_one()
    record("journal posting: exactly one post, no duplicated lines",
           successes == 1 and line_count == 2 and stored.status == "posted",
           f"{successes}/6 posts accepted, {line_count} journal lines, status {stored.status}")


async def _seed_invoice(total: str = "10000") -> tuple[str, str]:
    """A PO and an approved invoice for it, both in the demo tenant."""
    po = await _seed_po("10", "1000")
    tenant, _rfq, _supplier = await _tenant_context()
    async with SessionLocal() as session:
        invoice = SupplierInvoice(
            tenant_id=tenant.id, number=f"INV-RACE-{uuid.uuid4().hex[:6]}", po_id=po.id,
            supplier_id=po.supplier_id, status="approved", currency="EGP",
            subtotal=Decimal(total), tax_amount=Decimal("0"), total=Decimal(total),
            paid_amount=Decimal("0"), due_date=datetime.now(UTC) + timedelta(days=30),
            lines=[{"line_no": 1, "description": "Race item", "quantity": "10",
                    "unit_price": "1000", "line_total": total}],
            match_result={"status": "matched", "issues": []},
        )
        session.add(invoice)
        await session.commit()
        return invoice.id, po.id


async def _payment_outcome(invoice_id: str) -> tuple[int, Decimal, int]:
    """(ledger entries booked against the invoice, paid_amount, sum of those entries) as stored."""
    async with SessionLocal() as session:
        stored = (await session.execute(
            select(SupplierInvoice).where(SupplierInvoice.id == invoice_id))).scalar_one()
        entries = (await session.execute(
            select(SupplierLedgerEntry).where(SupplierLedgerEntry.invoice_id == invoice_id,
                                              SupplierLedgerEntry.kind == "payment")
        )).scalars().all()
    return len(entries), Decimal(str(stored.paid_amount)), sum((-Decimal(str(e.amount)) for e in entries), Decimal("0"))


async def scenario_payment_overpayment(client, headers) -> None:
    """C1: five simultaneous payments of the whole outstanding amount, each with its own reference.

    Different references matter: the same reference is the double-click case below, where the
    platform answers idempotently instead of refusing. This scenario is the one that asks whether
    two different payments can both be booked against the same outstanding amount.
    """
    invoice_id, _po = await _seed_invoice()

    async def pay(index: int) -> int:
        response = await client.post(
            f"/api/v1/invoices/{invoice_id}/payments", headers=headers["finance"],
            json={"amount": "10000", "method": "bank_transfer",
                  "reference": f"RACE-{index}-{uuid.uuid4().hex[:6]}"})
        return response.status_code

    statuses = await asyncio.gather(*(pay(index) for index in range(5)))
    successes = sum(1 for code in statuses if code in {200, 201})
    entries, paid, booked = await _payment_outcome(invoice_id)
    record("supplier payment: five distinct payments cannot overpay one invoice",
           successes == 1 and entries == 1 and paid == Decimal("10000") and booked == Decimal("10000"),
           f"{successes}/5 accepted, {entries} ledger entries, paid {paid}, booked {booked} of 10000")


async def scenario_payment_double_click(client, headers) -> None:
    """C2: the same payment fired five times - one booking, and the rest answered, not refused.

    A double click, a retry after a timeout and a replayed webhook all carry one reference. The
    platform must book it once. What it must not do is book it twice, and it must not answer the
    retry with a 500 from a unique-index violation either: that is what makes a client retry again.
    """
    invoice_id, _po = await _seed_invoice()
    reference = f"CLICK-{uuid.uuid4().hex[:6]}"

    async def pay(_index: int) -> int:
        response = await client.post(
            f"/api/v1/invoices/{invoice_id}/payments", headers=headers["finance"],
            json={"amount": "10000", "method": "bank_transfer", "reference": reference})
        return response.status_code

    statuses = await asyncio.gather(*(pay(index) for index in range(5)))
    entries, paid, booked = await _payment_outcome(invoice_id)
    server_errors = sum(1 for code in statuses if code >= 500)
    record("supplier payment: one reference books one payment, retries are answered",
           entries == 1 and paid == Decimal("10000") and booked == Decimal("10000") and server_errors == 0,
           f"{entries} ledger entries, paid {paid}, booked {booked}, "
           f"statuses {sorted(statuses)}, {server_errors} server error(s)")


async def scenario_approval_decision(client, headers) -> None:
    """D: five approvals of the same step — one decision, not five.

    The step has to be one the platform would actually accept: an award names the offer it awards
    (the platform never turns a ranking into an award), the decider holds the step's role, and the
    amount sits inside their limit. A fixture that gets any of that wrong is refused five times for
    a reason that has nothing to do with concurrency — which is how this check once reported a lost
    decision that had never been lost.
    """
    tenant, _rfq, _supplier = await _tenant_context()
    async with SessionLocal() as session:
        rfq = None
        offer = None
        for candidate in (await session.execute(
                select(RFQ).where(RFQ.tenant_id == tenant.id).order_by(RFQ.created_at.desc()))).scalars().all():
            rows = list((await session.execute(
                select(Offer).where(Offer.rfq_id == candidate.id).order_by(Offer.subtotal.asc()))).scalars().all())
            if rows:
                rfq, offer = candidate, rows[0]
                break
        if offer is None:
            record("approval decision: exactly one decision wins", False,
                   "no RFQ in the demo data carries an offer, so the step cannot be decided")
            return
        # Nothing else may stand in as "a remaining step of this chain".
        for row in (await session.execute(
                select(Approval).where(Approval.rfq_id == rfq.id,
                                       Approval.status.in_(("pending", "queued"))))).scalars().all():
            row.status = "cancelled"
        orders_before = len((await session.execute(
            select(PurchaseOrder).where(PurchaseOrder.rfq_id == rfq.id))).scalars().all())
        approval = Approval(
            tenant_id=tenant.id, rfq_id=rfq.id, approver_role="finance_approver",
            status="pending", step_no=1,
            amount=Decimal(str(offer.total_base or offer.subtotal or 0)),
            currency=rfq.currency, offer_id=offer.id,
        )
        session.add(approval)
        await session.commit()
        approval_id = approval.id

    async def decide(_index: int) -> tuple[int, str]:
        response = await client.post(f"/api/v1/approvals/{approval_id}/decide",
                                     headers=headers["finance"],
                                     json={"decision": "approve", "comment": "race"})
        return response.status_code, response.text[:200]

    answers = await asyncio.gather(*(decide(index) for index in range(5)))
    statuses = [code for code, _ in answers]
    successes = sum(1 for code in statuses if code == 200)
    async with SessionLocal() as session:
        stored = (await session.execute(
            select(Approval).where(Approval.id == approval_id))).scalar_one()
        orders_after = len((await session.execute(
            select(PurchaseOrder).where(PurchaseOrder.rfq_id == rfq.id))).scalars().all())
    # The statuses are in the message on purpose: when every decision is refused, the question is
    # whether the race lost the decision or whether the request was never acceptable, and only the
    # status codes and the platform's own words tell those apart.
    record("approval decision: exactly one decision wins",
           successes == 1 and stored.status == "approved" and orders_after == orders_before + 1,
           f"{successes}/5 decisions accepted, statuses {sorted(statuses)}, final status {stored.status}, "
           f"purchase orders {orders_before} -> {orders_after}, first answer {answers[0][1]!r}")


async def scenario_po_cancel(client, headers) -> None:
    """E: five cancellations of one order — one cancellation, one release of the commitment.

    Cancelling gives the order's commitment back to its budget, so the race that matters is the
    money: two winners would release it twice and report a budget as free that is not. The proof
    builds its own RFQ, its own approval chain and its own budget, so the cancelling authority is
    the committing step of the chain that awarded this order and nothing else has a say: the caller
    is authorised, and a refusal here can only be about the race.
    """
    from app.services import budget as budget_service

    # Its own RFQ and its own committing step, recorded on the order: the caller holds the award's
    # authority, so a refusal here can only be about the race.
    po = await _seed_po("100", award_role="procurement_manager")
    async with SessionLocal() as session:
        tenant = (await session.execute(select(Tenant).where(Tenant.id == po.tenant_id))).scalar_one()
        category = f"RACE-{uuid.uuid4().hex[:8]}"
        budget = await budget_service.create_budget(
            session, tenant, code=f"B-{category}", name="Race", name_ar="سباق",
            period_start=datetime(2026, 1, 1, tzinfo=UTC),
            period_end=datetime(2026, 12, 31, tzinfo=UTC), cost_center_id=None,
            category_code=category, amount=Decimal("1000000"), currency="EGP", actor_id=None)
        await budget_service.commit(session, tenant, budget, amount=Decimal(str(po.amount)),
                                    ref_type="purchase_order", ref_id=po.id)
        await session.commit()
        budget_id = budget.id
        po_id = po.id

    async def cancel(_index: int) -> tuple[int, str]:
        response = await client.post(f"/api/v1/purchase-orders/{po.id}/cancel",
                                     headers=headers["manager"],
                                     json={"reason": "concurrency proof"})
        return response.status_code, response.text[:160]

    answers = await asyncio.gather(*(cancel(index) for index in range(5)))
    statuses = [code for code, _ in answers]
    successes = sum(1 for code in statuses if code == 200)
    async with SessionLocal() as session:
        stored = (await session.execute(
            select(PurchaseOrder).where(PurchaseOrder.id == po.id))).scalar_one()
        releases = list((await session.execute(
            select(BudgetLedgerEntry).where(BudgetLedgerEntry.budget_id == budget_id,
                                            BudgetLedgerEntry.ref_type == "purchase_order",
                                            BudgetLedgerEntry.ref_id == po.id,
                                            BudgetLedgerEntry.kind == "release")
        )).scalars().all())
        state = await budget_service.budget_state(session, stored.tenant_id, budget_id)
    record("purchase order cancellation: one cancellation, one release",
           successes == 1 and stored.status == "cancelled" and len(releases) == 1
           and Decimal(state["committed"]) == Decimal("0")
           and Decimal(state["available"]) == Decimal(state["amount"]),
           f"{successes}/5 cancellations accepted, statuses {sorted(statuses)}, "
           f"final status {stored.status}, {len(releases)} release row(s), "
           f"committed {state['committed']}, first answer {answers[0][1]!r}")


async def main() -> int:
    parser = argparse.ArgumentParser(description="Race-condition proof for ProcureAI")
    parser.add_argument("--base-url", default="http://localhost:8000")
    args = parser.parse_args()
    if "sqlite" in os.environ.get("DATABASE_URL", ""):
        print("note  this proof needs PostgreSQL: SQLite has no row locks")

    limits = httpx.Limits(max_connections=32, max_keepalive_connections=32)
    async with httpx.AsyncClient(base_url=args.base_url, timeout=httpx.Timeout(60.0),
                                 limits=limits) as client:
        headers = await login(client)
        await scenario_receipt(client, headers)
        await scenario_journal_posting(client, headers)
        await scenario_payment_overpayment(client, headers)
        await scenario_payment_double_click(client, headers)
        await scenario_approval_decision(client, headers)
        await scenario_po_cancel(client, headers)

    failures = [name for name, ok, _detail in results if not ok]
    print()
    if failures:
        print(f"{len(failures)} invariant(s) broken: {', '.join(failures)}")
        return 1
    print("All concurrency invariants held.")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
