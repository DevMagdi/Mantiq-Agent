"""Document downloads: the supplier invoice and the goods receipt as PDFs.

The purchase order already had a download route. The invoice and the goods receipt were rendered by
`invoicing.invoice_document` and `receiving.receipt_document` with nothing calling them, so the code
existed and a customer could not get either document out of the product. This module is that missing
wiring. It lives apart from the post-award lifecycle routes on purpose: those own the state machine,
these own the paper.

The language is not a request parameter: a document is written in the tenant's own language
(`documents.language`), the same rule the purchase order follows, so the file a buyer downloads and
the file the supplier receives cannot disagree.

Permission is `po:read`, not `po:export`. A document renders a record the caller can already open on
screen, and the warehouse that records a receipt has to be able to print it; `po:export` would lock
the warehouse out of its own document. The purchase order keeps `po:export` because pushing an order
to a supplier is a different act from reading it.
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, Response
from sqlalchemy import select

from app.api.deps import Context, require
from app.core.audit import audit
from app.core.errors import NotFound
from app.db.models.entities import GoodsReceipt, PurchaseOrder, Supplier, SupplierInvoice
from app.services import invoicing, receiving

log = logging.getLogger("procureai.api.documents")
router = APIRouter(tags=["documents"])


def _pdf(content: bytes, filename: str) -> Response:
    return Response(content=content, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"',
                             "X-Content-Type-Options": "nosniff"})


async def _po(ctx: Context, po_id: str) -> PurchaseOrder:
    po = (await ctx.session.execute(
        select(PurchaseOrder).where(PurchaseOrder.id == po_id,
                                    PurchaseOrder.tenant_id == ctx.tenant_id)
    )).scalar_one_or_none()
    if not po:
        raise NotFound("Purchase order not found.")
    return po


async def _supplier(ctx: Context, supplier_id: str | None) -> Supplier | None:
    if not supplier_id:
        return None
    return (await ctx.session.execute(
        select(Supplier).where(Supplier.id == supplier_id, Supplier.tenant_id == ctx.tenant_id)
    )).scalar_one_or_none()


@router.get("/invoices/{invoice_id}/document", summary="Download the supplier invoice as PDF")
async def invoice_document_endpoint(invoice_id: str, ctx: Context = Depends(require("po:read"))):
    invoice = (await ctx.session.execute(
        select(SupplierInvoice).where(SupplierInvoice.id == invoice_id,
                                      SupplierInvoice.tenant_id == ctx.tenant_id)
    )).scalar_one_or_none()
    if not invoice:
        raise NotFound("Invoice not found.")
    po = await _po(ctx, invoice.po_id)
    supplier = await _supplier(ctx, invoice.supplier_id)
    content = invoicing.invoice_document(ctx.tenant, invoice, po, supplier=supplier)
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="invoice.document_downloaded",
                actor_id=ctx.user_id, actor_label=ctx.user.email, entity_type="supplier_invoice",
                entity_id=invoice.id, after={"number": invoice.number, "bytes": len(content)},
                ip=ctx.ip, request_id=ctx.request_id)
    await ctx.session.commit()
    return _pdf(content, f"{invoice.number}.pdf")


@router.get("/receipts/{receipt_id}/document", summary="Download the goods receipt as PDF")
async def receipt_document_endpoint(receipt_id: str, ctx: Context = Depends(require("po:read"))):
    receipt = (await ctx.session.execute(
        select(GoodsReceipt).where(GoodsReceipt.id == receipt_id,
                                   GoodsReceipt.tenant_id == ctx.tenant_id)
    )).scalar_one_or_none()
    if not receipt:
        raise NotFound("Goods receipt not found.")
    po = await _po(ctx, receipt.po_id)
    supplier = await _supplier(ctx, receipt.supplier_id)
    content = receiving.receipt_document(ctx.tenant, receipt, po, supplier=supplier)
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="receipt.document_downloaded",
                actor_id=ctx.user_id, actor_label=ctx.user.email, entity_type="goods_receipt",
                entity_id=receipt.id, after={"code": receipt.code, "bytes": len(content)},
                ip=ctx.ip, request_id=ctx.request_id)
    await ctx.session.commit()
    return _pdf(content, f"{receipt.code}.pdf")
