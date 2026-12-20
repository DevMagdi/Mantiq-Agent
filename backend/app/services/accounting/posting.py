"""Accounting: posting from purchase documents."""
from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.entities import (
    AuditPackage,
    GoodsReceipt,
    JournalEntry,
    PurchaseOrder,
    SupplierInvoice,
    Tenant,
)
from app.services import numbers
from app.services.receiving import po_lines, received_totals

from .base import (
    ACCOUNT_AP,
    ACCOUNT_BANK,
    ACCOUNT_GRIR,
    ACCOUNT_INVENTORY,
    ACCOUNT_PRICE_VARIANCE,
    ACCOUNT_ROUNDING,
    ACCOUNT_VAT_INPUT,
    ENTRY_KINDS,
    EPSILON,
    UNALLOCATED_CENTER,
    AccountingError,
)
from .chart import (
    list_cost_centers,
)
from .journal import (
    _line,
    create_entry,
)


# ------------------------------------------------------------------ posting from purchase documents
async def _confirmed_receipt_value(session: AsyncSession, tenant_id: str, po: PurchaseOrder) -> dict:
    """Accepted quantity per line and its value at PO price (the GR/IR accrual basis)."""
    totals = await received_totals(session, tenant_id, po.id)
    rows: list[dict] = []
    total = Decimal("0")
    for line in po_lines(po):
        accepted = totals.get(line["line_no"], Decimal("0"))
        if accepted <= 0:
            continue
        amount = numbers.money(accepted * (line["unit_price"] or Decimal("0")))
        total += amount
        rows.append({"line_no": line["line_no"], "description": line.get("description", ""),
                     "quantity": accepted, "unit_price": line["unit_price"] or Decimal("0"),
                     "amount": amount, "uom": line.get("uom", "")})
    return {"rows": rows, "total": numbers.money(total)}


def _allocation_index(allocations: list[dict] | None) -> dict[int, dict]:
    index: dict[int, dict] = {}
    for row in allocations or []:
        index[int(row.get("line_no") or 0)] = row
    return index


async def _validate_allocation(session: AsyncSession, tenant: Tenant, row: dict | None,
                               line_no: int) -> dict:
    """Return a normalised allocation, defaulting to the unallocated cost centre."""
    code = (row or {}).get("cost_center_code") or UNALLOCATED_CENTER
    centers = {center.code for center in await list_cost_centers(session, tenant.id)}
    if code not in centers:
        raise AccountingError(f"Cost centre {code} does not exist for line {line_no}.",
                              code="unknown_cost_center", extra={"line_no": line_no})
    unit = (row or {}).get("unit_number")
    if unit and (len(str(unit)) > 40 or not str(unit).strip()):
        raise AccountingError(f"Unit number on line {line_no} is invalid.", code="invalid_unit_number",
                              extra={"line_no": line_no})
    return {"cost_center_code": code, "unit_number": (str(unit).strip() if unit else None),
            "item_id": (row or {}).get("item_id") or None}


async def _accrued_by_line(session: AsyncSession, tenant_id: str, po_id: str) -> dict[int, Decimal]:
    """Value already accrued per PO line, counting drafts as well as postings (no double accrual)."""
    entries = list((await session.execute(
        select(JournalEntry).where(JournalEntry.tenant_id == tenant_id, JournalEntry.po_id == po_id,
                                   JournalEntry.source_type == "receipt_accrual",
                                   JournalEntry.status.in_(["draft", "posted"]))
    )).scalars().all())
    accrued: dict[int, Decimal] = {}
    for entry in entries:
        for line in entry.lines or []:
            if line.get("account_code") != ACCOUNT_INVENTORY:
                continue
            line_no = int(line.get("po_line_no") or 0)
            accrued[line_no] = accrued.get(line_no, Decimal("0")) + (
                numbers.parse_decimal(line.get("debit")) or Decimal("0"))
    return accrued


async def draft_receipt_accrual(session: AsyncSession, tenant: Tenant, po: PurchaseOrder, *,
                                allocations: list[dict] | None = None, created_by: str | None = None,
                                entry_date: datetime | None = None) -> JournalEntry:
    """Dr Inventory / Cr GR/IR for what was confirmed and not accrued yet, at PO cost.

    Partial receipts are the norm, so the accrual covers only the *increment*: the value of the
    confirmed quantity minus what previous accruals already booked for that line.
    """
    value = await _confirmed_receipt_value(session, tenant.id, po)
    if not value["rows"]:
        raise AccountingError(
            "Nothing is confirmed as received yet, so there is nothing to accrue.",
            code="no_confirmed_receipt",
        )
    accrued = await _accrued_by_line(session, tenant.id, po.id)
    allocated = _allocation_index(allocations)
    lines: list[dict] = []
    delta_total = Decimal("0")
    for row in value["rows"]:
        already = accrued.get(row["line_no"], Decimal("0"))
        delta = numbers.money(row["amount"] - already)
        if delta <= EPSILON:
            continue
        alloc = await _validate_allocation(session, tenant, allocated.get(row["line_no"]), row["line_no"])
        line = _line(len(lines) + 1, ACCOUNT_INVENTORY, f"Received: {row['description']}", debit=delta,
                     cost_center_code=alloc["cost_center_code"], unit_number=alloc["unit_number"],
                     item_id=alloc["item_id"])
        line["po_line_no"] = row["line_no"]
        line["quantity"] = str(row["quantity"])
        lines.append(line)
        delta_total += delta
    if not lines:
        raise AccountingError(
            "Every confirmed quantity on this order is already accrued.",
            code="duplicate_accrual",
        )
    lines.append(_line(len(lines) + 1, ACCOUNT_GRIR,
                       f"GR/IR clearing for {po.code}", credit=delta_total))
    receipt = (await session.execute(
        select(GoodsReceipt).where(GoodsReceipt.tenant_id == tenant.id, GoodsReceipt.po_id == po.id,
                                   GoodsReceipt.status == "confirmed")
        .order_by(GoodsReceipt.created_at.desc())
    )).scalars().first()
    memo_en, memo_ar = ENTRY_KINDS["receipt_accrual"]
    entry = await create_entry(
        session, tenant, entry_date=entry_date, currency=po.currency, memo=f"{memo_en} — {po.code}",
        memo_ar=f"{memo_ar} — {po.code}", lines=lines, source_type="receipt_accrual", source_id=po.id,
        po_id=po.id, receipt_id=receipt.id if receipt else None, supplier_id=po.supplier_id,
        created_by=created_by,
    )
    if receipt:
        entry.match_snapshot = {"receipt_code": receipt.code, "value": str(delta_total)}
    await session.flush()
    return entry


async def draft_invoice_posting(session: AsyncSession, tenant: Tenant, po: PurchaseOrder,
                                invoice: SupplierInvoice, *, allocations: list[dict] | None = None,
                                created_by: str | None = None,
                                entry_date: datetime | None = None) -> JournalEntry:
    """Clear GR/IR, book VAT and price variance, and create the payable for an approved invoice."""
    if invoice.status not in {"approved", "partially_paid", "paid"}:
        raise AccountingError(
            f"Invoice {invoice.number} is {invoice.status}; approve it before posting to the accounts.",
            code="invoice_not_approved",
        )
    if not invoice.approved_at:
        raise AccountingError("The invoice has no recorded approval.", code="invoice_not_approved")
    existing = (await session.execute(
        select(JournalEntry).where(JournalEntry.tenant_id == tenant.id,
                                   JournalEntry.invoice_id == invoice.id,
                                   JournalEntry.source_type == "invoice",
                                   JournalEntry.status.in_(["draft", "posted"]))
    )).scalars().first()
    if existing:
        raise AccountingError(
            f"Invoice {invoice.number} is already posted as {existing.number}.",
            code="duplicate_posting", extra={"entry_id": existing.id, "number": existing.number},
        )

    await _require_audit_review(session, tenant, po)
    match = invoice.match_result or {}
    if match.get("status") != "matched":
        raise AccountingError(
            "Only a clean three-way match can be posted; re-run the match or correct the invoice.",
            code="match_not_clean", extra={"match_status": match.get("status")},
        )

    ordered = {row["line_no"]: row for row in po_lines(po)}
    allocated = _allocation_index(allocations)
    # Was the receipt already accrued? Then the invoice clears GR/IR; otherwise the invoice is the
    # first recognition of the cost and must hit inventory (or expense) with its cost centre. The
    # check is on posted entries, so the two paths can never double-count the same goods.
    accrual_posted = (await session.execute(
        select(JournalEntry.id).where(JournalEntry.tenant_id == tenant.id, JournalEntry.po_id == po.id,
                                      JournalEntry.source_type == "receipt_accrual",
                                      JournalEntry.status == "posted").limit(1)
    )).scalar_one_or_none() is not None

    lines: list[dict] = []
    clearing_total = Decimal("0")
    variance_net = Decimal("0")
    for index, raw in enumerate(invoice.lines or [], start=1):
        line_no = int(raw.get("line_no") or index)
        quantity = numbers.parse_decimal(raw.get("quantity")) or Decimal("0")
        unit_price = numbers.parse_decimal(raw.get("unit_price")) or Decimal("0")
        po_price = (ordered.get(line_no) or {}).get("unit_price") or Decimal("0")
        clearing = numbers.money(quantity * po_price)
        invoiced = numbers.money(quantity * unit_price)
        variance = numbers.money(invoiced - clearing)
        clearing_total += clearing
        variance_net += variance
        alloc = await _validate_allocation(session, tenant, allocated.get(line_no), line_no)
        if not accrual_posted and clearing > 0:
            line = _line(len(lines) + 1, ACCOUNT_INVENTORY,
                         f"Invoice {invoice.number}: {raw.get('description', '')}",
                         debit=clearing, cost_center_code=alloc["cost_center_code"],
                         unit_number=alloc["unit_number"], item_id=alloc["item_id"])
            line["po_line_no"] = line_no
            line["quantity"] = str(quantity)
            lines.append(line)

    if accrual_posted and clearing_total > 0:
        lines.append(_line(len(lines) + 1, ACCOUNT_GRIR,
                           f"Clear GR/IR — {invoice.number}", debit=clearing_total))
    if variance_net > 0:
        lines.append(_line(len(lines) + 1, ACCOUNT_PRICE_VARIANCE,
                           f"Unfavourable price variance — {invoice.number}", debit=variance_net))
    elif variance_net < 0:
        lines.append(_line(len(lines) + 1, ACCOUNT_PRICE_VARIANCE,
                           f"Favourable price variance — {invoice.number}", credit=-variance_net))
    tax = numbers.money(numbers.parse_decimal(invoice.tax_amount) or Decimal("0"))
    if tax > 0:
        lines.append(_line(len(lines) + 1, ACCOUNT_VAT_INPUT, f"VAT input — {invoice.number}", debit=tax))
    lines.append(_line(len(lines) + 1, ACCOUNT_AP, f"Payable to supplier — {invoice.number}",
                       credit=invoice.total, supplier_id=invoice.supplier_id))
    debit_sum = sum((numbers.parse_decimal(row["debit"]) or Decimal("0") for row in lines), Decimal("0"))
    credit_sum = sum((numbers.parse_decimal(row["credit"]) or Decimal("0") for row in lines), Decimal("0"))
    gap = numbers.money(debit_sum - credit_sum)
    if abs(gap) > Decimal("0.0001"):
        if abs(gap) > Decimal("1"):
            raise AccountingError(
                f"The invoice lines do not reconcile with its total ({gap}); re-run the match.",
                code="posting_unbalanced", extra={"difference": str(gap)},
            )
        lines.append(_line(len(lines) + 1, ACCOUNT_ROUNDING, f"Rounding — {invoice.number}",
                           debit=-gap if gap < 0 else "0", credit=gap if gap > 0 else "0"))

    memo_en, memo_ar = ENTRY_KINDS["invoice"]
    entry = await create_entry(
        session, tenant, entry_date=entry_date or invoice.approved_at, currency=invoice.currency,
        memo=f"{memo_en} — {invoice.number}", memo_ar=f"{memo_ar} — {invoice.number}", lines=lines,
        source_type="invoice", source_id=invoice.id, po_id=po.id, invoice_id=invoice.id,
        supplier_id=invoice.supplier_id, created_by=created_by,
        match_snapshot={"status": match.get("status"), "issues": match.get("issues", []),
                        "totals": match.get("totals", {}), "checked_at": match.get("checked_at")},
    )
    return entry


async def _require_audit_review(session: AsyncSession, tenant: Tenant, po: PurchaseOrder) -> None:
    """The payable may only reach the ledger once the auditor accepted the evidence package.

    A tenant can switch this off in settings (``accounting_require_audit_review = false``) for a
    small operation with no separate auditor, but the default is on: it is what makes the
    "Ready for audit -> Posted to accounts" order in the stage machine real rather than decorative.
    """
    if (tenant.settings or {}).get("accounting_require_audit_review") is False:
        return
    package = (await session.execute(
        select(AuditPackage).where(AuditPackage.tenant_id == tenant.id, AuditPackage.po_id == po.id)
        .order_by(AuditPackage.created_at.desc())
    )).scalars().first()
    if not package:
        raise AccountingError(
            "Assemble and get the auditor's acceptance on the document package before posting the "
            "invoice to the accounts.", code="audit_review_required")
    if package.status != "reviewed" or package.decision != "accepted":
        raise AccountingError(
            f"The audit package {package.code} is '{package.status}'; it must be reviewed and accepted "
            "before the invoice is posted.", code="audit_review_required",
            extra={"package_id": package.id, "package_status": package.status})


async def draft_payment_posting(session: AsyncSession, tenant: Tenant, po: PurchaseOrder,
                                invoice: SupplierInvoice, *, amount: Decimal | str | None = None,
                                created_by: str | None = None,
                                entry_date: datetime | None = None) -> JournalEntry:
    """Dr AP / Cr Bank for a payment booked through ``record_payment`` (money already moved)."""
    paid = numbers.money(numbers.parse_decimal(invoice.paid_amount) or Decimal("0"))
    value = numbers.money(numbers.parse_decimal(amount) or paid)
    if value <= 0:
        raise AccountingError("There is no payment to post for this invoice.", code="no_payment")
    if value > paid + EPSILON:
        raise AccountingError(
            f"Cannot post {value}: only {paid} is recorded as paid on {invoice.number}.",
            code="payment_exceeds_recorded",
        )
    existing_total = (await session.execute(
        select(func.coalesce(func.sum(JournalEntry.total_debit), 0)).where(
            JournalEntry.tenant_id == tenant.id, JournalEntry.invoice_id == invoice.id,
            JournalEntry.source_type == "payment", JournalEntry.status.in_(["draft", "posted"]))
    )).scalar_one() or 0
    remaining = numbers.money(paid - Decimal(str(existing_total)))
    if remaining <= EPSILON:
        raise AccountingError(f"Every payment on {invoice.number} is already posted.",
                              code="payment_already_posted")
    value = min(value, remaining)
    lines = [
        _line(1, ACCOUNT_AP, f"Settle payable — {invoice.number}", debit=value,
              supplier_id=invoice.supplier_id),
        _line(2, ACCOUNT_BANK, f"Bank payment — {invoice.number}", credit=value),
    ]
    memo_en, memo_ar = ENTRY_KINDS["payment"]
    return await create_entry(
        session, tenant, entry_date=entry_date or datetime.now(UTC), currency=invoice.currency,
        memo=f"{memo_en} — {invoice.number}", memo_ar=f"{memo_ar} — {invoice.number}", lines=lines,
        source_type="payment", source_id=invoice.id, po_id=po.id, invoice_id=invoice.id,
        supplier_id=invoice.supplier_id, created_by=created_by,
    )


