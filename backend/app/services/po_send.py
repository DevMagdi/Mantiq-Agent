"""Send a purchase order to its supplier as the tenant, from the tenant's own mailbox.

The send is one transaction: the message goes out, the audit entry records what was sent to whom, and
the projection columns on the order are advanced together. A failed send writes the audit entry and the
error, and does not advance `sent_at`, so a screen never claims an order was delivered when it was not.
"""
from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.entities import RFQ, PurchaseOrder, Supplier, SupplierContact, Tenant
from app.services import documents, email_config, email_provider, text_catalog
from app.services import po as po_service
from app.services.audit import audit
from app.services.suppliers import contact_pii

log = logging.getLogger("procureai.po_send")


class NoRecipient(RuntimeError):
    """The supplier has no address to send to, so the action must be disabled with a reason."""


async def recipient_for(session: AsyncSession, tenant: Tenant, supplier_id: str) -> tuple[str, str]:
    """The supplier's primary contact address, decrypted, with the contact's name."""
    contact = (await session.execute(
        select(SupplierContact).where(SupplierContact.supplier_id == supplier_id)
        .order_by(SupplierContact.is_primary.desc(), SupplierContact.created_at)
    )).scalars().first()
    if contact is None:
        raise NoRecipient("This supplier has no contact on file, so there is nowhere to send the order.")
    email, _phone = await contact_pii(session, tenant, contact)
    if not (email or "").strip():
        raise NoRecipient("This supplier's contact has no email address, so the order cannot be emailed.")
    return email.strip(), contact.name or ""


async def send_purchase_order(session: AsyncSession, tenant: Tenant, po: PurchaseOrder, *,
                              actor_id: str | None, actor_label: str = "", to: str | None = None,
                              transport=None) -> dict:
    """Email the order's PDF to the supplier. Raises NotConfigured / NoRecipient before touching state."""
    if po.status == "cancelled":
        # Sending a cancelled order to its supplier would ask them to deliver something the company
        # has already given back.
        return {"ok": False, "error": f"Purchase order {po.code} was cancelled and cannot be sent."}
    sender = await email_config.sender_for(session, tenant)  # NotConfigured if the tenant has no sender
    supplier = (await session.execute(
        select(Supplier).where(Supplier.id == po.supplier_id))).scalar_one_or_none()
    address, contact_name = ((to.strip(), "") if to else
                             await recipient_for(session, tenant, po.supplier_id))
    rfq = (await session.execute(select(RFQ).where(RFQ.id == po.rfq_id))).scalar_one_or_none() \
        if po.rfq_id else None
    pdf = po_service.po_pdf(po.document_html or "", po, tenant=tenant, rfq=rfq, supplier=supplier)
    language = documents.language(tenant)
    subject = text_catalog.message("po_send_subject", language).format(code=po.code)
    body = text_catalog.message("po_send_body", language).format(code=po.code, tenant=tenant.name)
    try:
        result = email_provider.send(
            sender, to=[address], subject=subject, body=body, reply_to=sender.reply_to,
            attachment=(f"{po.code}.pdf", pdf, "application/pdf"), transport=transport)
    except email_provider.EmailError as exc:
        po.last_send_error = str(exc)[:400]
        await session.flush()
        await audit(session, tenant_id=tenant.id, action="po.send_failed", actor_id=actor_id,
                    actor_label=actor_label, entity_type="purchase_order", entity_id=po.id,
                    after={"code": po.code, "to": address, "error": str(exc)[:300]})
        return {"ok": False, "error": str(exc), "to": address}

    po.sent_at, po.sent_to = po.sent_at or _now(), address
    po.send_count = (po.send_count or 0) + 1
    po.last_send_error = ""
    await session.flush()
    await audit(session, tenant_id=tenant.id, action="po.sent_to_supplier", actor_id=actor_id,
                actor_label=actor_label, entity_type="purchase_order", entity_id=po.id,
                after={"code": po.code, "to": address, "contact": contact_name,
                       "message_id": result.message_id, "send_count": po.send_count})
    return {"ok": True, "to": address, "message_id": result.message_id, "sent_at": str(po.sent_at)}


def _now():
    from datetime import UTC, datetime

    return datetime.now(UTC)


async def can_send(session: AsyncSession, tenant: Tenant, po: PurchaseOrder) -> dict:
    """Why the send action is enabled or not, so the screen can disable it with a reason."""
    if po.status == "cancelled":
        return {"allowed": False, "reason": (f"Purchase order {po.code} was cancelled and cannot be "
                                              "sent to the supplier.")}
    try:
        await email_config.sender_for(session, tenant)
    except email_provider.NotConfigured as exc:
        return {"allowed": False, "reason": str(exc)}
    try:
        address, _ = await recipient_for(session, tenant, po.supplier_id)
    except NoRecipient as exc:
        return {"allowed": False, "reason": str(exc)}
    return {"allowed": True, "to": address, "sent_at": str(po.sent_at) if po.sent_at else None,
            "send_count": po.send_count or 0, "last_error": po.last_send_error or ""}
