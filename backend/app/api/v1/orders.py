"""Post-award endpoints: purchase orders, goods receipts, invoices, 3-way match and the ledger.

Everything here is human-driven. The agent has no tool that touches these routes, and the
invoice → payment path always requires an explicit approval call by a named user.
"""
from __future__ import annotations

import logging
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import func, select

from app.api.deps import Context, require, tenant_row
from app.api.v1.pagination import Page, paged
from app.core.errors import Conflict, Forbidden, ValidationFailed
from app.db.models.entities import (
    RFQ,
    GoodsReceipt,
    PurchaseOrder,
    Supplier,
    SupplierInvoice,
)
from app.services import invoicing, numbers, po_cancel, po_send, receiving
from app.services.audit import audit
from app.services.po import export_to_erp, po_excel, po_pdf

log = logging.getLogger("procureai.api.orders")
router = APIRouter(tags=["orders"])

PO_STATUS_LABELS = {
    "issued": ("Issued", "صادر"),
    "in_transit": ("In transit", "في الطريق"),
    "partially_received": ("Partially received", "مستلم جزئياً"),
    "received": ("Received by warehouse", "تم استلام المخزن"),
    "confirmed": ("Confirmed by requester", "مؤكد من الطالب"),
    "closed": ("Closed", "مغلق"),
    # A second terminal outcome, not a step on the delivery axis: the order can be cancelled from any
    # status, and `cancelled_from_status` says which one it came from.
    "cancelled": ("Cancelled", "ملغى"),
}


async def _tenant_po(ctx: Context, po_id: str) -> PurchaseOrder:
    return await tenant_row(ctx.session, PurchaseOrder, po_id, tenant_id=ctx.tenant_id,
                            message="Purchase order not found.")


async def _tenant_invoice(ctx: Context, invoice_id: str) -> SupplierInvoice:
    return await tenant_row(ctx.session, SupplierInvoice, invoice_id, tenant_id=ctx.tenant_id,
                            message="Invoice not found.")


async def _tenant_receipt(ctx: Context, receipt_id: str) -> GoodsReceipt:
    return await tenant_row(ctx.session, GoodsReceipt, receipt_id, tenant_id=ctx.tenant_id,
                            message="Goods receipt not found.")


def _line_view(line: dict, *, money: bool = True) -> dict:
    """PO lines as decimal strings so the JSON contract stays exact (API.md §Conventions).

    ``money=False`` for a caller without ``po:amounts`` (the warehouse, the requester): the line
    keeps its quantity and its description, and carries no price at all. Null rather than absent, so
    the shape of the payload does not change under a role. The permission is its own, not
    ``cost:read``: that one belongs to the accounting module and is stripped from every caller when
    the module is off, which hid the figures from the manager and the approvers too.
    """
    return {
        "line_no": line["line_no"], "description": line.get("description", ""),
        "uom": line.get("uom", ""), "quantity": numbers.plain(line["quantity"]),
        "unit_price": str(numbers.money(line["unit_price"])) if money else None,
        "line_total": str(numbers.money((line["quantity"] or 0) * (line["unit_price"] or 0))) if money else None,
        "rfq_line_id": line.get("rfq_line_id"),
    }


def _po_summary(po: PurchaseOrder, *, money: bool = True) -> dict:
    label_en, label_ar = PO_STATUS_LABELS.get(po.status, (po.status, po.status))
    return {
        "id": po.id, "code": po.code, "rfq_id": po.rfq_id, "supplier_id": po.supplier_id,
        "amount": str(po.amount) if money else None, "currency": po.currency, "status": po.status,
        "status_label": label_en, "status_label_ar": label_ar,
        "issued_at": po.issued_at, "closed_at": po.closed_at, "erp_status": po.erp_status,
        "lines": len(po.lines or []),
        # The cancellation is part of the order's identity once it happened, so a list row carries it
        # too: a screen that shows only "cancelled" and not why is a screen people phone each other
        # about.
        "cancelled_at": po.cancelled_at, "cancelled_by": po.cancelled_by,
        "cancelled_from_status": po.cancelled_from_status or "",
        "cancel_reason": po.cancel_reason or "",
        "cancellation": po.cancellation or {},
    }


async def _timeline(ctx: Context, po: PurchaseOrder, receipts: list[GoodsReceipt],
                    invoices: list[SupplierInvoice]) -> list[dict]:
    """Ordered, bilingual audit of the delivery: what happened, when and by whom."""
    events: list[dict] = [{
        "kind": "issued", "at": po.issued_at, "actor": po.created_by,
        "label_en": "Purchase order issued", "label_ar": "تم إصدار أمر الشراء",
        "status": "issued", "done": True,
    }]
    for receipt in receipts:
        events.append({
            "kind": "received", "at": receipt.received_at, "actor": receipt.received_by,
            "label_en": f"Goods receipt {receipt.code} recorded at the warehouse",
            "label_ar": f"تم تسجيل استلام {receipt.code} بالمخزن",
            "status": receipt.status, "done": True, "ref": receipt.id,
        })
        if receipt.confirmed_at:
            events.append({
                "kind": "confirmed" if receipt.status == "confirmed" else "rejected",
                "at": receipt.confirmed_at, "actor": receipt.confirmed_by,
                "label_en": ("Requester confirmed the delivery" if receipt.status == "confirmed"
                             else "Requester rejected the delivery"),
                "label_ar": ("أكد طالب الشراء الاستلام" if receipt.status == "confirmed"
                             else "رفض طالب الشراء الاستلام"),
                "status": receipt.status, "done": True, "ref": receipt.id,
            })
    for invoice in invoices:
        events.append({
            "kind": "invoice", "at": invoice.created_at, "actor": invoice.created_by,
            "label_en": f"Invoice {invoice.number} recorded ({invoice.status})",
            "label_ar": f"تم تسجيل الفاتورة {invoice.number} ({invoice.status})",
            "status": invoice.status, "done": True, "ref": invoice.id,
        })
        if invoice.approved_at:
            events.append({
                "kind": "approved", "at": invoice.approved_at, "actor": invoice.approved_by,
                "label_en": f"Invoice {invoice.number} approved for payment",
                "label_ar": f"تم اعتماد الفاتورة {invoice.number} للسداد",
                "status": "approved", "done": True, "ref": invoice.id,
            })
    if po.closed_at:
        events.append({"kind": "closed", "at": po.closed_at, "actor": po.created_by,
                       "label_en": "Purchase order closed", "label_ar": "تم إغلاق أمر الشراء",
                       "status": "closed", "done": True})
    if po.cancelled_at:
        # The cancellation is the last thing that happened to the order, and the timeline has to say
        # it in the words that were given rather than only flip a status chip.
        events.append({
            "kind": "cancelled", "at": po.cancelled_at, "actor": po.cancelled_by,
            "label_en": f"Purchase order cancelled from '{po.cancelled_from_status or 'issued'}'"
                        + (f": {po.cancel_reason}" if po.cancel_reason else ""),
            "label_ar": f"تم إلغاء أمر الشراء من حالة '{po.cancelled_from_status or 'issued'}'"
                        + (f": {po.cancel_reason}" if po.cancel_reason else ""),
            "status": "cancelled", "done": True,
        })
    events.sort(key=lambda row: (row["at"] is None, row["at"] or datetime.min))
    return events


# ------------------------------------------------------------------ purchase orders
@router.get("/purchase-orders", summary="List purchase orders")
async def list_pos(ctx: Context = Depends(require("po:read")), status: str | None = None,
                   supplier_id: str | None = None, rfq_id: str | None = None,
                   pager: Page = Depends(paged())):
    filters = [PurchaseOrder.tenant_id == ctx.tenant_id]
    if status:
        filters.append(PurchaseOrder.status == status)
    if supplier_id:
        filters.append(PurchaseOrder.supplier_id == supplier_id)
    # "the order this RFQ produced" — the award screen and the auditor trail both need it.
    if rfq_id:
        filters.append(PurchaseOrder.rfq_id == rfq_id)
    total = (await ctx.session.execute(
        select(func.count()).select_from(PurchaseOrder).where(*filters)
    )).scalar_one()
    page_size, offset = pager.size, pager.offset
    rows = list((await ctx.session.execute(
        select(PurchaseOrder).where(*filters).order_by(PurchaseOrder.created_at.desc())
        .limit(page_size).offset(offset)
    )).scalars().all())
    suppliers = {}
    if rows:
        suppliers = {
            supplier.id: supplier for supplier in (await ctx.session.execute(
                select(Supplier).where(Supplier.id.in_([row.supplier_id for row in rows]))
            )).scalars().all()
        }
    money = "po:amounts" in ctx.permissions
    named = "supplier:read" in ctx.permissions
    items = []
    for po in rows:
        summary = _po_summary(po, money=money)
        supplier = suppliers.get(po.supplier_id) if named else None
        summary["supplier_name"] = supplier.name if supplier else ""
        summary["supplier_name_ar"] = (supplier.name_ar if supplier else "") or ""
        items.append(summary)
    return {"items": items, "total": total, "page": pager.number, "page_size": pager.size}


@router.get("/purchase-orders/{po_id}", summary="Purchase order detail with the delivery lifecycle")
async def get_po(po_id: str, ctx: Context = Depends(require("po:read"))):
    po = await _tenant_po(ctx, po_id)
    supplier = (await ctx.session.execute(select(Supplier).where(Supplier.id == po.supplier_id))).scalar_one_or_none()
    rfq = (await ctx.session.execute(select(RFQ).where(RFQ.id == po.rfq_id))).scalar_one_or_none()
    receipts = await receiving.list_receipts(ctx.session, ctx.tenant_id, po.id)
    invoices = await invoicing.list_invoices(ctx.session, ctx.tenant_id, po.id)
    discrepancy = await receiving.discrepancy_summary(ctx.session, ctx.tenant_id, po)
    # Commercial balances are financial data: only ledger:read holders receive them.
    balance = (
        await invoicing.supplier_balance(ctx.session, ctx.tenant_id, po.supplier_id)
        if "ledger:read" in ctx.permissions
        else None
    )
    cancelled = po.status == po_cancel.CANCELLED
    # Whether this caller may cancel, and why not, so the screen can offer the button only when it
    # would work and say what is missing when it would not. A caller without the permission gets no
    # explanation, because there is no button for them to wonder about.
    can_cancel, cancel_blocked_reason = False, ""
    if "po:cancel" in ctx.permissions:
        if cancelled:
            cancel_blocked_reason = "This purchase order is already cancelled."
        else:
            gate = await po_cancel.cancel_authority(ctx.session, ctx.tenant, po, ctx.user)
            can_cancel = bool(gate["ok"])
            cancel_blocked_reason = "" if can_cancel else "; ".join(gate.get("reasons") or [])
    # Who we buy from and for how much is not every role's business: the warehouse receives goods
    # and the requester follows a need. The gate is here, in the payload, so a hidden element is
    # never the only thing standing between a role and a supplier's price.
    money = "po:amounts" in ctx.permissions
    named = "supplier:read" in ctx.permissions
    return {
        **_po_summary(po, money=money),
        "amount": str(po.amount) if money else None, "currency": po.currency,
        "lines": [_line_view(line, money=money) for line in receiving.po_lines(po)],
        "supplier": {"id": supplier.id, "name": supplier.name, "name_ar": supplier.name_ar,
                     "status": supplier.status} if supplier and named else None,
        "rfq": {"id": rfq.id, "code": rfq.code, "title": rfq.title,
                "payment_terms": rfq.payment_terms, "incoterm": rfq.incoterm} if rfq else None,
        # The printable copy is the priced document itself: unit prices, line totals and the order
        # total, written out. A null in `amount` beside a priced HTML string is not a boundary, so it
        # leaves with the same permission as the figures it repeats.
        "document_html": po.document_html if money else None,
        "timeline": await _timeline(ctx, po, receipts, invoices),
        "receipts": [receiving.receipt_view(row) for row in receipts],
        "invoices": ([invoicing.invoice_view(row) for row in invoices]
                     if "ledger:read" in ctx.permissions else []),
        "discrepancy": discrepancy,
        "supplier_balance": balance,
        "can_cancel": can_cancel,
        "cancel_blocked_reason": cancel_blocked_reason,
        # What cancelling this order means, re-derived from the documents themselves. It is returned
        # before the order is cancelled as well as after, on purpose: whoever is about to press the
        # button has to see the returns and the credits it will create *before* confirming, not learn
        # about them afterwards. A credit note or a return recorded later closes its line without
        # anybody editing the cancellation.
        # Only for the caller who can actually cancel and may read money: the object is a statement
        # of value (returns, credits, the commitment it hands back), so a role that is not allowed to
        # cancel has no use for it and a role that cannot see prices must not receive it priced.
        "cancellation_obligations": (
            await po_cancel.obligations(ctx.session, ctx.tenant, po, receipts=receipts, invoices=invoices)
            if can_cancel or ("po:cancel" in ctx.permissions and money) else None),
        "next_status": {"issued": "in_transit", "in_transit": "partially_received",
                        "partially_received": "received", "received": "confirmed",
                        "confirmed": "closed", "closed": None,
                        "cancelled": None}.get(po.status),
        "can_close": po.status == "confirmed",
    }


class CancelIn(BaseModel):
    # An unknown field is a 422, not a silently ignored word: `why` instead of `reason` used to be the
    # kind of thing a client sends and nobody notices.
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=1, max_length=1000)


@router.post("/purchase-orders/{po_id}/cancel",
             summary="Cancel a purchase order, whatever it has already produced")
async def cancel_purchase_order(po_id: str, payload: CancelIn,
                                ctx: Context = Depends(require("po:cancel"))):
    """Cancel the order. The authority check is inside the service, so every caller meets it."""
    po = await _tenant_po(ctx, po_id)
    result = await po_cancel.cancel_purchase_order(
        ctx.session, ctx.tenant, po, user=ctx.user, reason=payload.reason,
        ip=ctx.ip, request_id=ctx.request_id,
    )
    if not result.get("ok"):
        code = result.get("code")
        if code == "not_permitted":
            # The refusal is committed first: an attempt to cancel an order without the authority that
            # approved it is exactly what an auditor looks for, and a rollback would erase it.
            await ctx.session.commit()
            raise Forbidden(result.get("error") or "This user cannot cancel this purchase order.",
                            extra={"codes": result.get("codes"), "reasons": result.get("reasons")})
        if code == "reason_required":
            raise ValidationFailed(result.get("error", "A reason is required."))
        raise Conflict(result.get("error", "Cannot cancel this purchase order."),
                       extra={"code": code, "cancelled_at": result.get("cancelled_at")})
    await ctx.session.commit()
    return result


@router.post("/purchase-orders/{po_id}/ship", summary="Mark the purchase order as shipped by the supplier")
async def mark_shipped(po_id: str, ctx: Context = Depends(require("shipment:update")),
                       carrier: str = Query(default=""), expected_at: datetime | None = None):
    po = await _tenant_po(ctx, po_id)
    result = await receiving.mark_in_transit(ctx.session, ctx.tenant, po, actor_id=ctx.user_id,
                                             carrier=carrier, expected_at=expected_at)
    if not result.get("ok"):
        raise Conflict(result.get("error", "Cannot mark this purchase order as shipped."))
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="po.in_transit", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="purchase_order", entity_id=po.id,
                after=result, ip=ctx.ip, request_id=ctx.request_id)
    await ctx.session.commit()
    return result


@router.post("/purchase-orders/{po_id}/close", summary="Close a fully confirmed purchase order")
async def close_purchase_order(po_id: str, ctx: Context = Depends(require("po:update")), reason: str = ""):
    po = await _tenant_po(ctx, po_id)
    result = await receiving.close_po(ctx.session, ctx.tenant, po, actor_id=ctx.user_id, reason=reason)
    if not result.get("ok"):
        raise Conflict(result.get("error", "Cannot close this purchase order."))
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="po.closed", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="purchase_order", entity_id=po.id,
                after=result, ip=ctx.ip, request_id=ctx.request_id)
    await ctx.session.commit()
    return result


# ------------------------------------------------------------------ goods receipts
class ReceiptLineIn(BaseModel):
    # An unknown field is a 422, not a silent zero: a client sending `quantity` instead of
    # `received_qty` used to book a receipt of nothing and see a success.
    model_config = ConfigDict(extra="forbid")

    line_no: int = Field(ge=1)
    received_qty: str
    accepted_qty: str | None = None
    rejected_qty: str = "0"
    condition: str = "ok"
    note: str = ""


class ReceiptIn(BaseModel):
    lines: list[ReceiptLineIn] = Field(min_length=1)
    delivery_note_ref: str = ""
    carrier: str = ""
    warehouse: str = ""
    notes: str = ""
    received_at: datetime | None = None


@router.get("/purchase-orders/{po_id}/receipts", summary="Goods receipts for a purchase order")
async def list_receipts(po_id: str, ctx: Context = Depends(require("po:read"))):
    po = await _tenant_po(ctx, po_id)
    rows = await receiving.list_receipts(ctx.session, ctx.tenant_id, po.id)
    return {"items": [receiving.receipt_view(row) for row in rows]}


@router.post("/purchase-orders/{po_id}/receipts", status_code=201,
             summary="Record a goods receipt at the warehouse")
async def create_receipt(po_id: str, payload: ReceiptIn, ctx: Context = Depends(require("receipt:create"))):
    po = await _tenant_po(ctx, po_id)
    result = await receiving.create_receipt(
        ctx.session, ctx.tenant, po,
        lines=[line.model_dump() for line in payload.lines], received_by=ctx.user_id,
        delivery_note_ref=payload.delivery_note_ref, carrier=payload.carrier,
        warehouse=payload.warehouse, notes=payload.notes, received_at=payload.received_at,
    )
    if not result.get("ok"):
        raise ValidationFailed(result.get("error", "Invalid goods receipt."), extra={"issues": result.get("issues", [])})
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="goods_receipt.created", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="purchase_order", entity_id=po.id,
                after={"code": result["code"], "po_status": result["po_status"]}, ip=ctx.ip,
                request_id=ctx.request_id)
    await ctx.session.commit()
    return result


class ConfirmationIn(BaseModel):
    decision: str = "confirm"
    quantity_ok: bool = True
    quality_ok: bool = True
    spec_ok: bool = True
    documents_ok: bool = False
    comment: str = ""


@router.post("/receipts/{receipt_id}/confirm", summary="Requester confirms the received items match the need")
async def confirm_receipt(receipt_id: str, payload: ConfirmationIn,
                          ctx: Context = Depends(require("receipt:confirm"))):
    receipt = await _tenant_receipt(ctx, receipt_id)
    result = await receiving.confirm_receipt(
        ctx.session, ctx.tenant, receipt, confirmed_by=ctx.user_id,
        checks={"quantity_ok": payload.quantity_ok, "quality_ok": payload.quality_ok,
                "spec_ok": payload.spec_ok, "documents_ok": payload.documents_ok},
        comment=payload.comment, decision=payload.decision,
    )
    if not result.get("ok"):
        raise ValidationFailed(result.get("error", "Cannot confirm this receipt."))
    await audit(ctx.session, tenant_id=ctx.tenant_id, action=f"goods_receipt.{result['status']}",
                actor_id=ctx.user_id, actor_label=ctx.user.email, entity_type="goods_receipt",
                entity_id=receipt.id, after=result, ip=ctx.ip, request_id=ctx.request_id)
    await ctx.session.commit()
    return result


# ------------------------------------------------------------------ invoices & 3-way match
#: The schema's own bounds: money is Numeric(18, 4), quantity Numeric(18, 6).
MAX_AMOUNT = numbers.MAX_AMOUNT
MAX_QUANTITY = numbers.MAX_QUANTITY


def _decimal_text(value: str, *, field: str, positive: bool = False) -> str:
    """A money or quantity field that must be a number the ledger can hold."""
    parsed = numbers.parse_decimal(value)
    if parsed is None:
        raise ValueError(f"{field} must be a decimal number")
    if parsed < 0:
        raise ValueError(f"{field} must not be negative")
    limit = MAX_QUANTITY if field == "quantity" else MAX_AMOUNT
    if abs(parsed) >= limit:
        # `parse_decimal` reads "1e999999" as a Decimal the ledger cannot quantize, and the quantize
        # raised InvalidOperation — a 500 for a typo. The bound is the column's, not a round number.
        raise ValueError(f"{field} is out of range (the largest this system holds is {limit})")
    if positive and parsed == 0:
        raise ValueError(f"{field} must be greater than zero")
    return str(parsed)


class InvoiceLineIn(BaseModel):
    # Same rule as the receipt line: an unknown field is a 422, not a silent zero.
    model_config = ConfigDict(extra="forbid")

    line_no: int | None = None
    description: str = ""
    uom: str = ""
    quantity: str
    unit_price: str

    # The service parses these with `parse_decimal(...) or Decimal("0")`, so a typo used to become a
    # zero: an invoice line of "10x" quantities and "20 500" prices was recorded as 0 and then
    # three-way matched as 0. The payload refuses what it cannot read instead.
    @field_validator("quantity")
    @classmethod
    def _quantity_is_a_number(cls, value: str) -> str:
        return _decimal_text(value, field="quantity", positive=True)

    @field_validator("unit_price")
    @classmethod
    def _unit_price_is_a_number(cls, value: str) -> str:
        return _decimal_text(value, field="unit_price")

    @model_validator(mode="after")
    def _line_total_fits(self) -> InvoiceLineIn:
        # quantity * unit_price is what the invoice stores and the match compares. Two values each just
        # under their own bound multiply to about 1e26, and the quantize on that product raises — the 500
        # this bound exists to prevent.
        total = numbers.parse_decimal(self.quantity) * numbers.parse_decimal(self.unit_price)
        if abs(total) >= MAX_AMOUNT:
            raise ValueError("quantity times unit_price is out of range")
        return self


class InvoiceIn(BaseModel):
    number: str = Field(min_length=1, max_length=60)
    lines: list[InvoiceLineIn] = Field(min_length=1)
    currency: str = ""
    tax_amount: str = "0"
    subtotal: str | None = None
    total: str | None = None
    invoice_date: datetime | None = None
    due_date: datetime | None = None
    notes: str = ""

    @field_validator("tax_amount", "subtotal", "total")
    @classmethod
    def _amounts_are_numbers(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _decimal_text(value, field="amount")


@router.get("/purchase-orders/{po_id}/invoices", summary="Supplier invoices for a purchase order")
async def list_invoices(po_id: str, ctx: Context = Depends(require("po:read"))):
    po = await _tenant_po(ctx, po_id)
    rows = await invoicing.list_invoices(ctx.session, ctx.tenant_id, po.id)
    return {"items": [invoicing.invoice_view(row) for row in rows]}


@router.post("/purchase-orders/{po_id}/invoices", status_code=201,
             summary="Record a supplier invoice and run the three-way match")
async def create_invoice(po_id: str, payload: InvoiceIn, ctx: Context = Depends(require("invoice:create"))):
    po = await _tenant_po(ctx, po_id)
    result = await invoicing.create_invoice(
        ctx.session, ctx.tenant, po, number=payload.number,
        lines=[line.model_dump() for line in payload.lines], received_by=ctx.user_id,
        currency=payload.currency or po.currency, tax_amount=payload.tax_amount,
        invoice_date=payload.invoice_date, due_date=payload.due_date, notes=payload.notes,
        subtotal=payload.subtotal, total=payload.total,
    )
    if not result.get("ok"):
        raise Conflict(result.get("error", "Cannot record this invoice."))
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="invoice.created", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="supplier_invoice", entity_id=result["invoice_id"],
                after={"number": result["number"], "match": result["match"]["status"]}, ip=ctx.ip,
                request_id=ctx.request_id)
    await ctx.session.commit()
    return result


@router.post("/invoices/{invoice_id}/match", summary="Re-run the three-way match")
async def rematch_invoice(invoice_id: str, ctx: Context = Depends(require("po:read", "invoice:create"))):
    invoice = await _tenant_invoice(ctx, invoice_id)
    match = await invoicing.compute_match(ctx.session, ctx.tenant, invoice)
    await ctx.session.commit()
    return {"invoice_id": invoice.id, "status": invoice.status, "match": match}


class ApprovalIn(BaseModel):
    comment: str = ""
    override_reason: str = ""


@router.post("/invoices/{invoice_id}/approve", summary="Human approval of a matched invoice")
async def approve_invoice(invoice_id: str, payload: ApprovalIn,
                          ctx: Context = Depends(require("invoice:approve"))):
    invoice = await _tenant_invoice(ctx, invoice_id)
    result = await invoicing.approve_invoice(ctx.session, ctx.tenant, invoice, approved_by=ctx.user_id,
                                             comment=payload.comment,
                                             override_reason=payload.override_reason)
    if not result.get("ok"):
        raise Conflict(result.get("error", "Cannot approve this invoice."), extra={"match": result.get("match")})
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="invoice.approved", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="supplier_invoice", entity_id=invoice.id,
                after={"status": invoice.status, "overridden": result["overridden"],
                       "method": result["payment_suggestion"].get("method")},
                ip=ctx.ip, request_id=ctx.request_id)
    await ctx.session.commit()
    return result


class PaymentIn(BaseModel):
    amount: str
    method: str
    reference: str
    paid_at: datetime | None = None
    note: str = ""


@router.post("/invoices/{invoice_id}/payments", summary="Record a payment executed outside the platform")
async def record_payment(invoice_id: str, payload: PaymentIn, ctx: Context = Depends(require("payment:record"))):
    invoice = await _tenant_invoice(ctx, invoice_id)
    result = await invoicing.record_payment(ctx.session, ctx.tenant, invoice, amount=payload.amount,
                                            method=payload.method, reference=payload.reference,
                                            paid_at=payload.paid_at, actor_id=ctx.user_id, note=payload.note)
    if not result.get("ok"):
        raise ValidationFailed(result.get("error", "Cannot record this payment."),
                               code=result.get("code") or "validation_failed")
    if result.get("idempotent_replay"):
        return result  # the same payment reference again: nothing new to audit or commit
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="payment.recorded", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="supplier_invoice", entity_id=invoice.id,
                after={"amount": payload.amount, "method": payload.method, "status": result["status"]},
                ip=ctx.ip, request_id=ctx.request_id)
    await ctx.session.commit()
    return result


# ------------------------------------------------------------------ documents (moved from rfq)
@router.get("/purchase-orders/{po_id}/pdf", summary="Download the PO as PDF")
async def po_pdf_endpoint(po_id: str, ctx: Context = Depends(require("po:export"))):
    po = await _tenant_po(ctx, po_id)
    rfq = (await ctx.session.execute(select(RFQ).where(RFQ.id == po.rfq_id))).scalar_one_or_none()
    supplier = (await ctx.session.execute(select(Supplier).where(Supplier.id == po.supplier_id))).scalar_one_or_none()
    return Response(content=po_pdf(po.document_html, po, tenant=ctx.tenant, rfq=rfq, supplier=supplier),
                    media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{po.code}.pdf"'})


@router.get("/purchase-orders/{po_id}/excel", summary="Download the PO as Excel")
async def po_excel_endpoint(po_id: str, ctx: Context = Depends(require("po:export"))):
    po = await _tenant_po(ctx, po_id)
    return Response(content=po_excel(po, ctx.tenant), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{po.code}.xlsx"'})


@router.post("/purchase-orders/{po_id}/export-erp", summary="Push the PO to the ERP connector")
async def po_export_erp(po_id: str, ctx: Context = Depends(require("po:export"))):
    po = await _tenant_po(ctx, po_id)
    if po.status == po_cancel.CANCELLED:
        raise Conflict(f"Purchase order {po.code} was cancelled and cannot be pushed to the ERP.")
    result = await export_to_erp(ctx.session, ctx.tenant, po)
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="po.exported", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="purchase_order", entity_id=po.id,
                after=result, ip=ctx.ip, request_id=ctx.request_id)
    await ctx.session.commit()
    return result


@router.get("/purchase-orders/{po_id}/send-status",
            summary="Whether this order can be sent to its supplier, and why not when it cannot")
async def po_send_status(po_id: str, ctx: Context = Depends(require("po:export"))):
    """The screen asks before the button is pressed, so a missing sender is a reason on the page."""
    po = await _tenant_po(ctx, po_id)
    status = await po_send.can_send(ctx.session, ctx.tenant, po)
    status["sent_to"] = po.sent_to or None
    status["send_count"] = po.send_count or 0
    status["last_send_error"] = po.last_send_error or None
    return status


@router.post("/purchase-orders/{po_id}/send", summary="Send the purchase order to the supplier by email")
async def po_send_endpoint(po_id: str, ctx: Context = Depends(require("po:export"))):
    po = await _tenant_po(ctx, po_id)
    if po.status == po_cancel.CANCELLED:
        raise Conflict(f"Purchase order {po.code} was cancelled and cannot be sent to its supplier.")
    result = await po_send.send_purchase_order(ctx.session, ctx.tenant, po, actor_id=ctx.user_id)
    await ctx.session.commit()
    if not result["ok"]:
        raise HTTPException(status_code=502, detail={"message": result["error"], "to": result.get("to")})
    return result
