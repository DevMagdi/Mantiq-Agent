"""Accounting: reporting."""
from __future__ import annotations

import hashlib
import json
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.entities import (
    CostAllocation,
    JournalEntry,
    JournalLine,
    PurchaseOrder,
    Supplier,
    SupplierInvoice,
    SupplierLedgerEntry,
    Tenant,
)
from app.services import numbers

from .base import (
    ACCOUNT_AP,
    ENTRY_KINDS,
    EPSILON,
    STATUS_LABELS,
    AccountingError,
)
from .chart import (
    list_accounts,
    list_cost_centers,
)


# ------------------------------------------------------------------ reporting
def entry_view(entry: JournalEntry, *, account_names: dict[str, str] | None = None) -> dict:
    label_en, label_ar = STATUS_LABELS.get(entry.status, (entry.status, entry.status))
    kind_en, kind_ar = ENTRY_KINDS.get(entry.source_type, (entry.source_type, entry.source_type))
    names = account_names or {}
    return {
        "id": entry.id, "number": entry.number, "entry_date": entry.entry_date,
        "currency": entry.currency, "memo": entry.memo, "memo_ar": entry.memo_ar,
        "status": entry.status, "status_label": label_en, "status_label_ar": label_ar,
        "source_type": entry.source_type, "source_label": kind_en, "source_label_ar": kind_ar,
        "source_id": entry.source_id, "po_id": entry.po_id, "invoice_id": entry.invoice_id,
        "receipt_id": entry.receipt_id, "supplier_id": entry.supplier_id,
        "total_debit": str(entry.total_debit), "total_credit": str(entry.total_credit),
        "balanced": abs(Decimal(str(entry.total_debit)) - Decimal(str(entry.total_credit))) <= EPSILON,
        "created_by": entry.created_by, "created_at": entry.created_at,
        "posted_by": entry.posted_by, "posted_at": entry.posted_at,
        "reversal_of": entry.reversal_of, "reversed_by": entry.reversed_by,
        "reversal_reason": entry.reversal_reason,
        "lines": [
            {**line, "account_name": names.get(line.get("account_code", ""), "")}
            for line in (entry.lines or [])
        ],
    }


async def list_entries(session: AsyncSession, tenant_id: str, *, status: str | None = None,
                       po_id: str | None = None, invoice_id: str | None = None,
                       source_type: str | None = None, limit: int = 100) -> list[JournalEntry]:
    query = select(JournalEntry).where(JournalEntry.tenant_id == tenant_id)
    if status:
        query = query.where(JournalEntry.status == status)
    if po_id:
        query = query.where(JournalEntry.po_id == po_id)
    if invoice_id:
        query = query.where(JournalEntry.invoice_id == invoice_id)
    if source_type:
        query = query.where(JournalEntry.source_type == source_type)
    return list((await session.execute(
        query.order_by(JournalEntry.entry_date.desc(), JournalEntry.created_at.desc()).limit(min(limit, 500))
    )).scalars().all())


async def _base_currency(session: AsyncSession, tenant_id: str) -> str:
    """The tenant's base currency: the one every ledger report is stated in."""
    value = (await session.execute(
        select(Tenant.currency).where(Tenant.id == tenant_id)
    )).scalar_one_or_none()
    return (value or "EGP").upper()[:3]


async def trial_balance(session: AsyncSession, tenant_id: str, *, currency: str | None = None) -> dict:
    """Debits and credits per account over *posted* lines, in the tenant's base currency.

    The lines were converted when they were posted, and each carries the base amount it was converted
    to, so this sums like with like. ``source_totals`` shows what arrived in each currency before the
    conversion, which is the only place the original amounts still appear as a total.
    """
    base_currency = (currency or await _base_currency(session, tenant_id)).upper()[:3]
    query = (
        select(JournalLine.account_code,
               func.coalesce(func.sum(JournalLine.debit_base), 0).label("debit"),
               func.coalesce(func.sum(JournalLine.credit_base), 0).label("credit"))
        .join(JournalEntry, JournalEntry.id == JournalLine.entry_id)
        # A reversed entry still stands in the ledger until its mirror is posted, so both are summed.
        .where(JournalEntry.tenant_id == tenant_id, JournalEntry.status.in_(["posted", "reversed"]))
        .group_by(JournalLine.account_code)
    )
    rows = (await session.execute(query)).all()
    accounts = {row.code: row for row in await list_accounts(session, tenant_id, active_only=False)}
    items: list[dict] = []
    total_debit = Decimal("0")
    total_credit = Decimal("0")
    for code, debit, credit in rows:
        debit = numbers.money(debit or 0)
        credit = numbers.money(credit or 0)
        account = accounts.get(code)
        total_debit += debit
        total_credit += credit
        items.append({
            "code": code,
            "account_code": code,
            "account_name": account.name if account else "",
            "account_name_ar": account.name_ar if account else "",
            "kind": account.kind if account else "",
            "debit": str(debit), "credit": str(credit),
            "balance": str(numbers.money(debit - credit)),
        })
    items.sort(key=lambda row: row["account_code"])
    source_rows = (await session.execute(
        select(JournalLine.currency,
               func.coalesce(func.sum(JournalLine.debit), 0),
               func.coalesce(func.sum(JournalLine.credit), 0))
        .join(JournalEntry, JournalEntry.id == JournalLine.entry_id)
        .where(JournalEntry.tenant_id == tenant_id, JournalEntry.status.in_(["posted", "reversed"]))
        .group_by(JournalLine.currency)
    )).all()
    return {
        "items": items,
        "total_debit": str(numbers.money(total_debit)),
        "total_credit": str(numbers.money(total_credit)),
        "balanced": abs(total_debit - total_credit) <= EPSILON,
        "currency": base_currency,
        "base_currency": base_currency,
        "source_totals": [{
            "currency": code or base_currency,
            "debit": str(numbers.money(debit or 0)),
            "credit": str(numbers.money(credit or 0)),
        } for code, debit, credit in source_rows],
    }


async def cost_report(session: AsyncSession, tenant_id: str, *, group_by: str = "cost_center",
                      po_id: str | None = None) -> dict:
    """Posted analytical facts grouped by cost centre, unit, item, supplier or purchase order.

    The amounts are the base-currency amounts written when the posting happened, so a report that
    spans currencies still adds up.
    """
    if group_by not in {"cost_center", "item", "unit", "supplier", "po"}:
        raise AccountingError("group_by must be cost_center, item, unit, supplier or po.",
                              code="invalid_group_by")
    query = (select(CostAllocation).join(JournalEntry, JournalEntry.id == CostAllocation.journal_entry_id)
             .where(JournalEntry.tenant_id == tenant_id, JournalEntry.status == "posted"))
    if po_id:
        query = query.where(CostAllocation.po_id == po_id)
    rows = list((await session.execute(query)).scalars().all())

    supplier_of: dict[str, str] = {}
    if group_by == "supplier" and rows:
        entries = list((await session.execute(
            select(JournalEntry).where(JournalEntry.id.in_({row.journal_entry_id for row in rows}))
        )).scalars().all())
        supplier_of = {entry.id: entry.supplier_id or "" for entry in entries}

    attribute = {"cost_center": "cost_center_code", "item": "item_id", "unit": "unit_number",
                 "po": "po_id"}.get(group_by)
    buckets: dict[str, Decimal] = {}
    for row in rows:
        if group_by == "supplier":
            bucket = supplier_of.get(row.journal_entry_id, "")
        else:
            bucket = getattr(row, attribute) or ""
        buckets[bucket] = buckets.get(bucket, Decimal("0")) + Decimal(str(row.amount_base))

    labels: dict[str, tuple[str, str]] = {}
    centers = {center.code: center for center in
               await list_cost_centers(session, tenant_id, active_only=False)}
    if group_by == "cost_center":
        labels = {code: (center.name, center.name_ar) for code, center in centers.items()}
    elif group_by == "supplier" and buckets:
        suppliers = {row.id: row for row in (await session.execute(
            select(Supplier).where(Supplier.id.in_([key for key in buckets if key])))).scalars().all()}
        labels = {key: ((supplier.name if supplier else key), (supplier.name_ar if supplier else "") or "")
                  for key, supplier in suppliers.items()}
    elif group_by == "item" and buckets:
        from app.db.models.entities import Item  # local import: only the item report needs it

        items = {row.id: row for row in (await session.execute(
            select(Item).where(Item.id.in_([key for key in buckets if key])))).scalars().all()}
        labels = {key: (row.name, row.name_ar or "") for key, row in items.items()}
    elif group_by == "po" and buckets:
        orders = {row.id: row for row in (await session.execute(
            select(PurchaseOrder).where(PurchaseOrder.id.in_([key for key in buckets if key])))).scalars().all()}
        labels = {key: (row.code, row.code) for key, row in orders.items()}

    total = sum(buckets.values(), Decimal("0"))
    items = [{
        "key": bucket,
        "label": labels.get(bucket, (bucket or "—", ""))[0],
        "label_ar": labels.get(bucket, (bucket or "—", ""))[1],
        "amount": str(numbers.money(amount)),
        "share_pct": round(float(amount / total * 100), 2) if total else 0.0,
    } for bucket, amount in buckets.items()]
    items.sort(key=lambda row: Decimal(row["amount"]), reverse=True)
    return {"group_by": group_by, "items": items, "total": str(numbers.money(total)),
            "currency": (rows[0].base_currency if rows else await _base_currency(session, tenant_id))}


async def supplier_account(session: AsyncSession, tenant_id: str, supplier_id: str) -> dict:
    """The supplier sub-ledger: invoices, payments, notes and their journal support.

    Every amount is reported twice: as the entry stated it (``debit``/``credit`` with ``currency``)
    and as it stands in the base currency (``debit_base``/``credit_base``). The payable is the base
    figure, because a supplier paid in two currencies owes one balance.
    """
    rows = (await session.execute(
        select(JournalLine, JournalEntry).join(JournalEntry, JournalEntry.id == JournalLine.entry_id)
        .where(JournalLine.tenant_id == tenant_id, JournalLine.account_code == ACCOUNT_AP,
               JournalEntry.supplier_id == supplier_id,
               # A reversed entry and its mirror both stand in the ledger until they net out.
               JournalEntry.status.in_(["posted", "reversed"]))
        .order_by(JournalEntry.entry_date)
    )).all()
    movements: list[dict] = []
    debit = Decimal("0")
    credit = Decimal("0")
    for line, entry in rows:
        debit += Decimal(str(line.debit_base))
        credit += Decimal(str(line.credit_base))
        source_en, source_ar = ENTRY_KINDS.get(entry.source_type,
                                               (entry.source_type, entry.source_type))
        movements.append({
            "entry_id": entry.id, "number": entry.number, "entry_date": entry.entry_date,
            "source_type": entry.source_type,
            "source_label": source_en, "source_label_ar": source_ar,
            "description": line.description,
            "debit": str(line.debit), "credit": str(line.credit),
            "currency": line.currency, "fx_rate": str(line.fx_rate),
            "debit_base": str(line.debit_base), "credit_base": str(line.credit_base),
            "invoice_id": entry.invoice_id,
        })
    ledger = list((await session.execute(
        select(SupplierLedgerEntry).where(SupplierLedgerEntry.tenant_id == tenant_id,
                                          SupplierLedgerEntry.supplier_id == supplier_id)
        .order_by(SupplierLedgerEntry.entry_date)
    )).scalars().all())
    supplier = (await session.execute(select(Supplier).where(Supplier.id == supplier_id))).scalar_one_or_none()
    base_currency = (rows[0][0].base_currency if rows else await _base_currency(session, tenant_id))
    return {
        "supplier_id": supplier_id,
        "supplier_name": supplier.name if supplier else supplier_id,
        "supplier_name_ar": (supplier.name_ar if supplier else "") or "",
        # A credit balance in AP is what the tenant owes; the sign follows debit - credit.
        "payable": str(numbers.money(credit - debit)),
        "debit_total": str(numbers.money(debit)),
        "credit_total": str(numbers.money(credit)),
        "currency": base_currency,
        "base_currency": base_currency,
        "fx_difference": (await fx_differences(session, tenant_id, supplier_id=supplier_id))["total"],
        "movements": movements,
        "ledger_entries": [{
            "id": row.id, "kind": row.kind, "amount": str(row.amount), "currency": row.currency,
            "amount_base": str(row.amount_base), "base_currency": row.base_currency,
            "fx_rate": str(row.fx_rate),
            "entry_date": row.entry_date, "method": row.method, "reference": row.reference,
            "invoice_id": row.invoice_id, "po_id": row.po_id,
        } for row in ledger],
    }


async def fx_differences(session: AsyncSession, tenant_id: str, *,
                         supplier_id: str | None = None) -> dict:
    """The part of the AP control balance that the invoices cannot explain.

    An invoice is posted at one rate and paid at another. The difference is an FX gain or loss that
    this build does not book, so it stays in the AP control account as a residual: without this
    report a supplier whose foreign invoice was settled would show a payable that is not zero for a
    reason nobody can see. Each row names the invoice, the rate it was posted at, the base amount the
    documents still expect, and the difference between that and what the ledger holds.

    A reversed posting is not an FX difference: an invoice whose posting was reversed is skipped
    entirely, and a reversed payment nets out through its mirror.
    """
    query = select(SupplierInvoice).where(SupplierInvoice.tenant_id == tenant_id)
    if supplier_id:
        query = query.where(SupplierInvoice.supplier_id == supplier_id)
    invoices = list((await session.execute(query)).scalars().all())
    if not invoices:
        return {"total": "0", "items": [], "currency": await _base_currency(session, tenant_id)}
    invoice_ids = [invoice.id for invoice in invoices]
    rows = (await session.execute(
        select(JournalLine, JournalEntry).join(JournalEntry, JournalEntry.id == JournalLine.entry_id)
        .where(JournalLine.tenant_id == tenant_id, JournalLine.account_code == ACCOUNT_AP,
               JournalEntry.invoice_id.in_(invoice_ids),
               JournalEntry.status.in_(["posted", "reversed"]))
    )).all()

    posted_invoice_rate: dict[str, Decimal] = {}
    invoice_base: dict[str, Decimal] = {}
    payment_base: dict[str, Decimal] = {}
    for line, entry in rows:
        if entry.source_type == "invoice" and entry.status == "posted":
            posted_invoice_rate[entry.invoice_id] = Decimal(str(line.fx_rate))
        if entry.source_type == "invoice":
            invoice_base[entry.invoice_id] = invoice_base.get(entry.invoice_id, Decimal("0")) + (
                Decimal(str(line.credit_base)) - Decimal(str(line.debit_base)))
        elif entry.source_type == "payment":
            payment_base[entry.invoice_id] = payment_base.get(entry.invoice_id, Decimal("0")) + (
                Decimal(str(line.debit_base)) - Decimal(str(line.credit_base)))

    items: list[dict] = []
    total = Decimal("0")
    for invoice in invoices:
        rate = posted_invoice_rate.get(invoice.id)
        if rate is None:
            continue  # no live posting: nothing in AP to reconcile
        total_amount = numbers.parse_decimal(invoice.total) or Decimal("0")
        paid = numbers.parse_decimal(invoice.paid_amount) or Decimal("0")
        remaining = numbers.money(total_amount - paid)
        expected = numbers.money(remaining * rate)
        held = invoice_base.get(invoice.id, Decimal("0")) - payment_base.get(invoice.id, Decimal("0"))
        residual = numbers.money(held - expected)
        if abs(residual) <= EPSILON:
            continue
        total += residual
        items.append({
            "invoice_id": invoice.id, "number": invoice.number,
            "supplier_id": invoice.supplier_id, "currency": invoice.currency,
            "posting_rate": str(rate), "remaining": str(remaining),
            "expected_base": str(expected), "held_base": str(numbers.money(held)),
            "difference": str(residual),
        })
    items.sort(key=lambda row: abs(Decimal(row["difference"])), reverse=True)
    return {"total": str(numbers.money(total)), "items": items,
            "currency": await _base_currency(session, tenant_id)}


async def postings_for_po(session: AsyncSession, tenant_id: str, po_id: str) -> list[JournalEntry]:
    return await list_entries(session, tenant_id, po_id=po_id, limit=200)


def fingerprint(payload: dict) -> str:
    """Stable hash used by the audit package manifest (order-independent JSON)."""
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode("utf-8")).hexdigest()
