"""Supplier performance measured from what happened, not from a field someone typed.

The procurement loop used to close on the wrong side: a supplier's quality rating was only ever set
by hand, so a delivery the requester rejected at inspection left the score untouched. The receipts,
the promised dates and the three-way match results were already stored — this module is the
arithmetic that turns them into the three numbers a procurement head asks for, and the periodic
review record that judges them over a period instead of a lifetime average.

Definitions, in plain words (the same text the scorecard returns under ``definitions``):

**Quality — acceptance rate.** Over every goods receipt in the window that the requesting team
confirmed or rejected: total accepted quantity divided by total delivered quantity, as a percentage.
A receipt rejected at inspection counts its whole delivered quantity as not accepted, because the
goods went back. It is quantity-weighted on purpose: rejecting 1 of 1,000 units is not the same event
as rejecting 1 of 1.

**OTIF — on time in full.** For each purchase order with a promised delivery date in the window: the
order is *in full* when the accepted quantity covers the ordered quantity on every line, and *on
time* when the receipt that completed it arrived on or before the promised date plus a grace period
(default 0 days). OTIF is the percentage of measured orders that were both. An order that is still
short past its promise counts as a miss. An order with no promised date is not measured — it is
reported as unmeasured, never assumed on time.

**Invoice accuracy.** Over the supplier's invoices dated in the window: the percentage whose
three-way match (purchase order ↔ confirmed receipt ↔ invoice) came out clean. A price variance
beyond the tenant's tolerance, an invoiced quantity beyond what was confirmed received, a currency
or total mismatch, or billing before anything was confirmed received all count as inaccurate, and the
counts are broken down by issue code so a buyer can see *how* they were wrong.

**Composite score.** The weighted mean of the metrics that have data, renormalised over those
metrics, so a supplier with no invoices yet is not scored as if it had failed every one. Weights
default to quality 0.40, OTIF 0.40, invoice accuracy 0.20 and are configurable per tenant at
``tenant.settings['supplier_performance']['weights']``. With no data at all the score is ``None``,
not 0 — "we have not bought from them yet" is not the same as "they are terrible".

Everything here is deterministic arithmetic over stored rows. No model output reaches a score.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.entities import (
    GoodsReceipt,
    PurchaseOrder,
    Supplier,
    SupplierInvoice,
    SupplierPerformanceReview,
    SupplierRatingHistory,
    Tenant,
)
from app.services import numbers
from app.services.audit import audit

log = logging.getLogger("procureai.supplier_performance")

#: Weights for the composite score. Documented defaults, overridable per tenant.
DEFAULT_WEIGHTS: dict[str, float] = {"quality": 0.40, "otif": 0.40, "invoice_accuracy": 0.20}
#: Days of lateness still counted as on time (a delivery promised for the 5th arriving on the 6th).
DEFAULT_ON_TIME_GRACE_DAYS = 0
#: Trailing window used for the live quality rating that feeds supplier selection.
DEFAULT_LIVE_WINDOW_DAYS = 365
#: Default reporting period when a caller asks for a scorecard without one.
DEFAULT_REPORT_WINDOW_DAYS = 180
#: Evidence floor for the composite. Below these, a period holds too little to be scored: one receipt
#: of one unit is not a 100% supplier, and the number would be quoted as if it were.
DEFAULT_MIN_ORDERS = 3
DEFAULT_MIN_RECEIPTS = 2

DECISIONS = ("approved", "watch", "probation", "suspended", "no_change")
COMPONENTS = ("quality", "otif", "invoice_accuracy")
MATCHED = "matched"


@dataclass(frozen=True)
class PerformanceConfig:
    """The tenant's supplier-performance configuration, with the documented defaults applied."""

    weights: dict[str, float]
    on_time_grace_days: int
    live_window_days: int
    report_window_days: int
    min_orders: int
    min_receipts: int


def _positive_float(raw: object) -> float | None:
    parsed = numbers.parse_decimal(raw)
    if parsed is None or parsed <= 0:
        return None
    return float(parsed)


def config(tenant: Tenant) -> PerformanceConfig:
    """Read the tenant's settings, falling back to the documented defaults.

    A weight that is not a positive number is ignored rather than accepted as zero: a zero weight
    would silently drop a metric out of the composite, which is a decision an administrator has to
    make explicitly, not something a typo should do.
    """
    stored = dict((tenant.settings or {}).get("supplier_performance") or {})
    raw_weights = stored.get("weights") or {}
    weights: dict[str, float] = {}
    for name in COMPONENTS:
        weights[name] = _positive_float(raw_weights.get(name)) or DEFAULT_WEIGHTS[name]
    grace = stored.get("on_time_grace_days")
    grace_days = int(grace) if isinstance(grace, int | float) and grace >= 0 else DEFAULT_ON_TIME_GRACE_DAYS
    return PerformanceConfig(
        weights=weights,
        on_time_grace_days=grace_days,
        live_window_days=int(stored.get("live_window_days") or DEFAULT_LIVE_WINDOW_DAYS),
        report_window_days=int(stored.get("report_window_days") or DEFAULT_REPORT_WINDOW_DAYS),
        min_orders=int(stored.get("min_orders") or DEFAULT_MIN_ORDERS),
        min_receipts=int(stored.get("min_receipts") or DEFAULT_MIN_RECEIPTS),
    )


def definitions() -> dict[str, str]:
    """The plain-words definition of each number, so a scorecard explains itself."""
    return {
        "quality": ("Accepted quantity divided by delivered quantity on every receipt confirmed or "
                    "rejected in the period, as a percentage. A receipt rejected at inspection counts "
                    "as nothing accepted."),
        "otif": ("Percentage of purchase orders promised in the period that arrived complete on every "
                 "line and on or before the promised date (plus the grace period). Orders with no "
                 "promised date are reported as unmeasured, not counted as on time."),
        "invoice_accuracy": ("Percentage of the supplier's invoices in the period whose three-way match "
                             "against the purchase order and the confirmed receipt came out clean."),
        "composite": ("Weighted mean of the metrics that have data, renormalised over those metrics. "
                      "Null when the period holds no evidence either way."),
    }


# ------------------------------------------------------------------ metric building blocks
def _ordered_lines(po: PurchaseOrder) -> list[dict]:
    """PO lines normalised the way receiving does it: stable 1-based line_no, parsed quantities."""
    return [
        {**line, "line_no": index + 1,
         "quantity": numbers.parse_decimal(line.get("quantity")) or Decimal("0"),
         "unit_price": numbers.parse_decimal(line.get("unit_price")) or Decimal("0")}
        for index, line in enumerate(po.lines or [])
    ]


def _line_qty(line: dict, key: str) -> Decimal:
    return numbers.parse_decimal(line.get(key)) or Decimal("0")


async def _receipts(session: AsyncSession, tenant_id: str, supplier_id: str, start: datetime,
                    end: datetime, *, statuses: tuple[str, ...] = ("confirmed", "rejected"),
                    po_ids: list[str] | None = None) -> list[GoodsReceipt]:
    filters = [
        GoodsReceipt.tenant_id == tenant_id,
        GoodsReceipt.supplier_id == supplier_id,
        GoodsReceipt.status.in_(statuses),
    ]
    if po_ids is not None:
        filters.append(GoodsReceipt.po_id.in_(po_ids))
    rows = list((await session.execute(
        select(GoodsReceipt).where(*filters).order_by(GoodsReceipt.received_at, GoodsReceipt.created_at)
    )).scalars().all())
    if po_ids is None:
        rows = [row for row in rows if _within(row.received_at or row.created_at, start, end)]
    return rows


def _within(moment: datetime | None, start: datetime, end: datetime) -> bool:
    if moment is None:
        return False
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return start <= moment <= end


async def quality_metrics(session: AsyncSession, tenant_id: str, supplier_id: str, start: datetime,
                          end: datetime) -> dict:
    """Acceptance rate from the receipts the requesting team signed off or rejected."""
    receipts = await _receipts(session, tenant_id, supplier_id, start, end)
    delivered = Decimal("0")
    accepted = Decimal("0")
    rejected_receipts = 0
    receipts_with_rejection = 0
    for receipt in receipts:
        receipt_delivered = Decimal("0")
        receipt_accepted = Decimal("0")
        receipt_had_rejection = False
        for line in receipt.lines or []:
            received = _line_qty(line, "received_qty")
            # `accepted_qty` is what the warehouse booked as good; a rejected receipt means the
            # requester sent the goods back, so nothing on it counts as accepted.
            line_accepted = _line_qty(line, "accepted_qty") if receipt.status == "confirmed" else Decimal("0")
            receipt_delivered += received
            receipt_accepted += min(line_accepted, received) if line_accepted > 0 else Decimal("0")
            if _line_qty(line, "rejected_qty") > 0:
                receipt_had_rejection = True
        delivered += receipt_delivered
        accepted += receipt_accepted
        receipts_with_rejection += int(receipt_had_rejection)
        if receipt.status == "rejected":
            rejected_receipts += 1
    score = None
    if delivered > 0:
        score = float((accepted / delivered * 100).quantize(Decimal("0.01")))
    return {
        "score": score,
        "accepted_qty": str(numbers.money(accepted)),
        "delivered_qty": str(numbers.money(delivered)),
        "receipts": len(receipts),
        "rejected_receipts": rejected_receipts,
        "receipts_with_rejection": receipts_with_rejection,
    }


async def otif_metrics(session: AsyncSession, tenant_id: str, supplier_id: str, start: datetime,
                       end: datetime, *, grace_days: int = DEFAULT_ON_TIME_GRACE_DAYS) -> dict:
    """On time in full, per purchase order, against the date the supplier promised."""
    # An order belongs to the period when the promise fell inside it, or when it was completed inside
    # it. The second case is not a detail: an order promised for next week that arrived complete today
    # has been delivered, and leaving it out would show a buyer "0 orders measured" while the delivery
    # sat in the same period. Both conditions need the completion date, so this reads one supplier's
    # orders and filters them below rather than guessing in SQL.
    candidates = list((await session.execute(
        select(PurchaseOrder).where(
            PurchaseOrder.tenant_id == tenant_id,
            PurchaseOrder.supplier_id == supplier_id,
            PurchaseOrder.status != "cancelled",
            PurchaseOrder.promised_at.is_not(None),
        ).order_by(PurchaseOrder.promised_at)
    )).scalars().all())
    orders: list[PurchaseOrder] = []

    measured: list[dict] = []
    on_time_in_full = 0
    on_time = 0
    in_full = 0
    if candidates:
        receipts = list((await session.execute(
            select(GoodsReceipt).where(
                GoodsReceipt.tenant_id == tenant_id,
                GoodsReceipt.po_id.in_([order.id for order in candidates]),
                GoodsReceipt.status == "confirmed",
            ).order_by(GoodsReceipt.received_at, GoodsReceipt.created_at)
        )).scalars().all())
        by_po: dict[str, list[GoodsReceipt]] = {}
        for receipt in receipts:
            by_po.setdefault(receipt.po_id, []).append(receipt)

        for order in candidates:
            lines = _ordered_lines(order)
            if not lines:
                continue
            outstanding = {line["line_no"]: line["quantity"] for line in lines}
            completed_at: datetime | None = None
            for receipt in by_po.get(order.id, []):
                for line in receipt.lines or []:
                    line_no = int(line.get("line_no") or 0)
                    if line_no in outstanding:
                        outstanding[line_no] = max(Decimal("0"), outstanding[line_no] - _line_qty(line, "accepted_qty"))
                if completed_at is None and all(qty <= Decimal("0.000001") for qty in outstanding.values()):
                    completed_at = receipt.received_at or receipt.created_at
            promised = order.promised_at
            if promised is not None and promised.tzinfo is None:
                promised = promised.replace(tzinfo=UTC)
            promised_in_period = bool(promised and start <= promised <= end)
            completed_in_period = bool(completed_at and _within(completed_at, start, end))
            if not (promised_in_period or completed_in_period):
                continue
            orders.append(order)
            deadline = promised + timedelta(days=grace_days) if promised else None
            is_full = completed_at is not None
            is_on_time = bool(is_full and deadline and completed_at and completed_at <= deadline)
            on_time_in_full += int(is_full and is_on_time)
            on_time += int(is_on_time)
            in_full += int(is_full)
            measured.append({
                "po_id": order.id, "po_code": order.code,
                "promised_at": promised.isoformat() if promised else None,
                "completed_at": completed_at.isoformat() if completed_at else None,
                "in_full": is_full, "on_time": is_on_time,
                "days_late": (round((completed_at - deadline).total_seconds() / 86400, 1)
                              if completed_at and deadline and completed_at > deadline else 0),
            })

    # An order with no promise that is still in the period (issued in it, or delivered in it) is
    # reported as unmeasured. Counting it as a miss would punish the buyer for a missing date;
    # counting it as on time would invent a promise nobody made.
    unpromised = list((await session.execute(
        select(PurchaseOrder).where(
            PurchaseOrder.tenant_id == tenant_id,
            PurchaseOrder.supplier_id == supplier_id,
            PurchaseOrder.status != "cancelled",
            PurchaseOrder.promised_at.is_(None),
        )
    )).scalars().all())
    received_in_period = {row.po_id for row in
                          await _receipts(session, tenant_id, supplier_id, start, end)}
    unmeasured = sum(
        1 for order in unpromised
        if order.id in received_in_period or _within(order.issued_at, start, end)
    )

    score = float(Decimal(on_time_in_full) / Decimal(len(measured)) * 100) if measured else None
    return {
        "score": round(score, 2) if score is not None else None,
        "orders_measured": len(measured),
        "otif_orders": on_time_in_full,
        "on_time_orders": on_time,
        "in_full_orders": in_full,
        "orders_without_promised_date": unmeasured,
        # Orders in the period that exist but could not be measured: a missing promise is data the
        # buyer can fix, not an absence of activity, and the scorecard says so instead of quietly
        # renormalising it away.
        "orders_in_period": len(measured) + unmeasured,
        "orders": measured,
    }


async def invoice_accuracy_metrics(session: AsyncSession, tenant_id: str, supplier_id: str,
                                   start: datetime, end: datetime) -> dict:
    """How often the supplier's invoice survived the three-way match first time."""
    invoices = list((await session.execute(
        select(SupplierInvoice).where(
            SupplierInvoice.tenant_id == tenant_id,
            SupplierInvoice.supplier_id == supplier_id,
        ).order_by(SupplierInvoice.created_at)
    )).scalars().all())
    invoices = [row for row in invoices if _within(row.invoice_date or row.created_at, start, end)]

    matched = 0
    issue_counts: dict[str, int] = {}
    measured = 0
    voided = 0
    billed_early = 0
    unchecked = 0
    for invoice in invoices:
        if invoice.status == "void":
            # A voided invoice is normally not a supplier failure: cancelling a wrong invoice and
            # reissuing it is the behaviour we want. But one that was *mismatched when it arrived* was
            # a real error, and voiding it must not erase that: bill wrong, get it voided, reissue, and
            # the metric would never see it.
            voided += 1
            if invoice.first_match_status == "mismatch":
                measured += 1
                # The first run's issue list is not stored, only its outcome, and match_result holds
                # the latest run: claiming a specific code here would be claiming something the data
                # does not hold. "Mismatched when it arrived" is what is known.
                codes = {"VOIDED_AFTER_MISMATCH"}
                for code in codes:
                    issue_counts[code] = issue_counts.get(code, 0) + 1
            continue
        result = invoice.match_result or {}
        # The first match, not the latest run: approval re-runs the match, and a "billing before
        # anything was received" error is exactly what a later clean run would hide.
        status = invoice.first_match_status or result.get("status")
        if status == "incomplete":
            # "Incomplete" means nothing had been confirmed received when the invoice arrived. The
            # normal order of events is goods, invoice, then the requester's confirmation days later,
            # so the missing receipt on its own is not the supplier's fault. But the match may already
            # have found real errors that do not depend on a receipt — a price variance, a currency or
            # total mismatch — and dropping the whole invoice would make "bill early and bill wrong"
            # the cheapest move. Only the receipt-dependent codes are set aside.
            receipt_dependent = {"NO_CONFIRMED_RECEIPT", "QTY_EXCEEDS_RECEIPT"}
            codes = {issue.get("code") for issue in result.get("issues") or []
                     if issue.get("code")} - receipt_dependent
            if not codes:
                billed_early += 1
                continue
            measured += 1
            for code in codes:
                issue_counts[code] = issue_counts.get(code, 0) + 1
            continue
        if status not in {MATCHED, "mismatch"}:
            unchecked += 1  # never checked: not evidence either way
            continue
        measured += 1
        if status == MATCHED:
            matched += 1
            continue
        codes = {issue.get("code") for issue in result.get("issues") or [] if issue.get("code")}
        if not codes:
            codes = {"INCOMPLETE" if status == "incomplete" else "UNSPECIFIED"}
        for code in codes:
            issue_counts[code] = issue_counts.get(code, 0) + 1

    score = float(Decimal(matched) / Decimal(measured) * 100) if measured else None
    return {
        "score": round(score, 2) if score is not None else None,
        "invoices_measured": measured,
        "invoices_matched": matched,
        "invoices_unchecked": unchecked,
        "invoices_voided": voided,
        "invoices_billed_before_confirmation": billed_early,
        "issue_counts": issue_counts,
    }


async def _measured_orders(session: AsyncSession, tenant_id: str, supplier_id: str,
                           start: datetime, end: datetime) -> int:
    """Orders in the window that could be measured for OTIF: promised, not cancelled."""
    # The same membership rule the scorecard's OTIF uses: promised inside the window, or completed
    # inside it. Without the lower bound, three orders promised two years ago and never delivered would
    # clear the live floor while the scorecard for the same window withheld — one supplier, one day,
    # two answers.
    promised = list((await session.execute(
        select(PurchaseOrder.id).where(
            PurchaseOrder.tenant_id == tenant_id,
            PurchaseOrder.supplier_id == supplier_id,
            PurchaseOrder.status != "cancelled",
            PurchaseOrder.promised_at.is_not(None),
            PurchaseOrder.promised_at >= start,
            PurchaseOrder.promised_at <= end,
        )
    )).all())
    completed = {row.po_id for row in await _receipts(session, tenant_id, supplier_id, start, end)}
    return len({row[0] for row in promised} | completed)


# ------------------------------------------------------------------ the scorecard
async def scorecard(session: AsyncSession, tenant: Tenant, supplier: Supplier, *,
                    period_start: datetime | None = None,
                    period_end: datetime | None = None) -> dict:
    """The three measured metrics plus the composite, for one supplier over one period."""
    cfg = config(tenant)
    end = period_end or datetime.now(UTC)
    start = period_start or (end - timedelta(days=cfg.report_window_days))
    if start > end:
        start, end = end, start

    quality = await quality_metrics(session, tenant.id, supplier.id, start, end)
    otif = await otif_metrics(session, tenant.id, supplier.id, start, end,
                              grace_days=cfg.on_time_grace_days)
    accuracy = await invoice_accuracy_metrics(session, tenant.id, supplier.id, start, end)
    metrics = {"quality": quality, "otif": otif, "invoice_accuracy": accuracy}

    weighted = Decimal("0")
    total_weight = Decimal("0")
    for name in COMPONENTS:
        value = metrics[name]["score"]
        if value is None:
            continue
        weight = Decimal(str(cfg.weights[name]))
        weighted += Decimal(str(value)) * weight
        total_weight += weight
    provisional = float((weighted / total_weight).quantize(Decimal("0.01"))) if total_weight > 0 else None

    # A number is only presented when the period supports it. One receipt of one unit, or one order,
    # used to read as a confident 100; a new supplier is exactly the supplier with one receipt, so that
    # was not an edge case but the common one. Below the floor the score is null and the counts are the
    # answer.
    orders_measured = metrics["otif"]["orders_measured"]
    receipts = metrics["quality"]["receipts"]
    invoices = metrics["invoice_accuracy"]["invoices_measured"]
    enough = receipts >= cfg.min_receipts and orders_measured >= cfg.min_orders
    composite = provisional if enough else None

    days = max(1, round((end - start).total_seconds() / 86400))
    sentence = (f"Based on {orders_measured} order(s), {receipts} receipt(s) and {invoices} invoice(s) "
                f"over {days} days.")
    gaps: list[str] = []
    if metrics["otif"]["orders_without_promised_date"]:
        gaps.append(f"{metrics['otif']['orders_without_promised_date']} order(s) in the period have no "
                    "promised date, so on-time delivery is not measured for them")
    if metrics["quality"]["receipts"] and metrics["quality"]["delivered_qty"] in {"0", "0.0000"}:
        gaps.append("no delivered quantity is recorded, so quality has no denominator")
    if not enough:
        gaps.append(f"not enough evidence to score: at least {cfg.min_orders} measured orders and "
                    f"{cfg.min_receipts} receipts are required")
    if gaps:
        sentence = sentence + " " + "; ".join(gaps).capitalize() + "."

    evidence = {
        "period_days": days,
        "orders_measured": orders_measured,
        "orders_in_period": metrics["otif"]["orders_in_period"],
        "orders_without_promised_date": metrics["otif"]["orders_without_promised_date"],
        "receipts": receipts,
        "invoices_measured": invoices,
        "meets_floor": enough,
        "min_orders": cfg.min_orders,
        "min_receipts": cfg.min_receipts,
        "sentence": sentence,
        "gaps": gaps,
    }

    return {
        "supplier_id": supplier.id,
        "supplier_name": supplier.name,
        "period": {"start": start.isoformat(), "end": end.isoformat()},
        "metrics": metrics,
        "score": composite,
        "score_withheld": provisional is not None and not enough,
        "weights": {name: cfg.weights[name] for name in COMPONENTS},
        "weights_applied": {
            name: (cfg.weights[name] if metrics[name]["score"] is not None else None) for name in COMPONENTS
        },
        "evidence": evidence,
        "on_time_grace_days": cfg.on_time_grace_days,
        "definitions": definitions(),
        "quality_in_force": quality_view(supplier),
    }


def quality_view(supplier: Supplier) -> dict:
    """Which quality number is in force, and why."""
    derived = float(supplier.rating_quality_derived) if supplier.rating_quality_derived is not None else None
    override = float(supplier.rating_quality_override) if supplier.rating_quality_override is not None else None
    return {
        "derived": derived,
        "override": override,
        "override_by": supplier.rating_quality_override_by,
        "override_reason": supplier.rating_quality_override_reason or "",
        "override_at": supplier.rating_quality_override_at.isoformat() if supplier.rating_quality_override_at else None,
        "effective": effective_quality(supplier),
        "source": "override" if override is not None else ("receipts" if derived is not None else "manual"),
    }


def effective_quality(supplier: Supplier) -> float:
    """The quality number everything else reads: override, else measured, else the legacy field."""
    if supplier.rating_quality_override is not None:
        return float(supplier.rating_quality_override)
    if supplier.rating_quality_derived is not None:
        return float(supplier.rating_quality_derived)
    return float(supplier.rating_quality or 0)


# ------------------------------------------------------------------ persisting what happened
async def recompute_quality(session: AsyncSession, tenant: Tenant, supplier: Supplier, *,
                            reason: str, actor_id: str | None = None, actor_label: str = "",
                            actor_type: str = "system", entity_id: str | None = None,
                            period_start: datetime | None = None,
                            period_end: datetime | None = None) -> dict:
    """Recompute the live quality rating from receipts and fold it into the supplier's score.

    Runs automatically when a receipt is confirmed or rejected. The manual override, when one is in
    force, is never overwritten: it is reported alongside the measured value instead.
    """
    cfg = config(tenant)
    end = period_end or datetime.now(UTC)
    start = period_start or (end - timedelta(days=cfg.live_window_days))
    quality = await quality_metrics(session, tenant.id, supplier.id, start, end)
    before = quality_view(supplier)

    # The same floor the scorecard applies, applied here too: the live rating feeds the supplier card,
    # the list sort and agent ranking, so a single accepted delivery must not become a confident 100
    # on those surfaces while the scorecard politely withholds it.
    measured_orders = await _measured_orders(session, tenant.id, supplier.id, start, end)
    below_floor = quality["receipts"] < cfg.min_receipts or measured_orders < cfg.min_orders
    if quality["score"] is not None and not below_floor:
        supplier.rating_quality_derived = Decimal(str(quality["score"]))
        if supplier.rating_quality_override is None:
            supplier.rating_quality = Decimal(str(quality["score"]))
    supplier.performance_updated_at = datetime.now(UTC)
    if supplier.rating_quality_override is None:
        from app.services.suppliers import recompute_score

        supplier.overall_score = recompute_score(supplier)
    session.add(SupplierRatingHistory(
        tenant_id=tenant.id, supplier_id=supplier.id, price=supplier.rating_price,
        lead_time=supplier.rating_lead_time, quality=supplier.rating_quality,
        responsiveness=supplier.rating_responsiveness, overall=supplier.overall_score,
        source="receipt_outcome",
    ))
    await session.flush()
    after = quality_view(supplier)
    await audit(session, tenant_id=tenant.id, action="supplier.performance.recomputed",
                actor_type=actor_type, actor_id=actor_id, actor_label=actor_label,
                entity_type="supplier", entity_id=supplier.id,
                before={"quality": before}, after={"quality": after, "reason": reason,
                                                   "below_floor": below_floor,
                                                   "measured_orders": measured_orders,
                                                   "period": {"start": start.isoformat(), "end": end.isoformat()},
                                                   "receipts": quality["receipts"],
                                                   "delivered_qty": quality["delivered_qty"],
                                                   "accepted_qty": quality["accepted_qty"]})
    return {"quality": quality, "quality_in_force": after}


async def record_review(session: AsyncSession, tenant: Tenant, supplier: Supplier, *,
                        period_start: datetime, period_end: datetime, decision: str,
                        notes: str, reviewer_id: str | None, reviewer_label: str = "") -> dict:
    """Store a periodic review with the arithmetic the reviewer saw, and apply its quality figure.

    The review is the period judgement; the stored snapshot is what makes the judgement auditable
    later, when the receipts behind it have been superseded by newer ones.
    """
    if decision not in DECISIONS:
        return {"ok": False, "error": f"decision must be one of {', '.join(DECISIONS)}."}
    if period_start > period_end:
        return {"ok": False, "error": "The review period starts after it ends."}
    existing = (await session.execute(
        select(SupplierPerformanceReview).where(
            SupplierPerformanceReview.tenant_id == tenant.id,
            SupplierPerformanceReview.supplier_id == supplier.id,
            SupplierPerformanceReview.period_start == period_start,
            SupplierPerformanceReview.period_end == period_end,
        )
    )).scalar_one_or_none()
    if existing is not None:
        return {"ok": False, "error": ("This supplier already has a review for that period."),
                "review_id": existing.id}

    card = await scorecard(session, tenant, supplier, period_start=period_start, period_end=period_end)
    if all(card["metrics"][name]["score"] is None for name in COMPONENTS):
        # A verdict over a period with nothing in it is a judgement about nothing, and it would be the
        # cheapest way to bury a bad quarter. Refused rather than recorded as advisory.
        return {"ok": False, "error": ("This period holds no evidence to review: no measured order, "
                                       "receipt or invoice falls inside it.")}
    # A period with evidence that is merely below the scoring floor is reviewable: the reviewer sees the
    # counts, the score stays null, and the review records what was there. Calling that "no evidence"
    # would be false about our own data and would lock a small supplier out of ever being reviewed.
    review = SupplierPerformanceReview(
        tenant_id=tenant.id, supplier_id=supplier.id, period_start=period_start, period_end=period_end,
        decision=decision, score=(Decimal(str(card["score"])) if card["score"] is not None else None),
        metrics=card["metrics"], reviewer_id=reviewer_id, reviewer_label=reviewer_label[:160],
        notes=notes[:2000], created_by=reviewer_id,
    )
    session.add(review)
    await session.flush()

    # The review records the period's figure; it does not replace the live measured rating. Overwriting
    # it made a review a weaker gate than the override it bypassed: no reason required, no attribution,
    # overlapping periods allowed, and the evidence it displaced no longer visible. Applying a period
    # figure to the live rating goes through the override, which needs a name and a reason.
    await audit(session, tenant_id=tenant.id, action="supplier.review.recorded", actor_id=reviewer_id,
                actor_label=reviewer_label, entity_type="supplier", entity_id=supplier.id,
                after={"review_id": review.id, "decision": decision, "score": card["score"],
                       "period": card["period"], "notes": notes[:500]})
    return {"ok": True, "review": review_view(review), "scorecard": card,
            "quality_in_force": quality_view(supplier)}


def review_view(review: SupplierPerformanceReview) -> dict:
    return {
        "id": review.id, "supplier_id": review.supplier_id, "decision": review.decision,
        "score": float(review.score) if review.score is not None else None,
        "period": {"start": review.period_start.isoformat(), "end": review.period_end.isoformat()},
        "metrics": review.metrics or {}, "reviewer_id": review.reviewer_id,
        "reviewer_label": review.reviewer_label, "notes": review.notes,
        "created_at": review.created_at.isoformat() if review.created_at else None,
    }


async def set_quality_override(session: AsyncSession, tenant: Tenant, supplier: Supplier, *,
                               value: float, reason: str, actor_id: str | None,
                               actor_label: str = "") -> dict:
    """Put a named human's judgement in front of the measured number, with their reason on record."""
    if not 0 <= value <= 100:
        return {"ok": False, "error": "A quality override must be between 0 and 100."}
    if len(reason.strip()) < 8:
        return {"ok": False, "error": "An override needs a reason (at least 8 characters) so the next buyer can judge it."}
    before = quality_view(supplier)
    if supplier.rating_quality_override is None:
        supplier.rating_quality_before_override = supplier.rating_quality
    supplier.rating_quality_override = Decimal(str(round(value, 2)))
    supplier.rating_quality_override_by = actor_id
    supplier.rating_quality_override_reason = reason.strip()[:1000]
    supplier.rating_quality_override_at = datetime.now(UTC)
    supplier.rating_quality = supplier.rating_quality_override
    from app.services.suppliers import recompute_score

    supplier.overall_score = recompute_score(supplier)
    session.add(SupplierRatingHistory(
        tenant_id=tenant.id, supplier_id=supplier.id, price=supplier.rating_price,
        lead_time=supplier.rating_lead_time, quality=supplier.rating_quality,
        responsiveness=supplier.rating_responsiveness, overall=supplier.overall_score,
        source="manual_override",
    ))
    await session.flush()
    await audit(session, tenant_id=tenant.id, action="supplier.quality.overridden", actor_id=actor_id,
                actor_label=actor_label, entity_type="supplier", entity_id=supplier.id,
                before={"quality": before}, after={"quality": quality_view(supplier),
                                                   "reason": supplier.rating_quality_override_reason})
    return {"ok": True, "quality_in_force": quality_view(supplier)}


async def clear_quality_override(session: AsyncSession, tenant: Tenant, supplier: Supplier, *,
                                 reason: str, actor_id: str | None, actor_label: str = "") -> dict:
    """Drop the override and go back to what the receipts say."""
    before = quality_view(supplier)
    if supplier.rating_quality_override is None:
        return {"ok": False, "error": "This supplier has no quality override to clear."}
    supplier.rating_quality_override = None
    supplier.rating_quality_override_by = None
    supplier.rating_quality_override_reason = ""
    supplier.rating_quality_override_at = None
    if supplier.rating_quality_derived is not None:
        supplier.rating_quality = supplier.rating_quality_derived
    elif supplier.rating_quality_before_override is not None:
        # The value that was in force when the override was set, stored at that moment. Reading it back
        # out of the rating history would pick up a row written *while the override was in force*, which
        # is how the overridden number could be laundered back in as a "manual" rating.
        supplier.rating_quality = supplier.rating_quality_before_override
    else:
        supplier.rating_quality = Decimal("0")
    supplier.rating_quality_before_override = None
    from app.services.suppliers import recompute_score

    supplier.overall_score = recompute_score(supplier)
    await session.flush()
    await audit(session, tenant_id=tenant.id, action="supplier.quality.override_cleared",
                actor_id=actor_id, actor_label=actor_label, entity_type="supplier",
                entity_id=supplier.id, before={"quality": before},
                after={"quality": quality_view(supplier), "reason": reason[:500]})
    return {"ok": True, "quality_in_force": quality_view(supplier)}


async def reviews_for(session: AsyncSession, tenant_id: str, supplier_id: str,
                      limit: int = 50) -> list[SupplierPerformanceReview]:
    return list((await session.execute(
        select(SupplierPerformanceReview).where(
            SupplierPerformanceReview.tenant_id == tenant_id,
            SupplierPerformanceReview.supplier_id == supplier_id,
        ).order_by(SupplierPerformanceReview.period_end.desc()).limit(limit)
    )).scalars().all())
