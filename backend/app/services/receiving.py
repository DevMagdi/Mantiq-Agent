"""Goods receipt and delivery tracking after the award (FR-PO-4, AC-PO-2).

Two human gates protect the physical side of a purchase:

1. the warehouse records what actually arrived (``create_receipt``);
2. the requesting team confirms it matches the original need (``confirm_receipt``).

Only a *confirmed* receipt counts towards the three-way match, so a warehouse clerk can never
unlock an invoice on their own. Nothing in this module is reachable from an agent tool.
"""
from __future__ import annotations

import logging
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models.entities import (
    RFQ,
    GoodsReceipt,
    PurchaseOrder,
    PurchaseRequisition,
    Supplier,
    Tenant,
    User,
)
from app.services import numbers, p2p
from app.services.audit import audit
from app.services.common import lock_for_update, next_code, notify, notify_role

log = logging.getLogger("procureai.receiving")

# PO lifecycle: issued -> in_transit -> partially_received -> received -> confirmed -> closed
PO_STATUSES = ("issued", "in_transit", "partially_received", "received", "confirmed", "closed",
               "cancelled")
# A receipt only counts once the requesting team signed off on it.
MATCHABLE_RECEIPT_STATUSES = ("confirmed",)
EPOCH = Decimal("0.000001")


def po_lines(po: PurchaseOrder) -> list[dict]:
    """PO lines normalised with a stable 1-based ``line_no`` (the join key for receipts/invoices)."""
    return [
        {**line, "line_no": index + 1, "quantity": numbers.parse_decimal(line.get("quantity")),
         "unit_price": numbers.parse_decimal(line.get("unit_price"))}
        for index, line in enumerate(po.lines or [])
    ]


async def _confirmed_receipts(session: AsyncSession, tenant_id: str, po_id: str,
                              statuses: tuple[str, ...] = MATCHABLE_RECEIPT_STATUSES) -> list[GoodsReceipt]:
    rows = list((await session.execute(
        select(GoodsReceipt).where(GoodsReceipt.tenant_id == tenant_id, GoodsReceipt.po_id == po_id,
                                   GoodsReceipt.status.in_(statuses))
        .order_by(GoodsReceipt.created_at)
    )).scalars().all())
    return rows


async def received_totals(session: AsyncSession, tenant_id: str, po_id: str, *,
                          statuses: tuple[str, ...] = MATCHABLE_RECEIPT_STATUSES) -> dict[int, Decimal]:
    """Accepted quantity per PO line from receipts in ``statuses``."""
    totals: dict[int, Decimal] = {}
    for receipt in await _confirmed_receipts(session, tenant_id, po_id, statuses):
        for line in receipt.lines or []:
            line_no = int(line.get("line_no") or 0)
            accepted = numbers.parse_decimal(line.get("accepted_qty")) or Decimal("0")
            totals[line_no] = totals.get(line_no, Decimal("0")) + accepted
    return totals


async def mark_in_transit(session: AsyncSession, tenant: Tenant, po: PurchaseOrder, *,
                          actor_id: str | None, carrier: str = "", expected_at: datetime | None = None) -> dict:
    """Buyer records that the supplier dispatched the goods (still not a receipt)."""
    if po.status not in {"issued", "partially_received"}:
        return {"ok": False, "error": f"A purchase order in status '{po.status}' cannot be marked in transit."}
    any_receipt = (await session.execute(
        select(GoodsReceipt.id).where(GoodsReceipt.tenant_id == tenant.id, GoodsReceipt.po_id == po.id)
        .limit(1)
    )).scalar_one_or_none()
    if expected_at is not None and any_receipt is not None:
        # Goods have physically arrived, so a fresh ETA would move the promise after the lateness is
        # known. The audit row is the defence for the one legitimate case (a first ETA recorded before
        # anything moved), and the docs say so.
        return {"ok": False, "error": ("Goods have already been booked against this order, so its "
                                        "delivery promise cannot be moved. Record the balance's expected "
                                        "date as a note instead.")}
    po.status = "in_transit" if po.status == "issued" else po.status
    if expected_at is not None and po.promised_at is None:
        # The ETA the buyer was given when the supplier shipped is the promise OTIF is measured
        # against. Only recorded when no earlier promise exists: the offer's lead time is the
        # commitment the order was placed on, and a later ETA does not rewrite it.
        po.promised_at = expected_at
        po.promised_source = "dispatch_eta"
        await audit(session, tenant_id=tenant.id, action="po.promise.recorded", actor_id=actor_id,
                    entity_type="purchase_order", entity_id=po.id,
                    after={"code": po.code, "promised_at": expected_at.isoformat(),
                           "source": "dispatch_eta", "carrier": carrier[:120]})
    await session.flush()
    await notify(session, tenant_id=tenant.id, user_id=po.created_by, kind="po_in_transit",
                 title=f"PO {po.code} is in transit" + (f" via {carrier}" if carrier else ""),
                 title_ar=f"أمر الشراء {po.code} في الطريق" + (f" عبر {carrier}" if carrier else ""),
                 body=(f"Expected {expected_at.date().isoformat()}" if expected_at else "No ETA given."),
                 link=f"/purchase-orders/{po.id}")
    await p2p.touch(session, tenant.id, po, actor_id=actor_id, source="po_in_transit")
    return {"ok": True, "status": po.status, "carrier": carrier,
            "expected_at": expected_at.isoformat() if expected_at else None}


RECEIPT_LINE_FIELDS = frozenset({
    "line_no", "received_qty", "accepted_qty", "rejected_qty", "description", "uom", "condition",
    "note",
})


def _validate_lines(ordered: list[dict], lines: list[dict],
                    already_received: dict[int, Decimal] | None = None) -> tuple[list[dict], list[dict]]:
    """Normalise submitted receipt lines and collect blocking/notice issues.

    `already_received` is the accepted quantity booked by earlier receipts (whatever their
    confirmation state), so the *cumulative* quantity is what gets compared with the order. Checking
    each receipt in isolation lets two "small" deliveries add up to more than was ordered — a silent
    over-delivery that the three-way match would happily pay for.
    """
    prior = already_received or {}
    by_line = {row["line_no"]: row for row in ordered}
    cleaned: list[dict] = []
    issues: list[dict] = []
    seen: set[int] = set()
    for raw in lines:
        # A misspelt or wrong field name must never be silently ignored: `quantity` instead of
        # `received_qty` used to book a receipt of zero while the caller saw a success.
        unknown = sorted(set(raw) - RECEIPT_LINE_FIELDS)
        if unknown:
            issues.append({"code": "UNKNOWN_FIELD", "line_no": int(raw.get("line_no") or 0),
                           "message": (f"Unknown field(s) {', '.join(unknown)} on a receipt line. "
                                       "Use received_qty (what arrived), accepted_qty and rejected_qty.")})
            continue
        line_no = int(raw.get("line_no") or 0)
        if line_no not in by_line:
            issues.append({"code": "UNKNOWN_LINE", "line_no": line_no,
                           "message": f"Line {line_no} is not part of this purchase order."})
            continue
        if line_no in seen:
            issues.append({"code": "DUPLICATE_LINE", "line_no": line_no,
                           "message": f"Line {line_no} appears twice in the same receipt."})
            continue
        seen.add(line_no)
        ordered_row = by_line[line_no]
        # "abc" used to parse to nothing, book as zero and come back as "received nothing" - a true
        # sentence about the wrong thing, on the one field the clerk has to fix.
        raw_received = raw.get("received_qty")
        if raw_received is not None and str(raw_received).strip() != "" \
                and numbers.parse_decimal(raw_received) is None:
            issues.append({"code": "QUANTITY_NOT_A_NUMBER", "line_no": line_no,
                           "message": (f"Line {line_no}: '{raw_received}' is not a number. Enter the "
                                       "quantity in digits.")})
            continue
        received = numbers.parse_decimal(raw.get("received_qty")) or Decimal("0")
        rejected = numbers.parse_decimal(raw.get("rejected_qty")) or Decimal("0")
        accepted = numbers.parse_decimal(raw.get("accepted_qty"))
        if accepted is None:
            accepted = received - rejected
        if received < 0 or rejected < 0 or accepted < 0:
            issues.append({"code": "NEGATIVE_QUANTITY", "line_no": line_no,
                           "message": f"Line {line_no} has a negative quantity."})
            continue
        # A delivery of nothing is not a delivery. It used to be booked: a zero line created a
        # goods-receipt number, moved the order to partially received and put a confirmation request
        # in the buyer's inbox for goods that never arrived.
        if received == 0 and accepted == 0 and rejected == 0:
            issues.append({"code": "ZERO_QUANTITY", "line_no": line_no,
                           "message": (f"Line {line_no} received nothing: enter the quantity that "
                                       "actually arrived.")})
            continue
        if accepted + rejected > received + EPOCH:
            issues.append({"code": "QUANTITY_OVERFLOW", "line_no": line_no,
                           "message": f"Line {line_no}: accepted + rejected exceeds the received quantity."})
            continue
        booked = prior.get(line_no, Decimal("0"))
        remaining = ordered_row["quantity"] - booked
        if accepted > remaining + EPOCH:
            issues.append({"code": "OVER_RECEIPT", "line_no": line_no,
                           # Quantities, not money: no thousands separators and no forced four
                           # decimals, so the three numbers in one sentence read the same way.
                           "message": (f"Line {line_no}: accepted {numbers.plain(accepted)} exceeds the "
                                       f"{numbers.plain(max(remaining, Decimal('0')))} still outstanding "
                                       f"on an order of {numbers.plain(ordered_row['quantity'])} "
                                       f"({numbers.plain(booked)} already received)."),
                           # The screen writes this sentence in Arabic; the numbers travel
                           # separately so it never has to parse them back out of English prose.
                           "params": {"accepted": numbers.plain(accepted),
                                      "remaining": numbers.plain(max(remaining, Decimal("0"))),
                                      "ordered": numbers.plain(ordered_row["quantity"]),
                                      "booked": numbers.plain(booked)}})
            continue
        cleaned.append({
            "line_no": line_no,
            "description": raw.get("description") or ordered_row.get("description", ""),
            "uom": raw.get("uom") or ordered_row.get("uom", ""),
            "ordered_qty": str(ordered_row["quantity"]),
            "received_qty": str(received),
            "accepted_qty": str(accepted),
            "rejected_qty": str(rejected),
            "condition": str(raw.get("condition") or "ok")[:24],
            "note": str(raw.get("note") or "")[:500],
        })
    if not cleaned:
        issues.append({"code": "NO_LINES", "line_no": 0, "message": "A goods receipt needs at least one line."})
    return cleaned, issues


async def create_receipt(session: AsyncSession, tenant: Tenant, po: PurchaseOrder, *, lines: list[dict],
                         received_by: str | None, delivery_note_ref: str = "", carrier: str = "",
                         warehouse: str = "", notes: str = "",
                         received_at: datetime | None = None) -> dict:
    """Warehouse records the physical delivery. Over-receipt is rejected, short delivery is not."""
    # Serialize concurrent receipts for this order: the cumulative-quantity check below is a
    # read-modify-write on the order's delivered total.
    locked = await lock_for_update(session, PurchaseOrder, po.id, tenant_id=tenant.id)
    if locked is not None:
        po = locked
    if po.status == "closed":
        return {"ok": False, "error": "This purchase order is closed and cannot receive more goods."}
    if po.status == "cancelled":
        # Goods arriving after the order was cancelled are not a delivery of this order: they are a
        # return waiting to happen, and booking them here would consume budget the cancellation just
        # gave back.
        return {"ok": False, "error": ("This purchase order was cancelled and cannot receive goods. "
                                        "Record what arrived as a return against the supplier instead.")}
    ordered = po_lines(po)
    if not ordered:
        return {"ok": False, "error": "This purchase order has no lines to receive."}
    # One delivery note is one delivery. The same note submitted twice - a double submit, a retry
    # after a timeout, a second tab - booked the goods twice and produced two receipt numbers for a
    # single truck, which the three-way match would then pay for.
    note_ref = (delivery_note_ref or "").strip()
    if note_ref:
        repeat = (await session.execute(
            select(GoodsReceipt).where(
                GoodsReceipt.tenant_id == tenant.id,
                GoodsReceipt.po_id == po.id,
                func.lower(func.trim(GoodsReceipt.delivery_note_ref)) == note_ref.lower(),
                GoodsReceipt.status.in_(("received", "confirmed")),
            ).limit(1)
        )).scalars().first()
        if repeat is not None:
            return {"ok": False, "error": (f"Delivery note {note_ref} is already recorded on this "
                                           f"order as {repeat.code}."),
                    "issues": [{"code": "DUPLICATE_DELIVERY_NOTE", "line_no": 0,
                                "message": (f"Delivery note {note_ref} is already recorded on this "
                                            f"order as {repeat.code}."),
                                "params": {"delivery_note_ref": note_ref, "receipt_code": repeat.code}}]}
    # Count everything already booked against the order, including receipts still awaiting the
    # requester's confirmation: an unconfirmed delivery has physically happened.
    already = await received_totals(session, tenant.id, po.id, statuses=("received", "confirmed"))
    cleaned, issues = _validate_lines(ordered, lines, already_received=already)
    blocking = [issue for issue in issues if issue["code"] != "SHORT_DELIVERY"]
    if blocking:
        return {"ok": False, "error": blocking[0]["message"], "issues": blocking}
    if po.status == "issued":
        # Goods cannot arrive before the supplier was told to ship, but a clerk should not be
        # blocked by a missing bookkeeping step: record it and let the timeline show the order.
        po.status = "in_transit"

    receipt = GoodsReceipt(
        tenant_id=tenant.id, code=await next_code(session, GoodsReceipt, tenant.id, "GR"),
        po_id=po.id, supplier_id=po.supplier_id, delivery_note_ref=delivery_note_ref[:80],
        carrier=carrier[:120], warehouse=warehouse[:120], status="received",
        received_by=received_by, received_at=received_at or datetime.now(UTC),
        lines=cleaned, notes=notes[:2000], created_by=received_by,
    )
    session.add(receipt)
    await session.flush()
    receipt.discrepancy = await discrepancy_summary(session, tenant.id, po, receipt)
    await session.flush()

    po.status = await recompute_po_status(session, tenant.id, po)
    supplier = (await session.execute(select(Supplier).where(Supplier.id == po.supplier_id))).scalar_one_or_none()
    await notify_role(session, tenant_id=tenant.id, role_code="buyer", kind="goods_receipt_pending",
                      title=f"Goods received for {po.code} - confirmation needed",
                      title_ar=f"تم استلام بضاعة لأمر الشراء {po.code} - مطلوب التأكيد",
                      body=f"Warehouse recorded {receipt.code}. Confirm the items match the request.",
                      link=f"/purchase-orders/{po.id}", severity="warning")
    await p2p.touch(session, tenant.id, po, actor_id=received_by, source="goods_receipt")
    await _consume_budget(session, tenant, po, receipt, received_by)
    log.info("goods receipt %s recorded for PO %s", receipt.code, po.code)
    return {"ok": True, "receipt_id": receipt.id, "code": receipt.code, "status": receipt.status,
            "po_status": po.status, "supplier": supplier.name if supplier else "",
            "discrepancy": receipt.discrepancy, "issues": issues}


async def _consume_budget(session: AsyncSession, tenant: Tenant, po: PurchaseOrder,
                          receipt: GoodsReceipt, received_by: str | None) -> None:
    """Received goods convert that part of the commitment into actual spend.

    Silent when the order's requisition is not coded to a budget. The invoice does not consume a
    second time: the goods arriving is the moment the money is spent, and invoicing settles the same
    amount. A price variance between the order and the invoice is a separate concern.
    """
    from app.services import budget as budget_service

    if not po.rfq_id:
        return
    rfq_row = (await session.execute(select(RFQ).where(RFQ.id == po.rfq_id))).scalar_one_or_none()
    if not rfq_row or not rfq_row.pr_id:
        return
    pr = (await session.execute(
        select(PurchaseRequisition).where(PurchaseRequisition.id == rfq_row.pr_id))).scalar_one_or_none()
    if not pr:
        return
    budget = await budget_service.resolve_for(session, tenant, cost_center_id=pr.cost_center_id,
                                              category_code=pr.category_code)
    if not budget:
        return
    # Value the delivery at the order's own prices: accepted quantity per line, times the price the
    # order was placed at (a receipt carries quantities, not money).
    prices = {row["line_no"]: numbers.parse_decimal(row.get("unit_price")) or Decimal("0")
              for row in po_lines(po)}
    received_value = numbers.money(sum(
        ((numbers.parse_decimal(line.get("accepted_qty")) or Decimal("0"))
         * prices.get(int(line.get("line_no") or 0), Decimal("0"))
         for line in (receipt.lines or [])), Decimal("0")
    ))
    if received_value <= 0:
        return
    try:
        await budget_service.consume(session, tenant, budget, amount=received_value,
                                     currency=po.currency, ref_type="receipt", ref_id=receipt.id,
                                     actor_type="user", actor_id=received_by,
                                     reason=f"receipt {receipt.code} for {po.code}")
    except budget_service.BudgetError as exc:
        # Never lose the delivery because the budget does not reconcile: the receipt stands, the
        # mismatch is logged for a human.
        log.warning("budget consumption skipped for receipt %s: %s", receipt.code, exc)


async def discrepancy_summary(session: AsyncSession, tenant_id: str, po: PurchaseOrder,
                              receipt: GoodsReceipt | None = None) -> dict:
    """Ordered vs received vs still outstanding, at PO level and per line."""
    ordered = po_lines(po)
    statuses = ("received", "confirmed")
    totals = await received_totals(session, tenant_id, po.id, statuses=statuses)
    confirmed = await received_totals(session, tenant_id, po.id)
    rows = []
    outstanding_lines = 0
    for line in ordered:
        received = totals.get(line["line_no"], Decimal("0"))
        outstanding = max(Decimal("0"), line["quantity"] - received)
        if outstanding > EPOCH:
            outstanding_lines += 1
        rows.append({
            "line_no": line["line_no"], "description": line.get("description", ""),
            "uom": line.get("uom", ""), "ordered_qty": str(line["quantity"]),
            "received_qty": str(numbers.money(received)), "confirmed_qty": str(numbers.money(
                confirmed.get(line["line_no"], Decimal("0")))),
            "outstanding_qty": str(numbers.money(outstanding)),
            "status": "outstanding" if outstanding > EPOCH else "complete",
        })
    short = [row for row in rows if row["status"] == "outstanding"]
    return {
        "lines": rows,
        "ordered_total": str(numbers.money(sum((row["quantity"] for row in ordered), Decimal("0")))),
        "received_total": str(numbers.money(sum(totals.values(), Decimal("0")))),
        "outstanding_lines": outstanding_lines,
        "short_delivery": bool(short),
        "receipt_code": receipt.code if receipt else "",
    }


def _checks_complete(checks: dict) -> bool:
    required = ("quantity_ok", "quality_ok", "spec_ok")
    return all(bool(checks.get(key)) for key in required)


async def confirm_receipt(session: AsyncSession, tenant: Tenant, receipt: GoodsReceipt, *,
                          confirmed_by: str | None, checks: dict, comment: str = "",
                          decision: str = "confirm") -> dict:
    """The requesting team accepts or rejects what the warehouse recorded."""
    if receipt.status != "received":
        return {"ok": False, "error": f"Receipt {receipt.code} is already {receipt.status}."}
    po = (await session.execute(
        select(PurchaseOrder).where(PurchaseOrder.id == receipt.po_id, PurchaseOrder.tenant_id == tenant.id)
    )).scalar_one_or_none()
    if not po:
        return {"ok": False, "error": "Purchase order not found for this receipt."}
    if decision not in {"confirm", "reject"}:
        return {"ok": False, "error": "decision must be 'confirm' or 'reject'."}
    if decision == "reject" and not comment.strip():
        return {"ok": False, "error": "A rejection needs a reason so purchasing can chase the supplier."}

    receipt.confirmation_checks = {key: bool(checks.get(key)) for key in
                                   ("quantity_ok", "quality_ok", "spec_ok", "documents_ok")}
    receipt.confirmation_comment = comment.strip()[:2000]
    receipt.confirmed_by = confirmed_by
    receipt.confirmed_at = datetime.now(UTC)
    if decision == "confirm":
        if not _checks_complete(receipt.confirmation_checks):
            return {"ok": False, "error": "Quantity, quality and specification checks must all pass."}
        receipt.status = "confirmed"
    else:
        receipt.status = "rejected"

    po.status = await recompute_po_status(session, tenant.id, po)
    await session.flush()
    href = f"/purchase-orders/{po.id}"
    if decision == "confirm":
        await notify(session, tenant_id=tenant.id, user_id=po.created_by, kind="goods_receipt_confirmed",
                     title=f"{receipt.code} confirmed by the requester",
                     title_ar=f"تم تأكيد استلام {receipt.code} من طالب الشراء",
                     body=comment[:300] or "Items match the original request.", link=href)
    else:
        await notify(session, tenant_id=tenant.id, user_id=po.created_by, kind="goods_receipt_rejected",
                     title=f"{receipt.code} rejected by the requester",
                     title_ar=f"تم رفض استلام {receipt.code} من طالب الشراء",
                     body=comment[:300], link=href, severity="warning")
    if decision == "confirm" and settings.accounting_enabled:
        # The auditor's package is assembled automatically the moment the need is confirmed: the
        # evidence is complete at that point, and nothing in the bundle is created by a model.
        #
        # With accounting switched off the package is deliberately *not* assembled: its purpose is to
        # gate the invoice into accounting, and both the review route and the journal it lists would
        # be 404 — a bundle nobody can review, and a PO parked at "ready for audit" forever.
        from app.services import audit_package  # local import: audit_package imports this module

        try:
            package = await audit_package.assemble(session, tenant, po, generated_by=confirmed_by)
            actor = await session.get(User, confirmed_by) if confirmed_by else None
            await audit(session, tenant_id=tenant.id, action="audit_package.assembled",
                        actor_id=confirmed_by, actor_label=actor.email if actor else "requester",
                        entity_type="purchase_order", entity_id=po.id,
                        after={"code": package.code, "components": len(package.components or []),
                               "manifest": package.manifest_hash, "automatic": True})
        except Exception:  # noqa: BLE001 - a package failure must never undo a physical confirmation
            log.exception("could not assemble the audit package for %s", po.code)
    if decision == "reject":
        # Refused at inspection: the delivery consumed budget when it arrived, so that spend has to
        # come back. Without this a rejected delivery holds money against the budget for ever.
        from app.services import budget as budget_service

        pr = None
        if po.rfq_id:
            rfq_row = (await session.execute(
                select(RFQ).where(RFQ.id == po.rfq_id))).scalar_one_or_none()
            if rfq_row and rfq_row.pr_id:
                pr = (await session.execute(
                    select(PurchaseRequisition).where(
                        PurchaseRequisition.id == rfq_row.pr_id))).scalar_one_or_none()
        if pr is not None:
            reversed_ = await budget_service.reverse_document_consumption(
                session, tenant, cost_center_id=pr.cost_center_id, category_code=pr.category_code,
                ref_type="receipt", ref_id=receipt.id, actor_id=confirmed_by,
                reason=f"receipt {receipt.code} rejected at inspection",
            )
            if reversed_.get("budget_id"):
                await audit(session, tenant_id=tenant.id, action="budget.reversed_on_reject",
                            actor_id=confirmed_by, entity_type="budget",
                            entity_id=reversed_["budget_id"],
                            after={"receipt_id": receipt.id, "po_id": po.id,
                                   "reversal": reversed_})
    await p2p.touch(session, tenant.id, po, actor_id=confirmed_by, source="requester_confirmation")
    await _refresh_supplier_quality(session, tenant, po, receipt, actor_id=confirmed_by,
                                    actor_label="requester" if confirmed_by else "")
    return {"ok": True, "receipt_id": receipt.id, "status": receipt.status, "po_status": po.status}


async def _refresh_supplier_quality(session: AsyncSession, tenant: Tenant, po: PurchaseOrder,
                                    receipt: GoodsReceipt, *, actor_id: str | None,
                                    actor_label: str) -> None:
    """Move the supplier's measured quality the moment a delivery is accepted or refused.

    This is the closed loop: the requester's inspection decision is the evidence, and the score a
    buyer reads on the supplier is derived from it instead of from a field nobody updates. A failure
    here must never undo the physical confirmation, so it is logged and the receipt stands.
    """
    from app.services import supplier_performance

    supplier = (await session.execute(
        select(Supplier).where(Supplier.id == po.supplier_id, Supplier.tenant_id == tenant.id)
    )).scalar_one_or_none()
    if supplier is None:
        return
    try:
        await supplier_performance.recompute_quality(
            session, tenant, supplier, reason=f"receipt {receipt.code} {receipt.status}",
            actor_id=actor_id, actor_label=actor_label, actor_type="user", entity_id=receipt.id,
        )
    except Exception:  # noqa: BLE001 - a derived metric must never lose a confirmed delivery
        log.exception("could not recompute supplier quality after %s", receipt.code)


async def recompute_po_status(session: AsyncSession, tenant_id: str, po: PurchaseOrder) -> str:
    """Derive the PO delivery status from confirmed/unconfirmed receipts, never from a manual flag."""
    if po.status in {"closed", "cancelled"}:
        # Terminal outcomes stay terminal: a cancellation is not undone by a receipt arriving or a
        # requester signing one off afterwards.
        return po.status
    ordered = po_lines(po)
    if not ordered:
        return po.status
    any_receipt = await received_totals(session, tenant_id, po.id, statuses=("received", "confirmed"))
    confirmed = await received_totals(session, tenant_id, po.id)
    if not any_receipt:
        return "in_transit" if po.status == "in_transit" else ("issued" if po.status == "issued" else po.status)
    fully_accepted = all(confirmed.get(line["line_no"], Decimal("0")) >= line["quantity"] - EPOCH
                         for line in ordered)
    fully_received = all(any_receipt.get(line["line_no"], Decimal("0")) >= line["quantity"] - EPOCH
                         for line in ordered)
    if fully_accepted:
        return "confirmed"
    if fully_received:
        return "received"
    return "partially_received"


async def close_po(session: AsyncSession, tenant: Tenant, po: PurchaseOrder, *, actor_id: str | None,
                   reason: str = "") -> dict:
    """Close a purchase order, give back what it still holds, and say what was not delivered.

    Closing does not require a full receipt: demanding one would push people to book goods that never
    arrived just to close an order. Instead the unspent remainder goes back to the budget and the
    shortfall is recorded with both numbers, so a closed order shows "closed with 300 unspent because
    the supplier delivered short" rather than just "closed".
    """
    from app.services import budget as budget_service

    if po.status == "closed":
        return {"ok": False, "error": "This purchase order is already closed."}
    if po.status not in {"issued", "in_transit", "received", "partially_received", "confirmed"}:
        return {"ok": False, "error": (f"A purchase order cannot be closed from status {po.status}.")}

    # Value what actually arrived at the order's own prices; the difference is the shortfall.
    prices = {row["line_no"]: numbers.parse_decimal(row.get("unit_price")) or Decimal("0")
              for row in po_lines(po)}
    received = await received_totals(session, tenant.id, po.id)
    received_value = numbers.money(sum(
        ((received.get(line_no, Decimal("0")) or Decimal("0")) * price
         for line_no, price in prices.items()), Decimal("0")))
    ordered_value = numbers.money(po.amount)
    shortfall = numbers.money(max(ordered_value - received_value, Decimal("0")))

    po.status = "closed"
    po.closed_at = datetime.now(UTC)
    await session.flush()
    await audit(session, tenant_id=tenant.id, action="po.closed", actor_id=actor_id,
                entity_type="purchase_order", entity_id=po.id,
                after={"code": po.code, "ordered_value": str(ordered_value),
                       "received_value": str(received_value), "shortfall": str(shortfall),
                       "reason": reason[:200]})
    if shortfall > 0:
        # Its own event: the money came back, and this is why.
        await audit(session, tenant_id=tenant.id, action="po.closed_with_shortfall", actor_id=actor_id,
                    entity_type="purchase_order", entity_id=po.id,
                    after={"code": po.code, "ordered_value": str(ordered_value),
                           "received_value": str(received_value), "shortfall": str(shortfall),
                           "reason": reason[:200]})

    # Whatever the order still holds goes back to the budget, and nothing more.
    released: dict = {"released": False}
    if po.rfq_id:
        rfq_row = (await session.execute(select(RFQ).where(RFQ.id == po.rfq_id))).scalar_one_or_none()
        pr = None
        if rfq_row and rfq_row.pr_id:
            pr = (await session.execute(
                select(PurchaseRequisition).where(
                    PurchaseRequisition.id == rfq_row.pr_id))).scalar_one_or_none()
        if pr is not None:
            released = await budget_service.release_document(
                session, tenant, cost_center_id=pr.cost_center_id, category_code=pr.category_code,
                ref_type="purchase_order", ref_id=po.id, actor_id=actor_id,
                reason=f"closed with {shortfall} {po.currency} unspent")
            if released.get("budget_id"):
                await audit(session, tenant_id=tenant.id, action="budget.released_on_close",
                            actor_id=actor_id, entity_type="budget", entity_id=released["budget_id"],
                            after={"po_id": po.id, "shortfall": str(shortfall), "release": released})

    body = (f"Closed with {shortfall} {po.currency} unspent: ordered {ordered_value}, "
            f"received {received_value}." if shortfall > 0 else "Delivery fully confirmed.")
    await notify(session, tenant_id=tenant.id, user_id=po.created_by, kind="po_closed",
                 title=f"PO {po.code} closed", title_ar=f"تم إغلاق أمر الشراء {po.code}",
                 body=(reason[:300] or body), link=f"/purchase-orders/{po.id}")
    await p2p.touch(session, tenant.id, po, actor_id=actor_id, source="po_closed")
    return {"ok": True, "status": po.status, "closed_at": po.closed_at.isoformat(),
            "ordered_value": str(ordered_value), "received_value": str(received_value),
            "shortfall": str(shortfall), "released": released.get("amount", "0")}


async def list_receipts(session: AsyncSession, tenant_id: str, po_id: str) -> list[GoodsReceipt]:
    return list((await session.execute(
        select(GoodsReceipt).where(GoodsReceipt.tenant_id == tenant_id, GoodsReceipt.po_id == po_id)
        .order_by(GoodsReceipt.created_at.desc())
    )).scalars().all())


def receipt_view(receipt: GoodsReceipt) -> dict:
    return {
        "id": receipt.id, "code": receipt.code, "po_id": receipt.po_id, "supplier_id": receipt.supplier_id,
        "status": receipt.status, "delivery_note_ref": receipt.delivery_note_ref,
        "carrier": receipt.carrier, "warehouse": receipt.warehouse, "lines": receipt.lines or [],
        "discrepancy": receipt.discrepancy or {}, "notes": receipt.notes,
        "received_by": receipt.received_by, "received_at": receipt.received_at,
        "confirmed_by": receipt.confirmed_by, "confirmed_at": receipt.confirmed_at,
        "confirmation_checks": receipt.confirmation_checks or {},
        "confirmation_comment": receipt.confirmation_comment,
    }


def receipt_document(tenant, receipt, po, supplier=None) -> bytes:
    """The goods receipt as a document, in the tenant's language."""
    from app.services import documents

    def L(key: str) -> str:
        return documents.label(key, tenant)

    meta = [(L("receipt_number"), receipt.code), (L("po_number"), po.code),
            # The name follows the document's language, the way the purchase order already does it: an
            # English document must not carry the supplier's name in a script its reader may not read.
            (L("supplier_label"), (getattr(supplier, "name_ar", None) if documents.is_rtl(tenant)
                                   else None) or getattr(supplier, "name", "")),
            (L("received_at"), documents.date(getattr(receipt, "received_at", None), tenant)),
            (L("delivery_note"), getattr(receipt, "delivery_note_ref", "") or ""),
            (L("warehouse"), getattr(receipt, "warehouse", "") or ""),
            (L("status"), documents.status_text(getattr(receipt, "status", ""), tenant))]
    rows = [[line.get("description", ""), str(line.get("received_qty", "")),
             str(line.get("accepted_qty", "")), str(line.get("rejected_qty", "")), line.get("uom", "")]
            for line in (receipt.lines or [])]
    return documents.render_table_pdf(
        tenant=tenant, title_key="goods_receipt", code=receipt.code, meta=meta,
        columns=[L("description"), L("quantity"), L("accepted"), L("rejected"), L("uom")],
        rows=rows, total=None, notes=[L("receipt_note")])
