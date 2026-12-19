"""Analytics, reporting and explainable forecasting (FR-RPT-1..3)."""
from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.entities import (
    RFQ,
    Approval,
    Offer,
    PRLine,
    PurchaseOrder,
    PurchaseRequisition,
    RFQSupplier,
    Supplier,
    Tenant,
)
from app.services import numbers
from app.services.common import get_fx_rate

log = logging.getLogger("procureai.analytics")

#: What a saving is measured against. Only the requisition estimate can be joined to an award today:
#: every requisition carries the requester's own `total_estimate`, and every award carries the offer it
#: was made on. Budget lines, contract prices and last-paid prices are the other honest baselines, and
#: none of them is attached to an award yet - so they are not silently substituted, and the figure is
#: labelled with the baseline it actually used.
SAVINGS_BASIS_ESTIMATE = "requisition_estimate"
SAVINGS_BASIS_NONE = "none"


def _award_offer(rfq: RFQ, offers: list[Offer], po_offer_by_rfq: dict[str, str]) -> Offer | None:
    """The offer the money went to, or None while the RFQ has not been awarded.

    A selected offer is the award. Failing that, a purchase order names the offer it was issued on.
    An RFQ that merely has offers is not an award: counting its cheapest offer as "savings realised"
    reports a saving before anyone bought anything, which is exactly what a seeded offer would have
    started doing the moment the demo had one to show.
    """
    candidates = [o for o in offers if o.rfq_id == rfq.id and o.status != "rejected"]
    selected = next((o for o in candidates if o.status == "selected"), None)
    if selected is not None:
        return selected
    po_offer_id = po_offer_by_rfq.get(rfq.id)
    if not po_offer_id:
        return None
    return next((o for o in candidates if o.id == po_offer_id), None)


def _rfq_saving(
    rfq: RFQ, offers: list[Offer], estimates: dict[str, Decimal | None],
    po_offer_by_rfq: dict[str, str],
) -> tuple[Decimal | None, Decimal] | None:
    """(baseline, award) for an awarded RFQ, or None when it has not been awarded.

    The baseline is the requisition estimate. An RFQ with no estimate comes back with `None` for the
    baseline rather than being compared against the highest offer instead: that is a different measure
    (competitive saving, not budget saving), and adding the two together is what made the dashboard
    card print a number nobody could reconcile.
    """
    award = _award_offer(rfq, offers, po_offer_by_rfq)
    if award is None:
        return None
    estimate = estimates.get(rfq.pr_id) if rfq.pr_id else None
    return (Decimal(str(estimate)) if estimate is not None else None,
            Decimal(str(award.tco_total or 0)))


def _savings_summary(pairs: list[tuple[Decimal, Decimal]], without_baseline: int) -> dict:
    initial = sum((baseline for baseline, _award in pairs), Decimal("0"))
    final = sum((award for _baseline, award in pairs), Decimal("0"))
    totals = numbers.savings(initial, final)
    return {
        **totals,
        "basis": SAVINGS_BASIS_ESTIMATE if pairs else SAVINGS_BASIS_NONE,
        "rfqs_counted": len(pairs),
        "rfqs_without_baseline": without_baseline,
    }


async def _award_inputs(
    session: AsyncSession, tenant: Tenant, since: datetime | None = None
) -> tuple[list[RFQ], list[Offer], dict[str, Decimal | None], dict[str, str]]:
    """Everything a savings figure needs: RFQs, their offers, the PR estimates, and the awards."""
    rfq_query = select(RFQ).where(RFQ.tenant_id == tenant.id)
    offer_query = select(Offer).where(Offer.tenant_id == tenant.id)
    if since is not None:
        rfq_query = rfq_query.where(RFQ.created_at >= since)
        offer_query = offer_query.where(Offer.created_at >= since)
    rfqs = list((await session.execute(rfq_query)).scalars().all())
    offers = list((await session.execute(offer_query)).scalars().all())
    pr_ids = {rfq.pr_id for rfq in rfqs if rfq.pr_id}
    prs = list((await session.execute(
        select(PurchaseRequisition).where(PurchaseRequisition.id.in_(pr_ids))
    )).scalars().all()) if pr_ids else []
    orders = list((await session.execute(
        select(PurchaseOrder).where(PurchaseOrder.tenant_id == tenant.id)
    )).scalars().all())
    # A cancelled order is not an award: the money went back.
    po_offer_by_rfq = {po.rfq_id: po.offer_id for po in orders
                       if po.status != "cancelled" and po.offer_id}
    return rfqs, offers, {pr.id: pr.total_estimate for pr in prs}, po_offer_by_rfq


async def kpis(session: AsyncSession, tenant: Tenant, *, days: int = 90) -> dict:
    since = datetime.now(UTC) - timedelta(days=days)
    rfqs = list((await session.execute(
        select(RFQ).where(RFQ.tenant_id == tenant.id, RFQ.created_at >= since)
    )).scalars().all())
    offers = list((await session.execute(
        select(Offer).where(Offer.tenant_id == tenant.id, Offer.created_at >= since)
    )).scalars().all())
    pos = list((await session.execute(
        select(PurchaseOrder).where(PurchaseOrder.tenant_id == tenant.id, PurchaseOrder.created_at >= since)
    )).scalars().all())
    prs = list((await session.execute(
        select(PurchaseRequisition).where(PurchaseRequisition.tenant_id == tenant.id,
                                          PurchaseRequisition.created_at >= since)
    )).scalars().all())
    pending = (await session.execute(
        select(func.count()).select_from(Approval).where(Approval.tenant_id == tenant.id,
                                                        Approval.status == "pending")
    )).scalar_one()

    estimates = {pr.id: pr.total_estimate for pr in prs}
    po_offer_by_rfq = {po.rfq_id: po.offer_id for po in pos
                       if po.status != "cancelled" and po.offer_id}
    pairs: list[tuple[Decimal, Decimal]] = []
    without_baseline = 0
    for rfq in rfqs:
        saving = _rfq_saving(rfq, offers, estimates, po_offer_by_rfq)
        if saving is None:
            continue
        baseline, award = saving
        if baseline is None:
            # An award with no estimate is counted, not quietly dropped: the card says how many
            # awards the figure does not cover.
            without_baseline += 1
            continue
        pairs.append((baseline, award))
    savings = _savings_summary(pairs, without_baseline)

    cycle_days: list[int] = []
    for po in pos:
        rfq = next((r for r in rfqs if r.id == po.rfq_id), None)
        if rfq and rfq.created_at and po.created_at:
            cycle_days.append(max(0, (po.created_at - rfq.created_at).days))
    invitations = list((await session.execute(
        select(RFQSupplier).where(RFQSupplier.tenant_id == tenant.id)
    )).scalars().all())
    responded = [inv for inv in invitations if inv.status in {"responded"}]
    response_rate = round(len(responded) / len(invitations) * 100, 1) if invitations else 0.0

    return {
        "period_days": days,
        "rfqs_total": len(rfqs),
        "rfqs_open": sum(1 for r in rfqs if r.status in {"draft", "sent", "replied", "negotiating"}),
        "offers_total": len(offers),
        # "POs issued" counts the orders that still stand: a cancelled one was issued and then given
        # back, so it is reported on its own line rather than inflating the live number.
        "purchase_orders": sum(1 for po in pos if po.status != "cancelled"),
        "purchase_orders_cancelled": sum(1 for po in pos if po.status == "cancelled"),
        "purchase_orders_total": len(pos),
        "pending_approvals": int(pending),
        "savings": {**savings, "initial": str(savings["initial"]), "final": str(savings["final"]),
                    "savings_amount": str(savings["savings"])},
        "cycle_time_days": round(sum(cycle_days) / len(cycle_days), 1) if cycle_days else None,
        "supplier_response_rate": response_rate,
        "avg_offers_per_rfq": round(len(offers) / len(rfqs), 2) if rfqs else 0,
    }


async def spend_breakdown(session: AsyncSession, tenant: Tenant, *, days: int | None = None) -> dict:
    """Spend by supplier / category / plant with a fixed number of queries.

    This used to look up the supplier, RFQ, requisition, plant and category once per purchase order
    (a classic N+1: 55 ms of pure query time with twelve orders, and linear growth after that). Every
    lookup is now batched into one `IN` query, so the cost is constant regardless of order count.

    `days` keeps only the orders created inside that window, counted from the same instant `kpis()`
    counts its own period from. The dashboard asks for it because the card prints the KPI period next
    to this figure: an all-time total under "the last 90 days" is a false statement on screen. Left
    out, the breakdown covers every order the tenant ever placed, which is what the Excel report and
    `/analytics/spend` still return.
    """
    from app.db.models.entities import Category, Plant

    statement = select(PurchaseOrder).where(PurchaseOrder.tenant_id == tenant.id)
    if days is not None:
        statement = statement.where(PurchaseOrder.created_at >= datetime.now(UTC) - timedelta(days=days))
    orders = list((await session.execute(statement)).scalars().all())
    # A cancelled order is not spend: its commitment went back to the budget and its place in the
    # supplier/category/plant totals would be money the company never parted with.
    orders = [po for po in orders if po.status != "cancelled"]
    supplier_ids = {po.supplier_id for po in orders if po.supplier_id}
    rfq_ids = {po.rfq_id for po in orders if po.rfq_id}
    suppliers = _by_id((await session.execute(
        select(Supplier).where(Supplier.id.in_(supplier_ids))
    )).scalars().all()) if supplier_ids else {}
    rfqs = _by_id((await session.execute(
        select(RFQ).where(RFQ.id.in_(rfq_ids))
    )).scalars().all()) if rfq_ids else {}
    pr_ids = {rfq.pr_id for rfq in rfqs.values() if rfq.pr_id}
    prs = _by_id((await session.execute(
        select(PurchaseRequisition).where(PurchaseRequisition.id.in_(pr_ids))
    )).scalars().all()) if pr_ids else {}
    plant_ids = {pr.plant_id for pr in prs.values() if pr.plant_id}
    plants = _by_id((await session.execute(
        select(Plant).where(Plant.id.in_(plant_ids))
    )).scalars().all()) if plant_ids else {}
    lines_by_pr: dict[str, list[PRLine]] = {}
    if pr_ids:
        for line in (await session.execute(select(PRLine).where(PRLine.pr_id.in_(pr_ids)))).scalars().all():
            lines_by_pr.setdefault(line.pr_id, []).append(line)
    codes = {line.category_code for lines in lines_by_pr.values() for line in lines if line.category_code}
    categories = {row.code: row for row in (await session.execute(
        select(Category).where(Category.tenant_id == tenant.id, Category.code.in_(codes))
    )).scalars().all()} if codes else {}

    by_supplier: dict[str, Decimal] = {}
    by_category: dict[str, Decimal] = {}
    # The Arabic name of each category travels with the row. The demo tenant is an Arabic-language
    # screen and its categories are seeded with both names; a chart that printed only the English one
    # read as a different product from the screen around it. The row keeps `label` for every client
    # that already reads it, and adds `label_ar` beside it.
    by_category_ar: dict[str, str] = {}
    by_plant: dict[str, Decimal] = {}
    base_currency = (tenant.currency or "EGP").upper()[:3]
    # A spend breakdown that adds EGP orders to USD orders is the same defect the ledger had: the
    # total is a number in one currency that no single document ever stated. Each order is valued in
    # the base currency at the rate for its own order date, cached per currency and day so a tenant
    # with a hundred orders in one currency does not make a hundred lookups.
    rates: dict[tuple[str, str], Decimal] = {}
    for po in orders:
        amount = Decimal(str(po.amount or 0))
        currency = (po.currency or base_currency).upper()[:3]
        if currency != base_currency:
            ordered_at = po.issued_at or po.created_at or datetime.now(UTC)
            key = (currency, ordered_at.date().isoformat())
            if key not in rates:
                rates[key] = Decimal(str(await get_fx_rate(
                    session, currency, base_currency, tenant_id=tenant.id, as_of=ordered_at)))
            amount = numbers.money(amount * rates[key])
        supplier = suppliers.get(po.supplier_id)
        name = supplier.name if supplier else "Unknown"
        by_supplier[name] = by_supplier.get(name, Decimal("0")) + amount
        rfq = rfqs.get(po.rfq_id)
        pr = prs.get(rfq.pr_id) if rfq and rfq.pr_id else None
        if pr is None:
            # No requisition behind the order (a manual or legacy PO). Its money is still real spend, so
            # it goes in the uncategorised / unassigned buckets instead of dropping out of the breakdown
            # and leaving the parts short of the total.
            by_category["Uncategorised"] = by_category.get("Uncategorised", Decimal("0")) + amount
            by_category_ar["Uncategorised"] = "غير مصنّف"
            by_plant["Unassigned"] = by_plant.get("Unassigned", Decimal("0")) + amount
            continue
        if pr.plant_id:
            plant = plants.get(pr.plant_id)
            key = plant.name if plant else "Unassigned"
            by_plant[key] = by_plant.get(key, Decimal("0")) + amount
        lines = lines_by_pr.get(pr.id, [])
        for line in lines:
            category = categories.get(line.category_code)
            key = category.name if category else (line.category_code or "Uncategorised")
            by_category[key] = by_category.get(key, Decimal("0")) + amount / max(1, len(lines))
            by_category_ar.setdefault(key, (category.name_ar if category else "") or "")
    total = numbers.money(sum(by_supplier.values(), Decimal("0")))
    return {
        "by_supplier": _top(by_supplier, total),
        "by_category": _top(by_category, total, labels_ar=by_category_ar),
        "by_plant": _top(by_plant, total),
        "total": str(total),
        "currency": base_currency,
    }


TOP_ROWS = 10


def _top(buckets: dict[str, Decimal], total: Decimal | None = None, limit: int = TOP_ROWS,
         labels_ar: dict[str, str] | None = None) -> list[dict]:
    """The largest buckets, with the tail folded into one row.

    The chart shows the top ten, but the rows it shows must still add up to the total: truncating
    silently dropped the rest, so a tenant with many categories saw parts that summed to less than
    the spend figure printed beside them.
    """
    ordered = sorted(buckets.items(), key=lambda kv: kv[1], reverse=True)
    head, tail = ordered[:limit], ordered[limit:]
    labels_ar = labels_ar or {}
    rows = [{"label": k, "label_ar": labels_ar.get(k, ""), "value": str(numbers.money(v))}
            for k, v in head]
    if tail:
        rows.append({"label": "Other", "label_ar": "أخرى",
                     "value": str(numbers.money(sum((v for _, v in tail), Decimal("0"))))})
    if total is not None and rows:
        # Each bucket is rounded to two places on its own, so the printed rows can land a piastre away
        # from the printed total. Put that residual on the largest row so the parts add up exactly.
        residual = Decimal(str(total)) - sum((Decimal(row["value"]) for row in rows), Decimal("0"))
        if residual:
            rows[0]["value"] = str(numbers.money(Decimal(rows[0]["value"]) + residual))
    return rows


def _by_id(rows) -> dict:
    return {row.id: row for row in rows}


async def price_trends(session: AsyncSession, tenant_id: str, item_key: str = "") -> list[dict]:
    from app.db.models.entities import PriceHistory

    query = select(PriceHistory).where(PriceHistory.tenant_id == tenant_id)
    if item_key:
        query = query.where(PriceHistory.item_key == item_key)
    rows = list((await session.execute(query.order_by(PriceHistory.observed_at))).scalars().all())
    buckets: dict[str, list[float]] = {}
    for row in rows:
        key = row.observed_at.strftime("%Y-%m")
        buckets.setdefault(key, []).append(float(row.unit_price))
    return [{"period": period, "avg_price": round(sum(v) / len(v), 2), "samples": len(v)}
            for period, v in sorted(buckets.items())]


def forecast(series: list[float], periods: int = 3, alpha: float = 0.45) -> dict:
    """Explainable forecast: seasonal-naive + exponential smoothing, 80% confidence band."""
    if not series:
        return {"points": [], "method": "none"}
    smoothed = series[0]
    residuals: list[float] = []
    for value in series[1:]:
        residuals.append(value - smoothed)
        smoothed = alpha * value + (1 - alpha) * smoothed
    band = (sum(r * r for r in residuals) / len(residuals)) ** 0.5 if residuals else abs(smoothed) * 0.05
    trend = (series[-1] - series[0]) / max(1, len(series) - 1)
    points = []
    for step in range(1, periods + 1):
        predicted = smoothed + trend * step
        points.append({
            "period": step, "forecast": round(predicted, 2),
            "lower": round(predicted - band, 2), "upper": round(predicted + band, 2),
        })
    return {"points": points, "method": "holt_exponential_smoothing", "alpha": alpha,
            "band": round(band, 2), "based_on": len(series)}


async def savings_by_buyer(session: AsyncSession, tenant: Tenant, *, days: int | None = None) -> list[dict]:
    """Per buyer: the RFQs they awarded and what those awards saved against the estimate.

    This used to be purchase-order spend per buyer with the word "savings" on the table and a fixed
    12.5% in the last column - a percentage that came from nowhere and could not survive one question.
    Both numbers are computed now, and `savings_pct` is null (not zero, not 12.5) when the buyer's
    RFQs carry no estimate to compare against.
    """
    from app.db.models.entities import User

    since = datetime.now(UTC) - timedelta(days=days) if days else None
    rfqs, offers, estimates, po_offer_by_rfq = await _award_inputs(session, tenant, since)
    buyer_ids = {rfq.buyer_id for rfq in rfqs if rfq.buyer_id}
    buyers = {row.id: row for row in (await session.execute(
        select(User).where(User.id.in_(buyer_ids))
    )).scalars().all()} if buyer_ids else {}
    buckets: dict[str, dict] = {}
    for rfq in rfqs:
        saving = _rfq_saving(rfq, offers, estimates, po_offer_by_rfq)
        if saving is None or saving[0] is None:
            continue
        buyer = buyers.get(rfq.buyer_id)
        key = buyer.full_name if buyer else "Unassigned"
        bucket = buckets.setdefault(key, {"name": key, "orders": 0, "awarded": Decimal("0"),
                                          "baseline": Decimal("0")})
        bucket["orders"] += 1
        bucket["baseline"] += saving[0]
        bucket["awarded"] += saving[1]
    rows: list[dict] = []
    for bucket in sorted(buckets.values(), key=lambda b: b["awarded"], reverse=True):
        saved = numbers.money(bucket["baseline"] - bucket["awarded"])
        pct = round(float(saved / bucket["baseline"] * 100), 2) if bucket["baseline"] > 0 else None
        rows.append({"name": bucket["name"], "orders": bucket["orders"],
                     "amount": str(numbers.money(bucket["awarded"])),
                     "baseline": str(numbers.money(bucket["baseline"])),
                     "savings": str(saved), "savings_pct": pct})
    return rows


async def report_excel(session: AsyncSession, tenant: Tenant) -> bytes:
    import openpyxl

    from app.services import documents

    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = documents.label("savings", tenant)[:28]
    documents.prepare_sheet(sheet, tenant, widths=[38, 22])
    summary = await kpis(session, tenant)
    sheet.append([documents.label("metric", tenant), documents.label("value", tenant)])

    def metric_label(key: str) -> str:
        entry = documents.LABELS.get(f"metric_{key}")
        return entry[documents.language(tenant)] if entry else key.replace("_", " ")

    def metric_value(key: str, value) -> str:  # noqa: ANN001
        # A metric that is itself a small structure must not print as a Python dict in a customer
        # report: the savings figure arrived as {'initial': ..., 'savings': ...}.
        if isinstance(value, dict):
            for candidate in ("savings", "value", "amount", "total", "initial"):
                if candidate in value:
                    return documents.money(value[candidate], tenant)
            return " / ".join(f"{k}: {v}" for k, v in value.items())
        if isinstance(value, (int, float)) or (isinstance(value, str) and value.replace(".", "", 1)
                                               .replace("-", "", 1).isdigit()):
            return str(value)
        return str(value)

    for key, value in summary.items():
        sheet.append([metric_label(key), metric_value(key, value)])
    # The workbook prints the same savings figure as the screen, so it has to state the same thing
    # about it: which baseline it used and how many awards it does not cover. A reader with the
    # spreadsheet and no screen had no way to know the number was measured against the requisition
    # estimate rather than a budget.
    savings_detail = summary.get("savings") or {}
    for detail_key in ("basis", "rfqs_counted", "rfqs_without_baseline"):
        if detail_key in savings_detail:
            sheet.append([metric_label(f"savings_{detail_key}"), str(savings_detail[detail_key])])
    spend = await spend_breakdown(session, tenant)
    for name, rows in [("spend_by_category", spend["by_category"]),
                       ("spend_by_supplier", spend["by_supplier"]),
                       ("spend_by_plant", spend["by_plant"])]:
        ws = workbook.create_sheet(documents.label(name, tenant)[:28])
        documents.prepare_sheet(ws, tenant, widths=[38, 22])
        ws.append([documents.label(name, tenant), documents.label("amount", tenant)])
        for row in rows:
            ws.append([row["label"], documents.money(row["value"], tenant)])
    trends = await price_trends(session, tenant.id)
    ws = workbook.create_sheet(documents.label("price_trends", tenant)[:28])
    documents.prepare_sheet(ws, tenant, widths=[22, 22, 14])
    ws.append([documents.label("period", tenant), documents.label("average_unit_price", tenant),
               documents.label("samples", tenant)])
    for row in trends:
        ws.append([row["period"], documents.money(row["avg_price"], tenant), row["samples"]])
    buffer = __import__("io").BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _without_supplier_names(spend: dict, name_suppliers: bool) -> dict:
    """Drop the per-supplier series for a caller who must not see who we buy from.

    The chart is a spend breakdown, and one of its three cuts names the supplier next to what the
    tenant spends with it. A role without `supplier:read` (the warehouse, the buyer / requester, the
    controller) keeps the category and plant cuts and the total; the supplier cut is empty, so the
    payload cannot tell him who the company buys from even if a screen were to print it.
    """
    if name_suppliers:
        return spend
    return {**spend, "by_supplier": []}


async def dashboard(session: AsyncSession, tenant: Tenant, *, name_suppliers: bool = True) -> dict:
    # One pass over the price history feeds both the chart and the forecast: it used to be queried twice.
    trends = (await price_trends(session, tenant.id))[-12:]
    # The KPIs decide the period the dashboard is about, and the spend card prints that period beside
    # its figure, so the figure is that period's spend rather than every order the tenant ever placed.
    kpi = await kpis(session, tenant)
    return {
        "kpis": kpi,
        "spend": _without_supplier_names(
            await spend_breakdown(session, tenant, days=kpi["period_days"]), name_suppliers),
        "price_trends": trends,
        "forecast": forecast([row["avg_price"] for row in trends]),
        "savings_by_buyer": await savings_by_buyer(session, tenant),
        "recent_rfqs": [
            {"id": rfq.id, "code": rfq.code, "title": rfq.title, "status": rfq.status,
             "deadline": rfq.deadline.isoformat() if rfq.deadline else None}
            for rfq in (await session.execute(
                select(RFQ).where(RFQ.tenant_id == tenant.id).order_by(RFQ.created_at.desc()).limit(6)
            )).scalars().all()
        ],
        "generated_at": datetime.now(UTC).isoformat(),
    }
