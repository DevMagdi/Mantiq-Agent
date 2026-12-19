"""RFQ lifecycle: the request itself, its templates, its thread and the reply simulator.

Split out of `app/api/v1/rfq.py`, which held the RFQ lifecycle, the extraction queue, the
comparison surface, the approval inbox and the voice calls in one 1,235-line module. The routes,
their order and their handlers are unchanged; only the file each one lives in changed.
"""
from __future__ import annotations

import io
import logging
from datetime import datetime
from decimal import Decimal

from fastapi import APIRouter, Body, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.adapters.base import InboundMessage
from app.api.deps import Context, require
from app.api.v1.pagination import Page, paged
from app.api.v1.rfq_common import _tenant_rfq
from app.api.validation import CleanText
from app.core.errors import Conflict, NotFound, ValidationFailed
from app.db.models.entities import (
    RFQ,
    ChannelMessage,
    MessageTemplate,
    Offer,
    OfferLine,
    PurchaseRequisition,
    RFQLine,
    RFQSupplier,
    Supplier,
)
from app.services import negotiation, numbers, offers
from app.services.audit import audit
from app.services.extraction import (
    ingest_inbound,
)
from app.services.messaging import render_template, send_message
from app.services.rfq import (
    append_stage,
    close_rfq,
    create_rfq_from_pr,
    dispatch_rfq,
    pick_template,
    rfq_overview,
    send_reminders,
)

log = logging.getLogger("procureai.api.rfq")
router = APIRouter(tags=["rfq"])



# ------------------------------------------------------------------ RFQ CRUD
@router.get("/rfqs", summary="List RFQs")
async def list_rfqs(ctx: Context = Depends(require("rfq:read")), status: str | None = None,
                    q: str | None = None, pager: Page = Depends(paged())):
    from sqlalchemy import func

    filters = [RFQ.tenant_id == ctx.tenant_id]
    if status:
        filters.append(RFQ.status == status)
    if q:
        filters.append(RFQ.title.ilike(f"%{q}%"))
    total = (await ctx.session.execute(select(func.count()).select_from(RFQ).where(*filters))).scalar_one()
    rows = list((await ctx.session.execute(
        select(RFQ).where(*filters).order_by(RFQ.created_at.desc())
        .limit(pager.size).offset(pager.offset)
    )).scalars().all())
    return {"items": [{
        "id": r.id, "code": r.code, "title": r.title, "status": r.status, "mode": r.mode,
        "currency": r.currency, "deadline": r.deadline, "created_at": r.created_at,
        "sent_at": r.sent_at, "incoterm": r.incoterm,
    } for r in rows], "total": int(total), "page": pager.number, "page_size": pager.size}


@router.get("/rfqs/board", summary="Kanban board grouped by stage with deadline chips")
async def board(ctx: Context = Depends(require("rfq:read"))):
    return await rfq_overview(ctx.session, ctx.tenant)


class CreateRfqIn(BaseModel):
    pr_id: str
    supplier_ids: list[str] = Field(min_length=1)
    deadline_days: int = Field(10, ge=1, le=120)
    incoterm: str = "DAP"
    payment_terms: str = "Net 30"
    mode: str = Field("draft_only", pattern="^(draft_only|semi_auto|auto)$")
    channel: str = Field("email", pattern="^(email|whatsapp|web_form|phone)$")
    #: The title is printed on the invitation, the board card and the purchase order, so it has a
    #: ceiling: a 300-character title fits nowhere and is not a title. 160 characters is one full
    #: Arabic sentence plus the site name.
    title: str | None = Field(None, max_length=160)
    scoring_weights: dict[str, float] | None = None
    #: Replace the open RFQ on this requisition: it is cancelled (kept for the audit trail) and this one
    #: records that it supersedes it. Without it, a second live RFQ on one requisition is refused.
    supersede: bool = False


@router.post("/rfqs", status_code=201, summary="Create an RFQ from a requisition")
async def create_rfq(payload: CreateRfqIn, ctx: Context = Depends(require("rfq:create"))):
    pr = (await ctx.session.execute(
        select(PurchaseRequisition).where(PurchaseRequisition.id == payload.pr_id,
                                          PurchaseRequisition.tenant_id == ctx.tenant_id)
    )).scalar_one_or_none()
    if not pr:
        raise NotFound("Requisition not found.")
    if not pr.clarification_resolved:
        raise ValidationFailed("Resolve outstanding clarification questions first.")
    # `clarification_resolved` is a statement about questions, never about money. Two intake
    # transitions set it - an intake with nothing missing, and answering the last question - and
    # neither touches the budget, so a requisition could reach an RFQ, an award and an order with no
    # commitment behind it while the only check lived on the submit route. The commitment is decided
    # here as well: idempotent for a requisition that already holds one, and a refusal with the
    # numbers and the remedies for one that cannot be committed.
    from app.api.v1.budget import refusal as budget_refusal
    from app.services import budget as budget_service

    try:
        budget_decision = await budget_service.commit_document(
            ctx.session, ctx.tenant, ref_type="requisition", ref_id=pr.id,
            amount=pr.total_estimate, currency=pr.currency,
            cost_center_id=pr.cost_center_id, category_code=pr.category_code,
            actor_type="user", actor_id=ctx.user_id, reason=f"requisition {pr.code} to RFQ",
            label=f"requisition {pr.code}",
        )
    except budget_service.BudgetRefused as refused:
        await audit(ctx.session, tenant_id=ctx.tenant_id, action="budget.rfq_refused",
                    actor_id=ctx.user_id, actor_label=ctx.user.email,
                    entity_type="purchase_requisition", entity_id=pr.id,
                    after={"pr_id": pr.id, "code": refused.code,
                           "detail": budget_service.jsonable(refused.detail)})
        await ctx.session.commit()
        raise budget_refusal(refused) from refused
    supplier_rows = list((await ctx.session.execute(
        select(Supplier).where(Supplier.id.in_(payload.supplier_ids), Supplier.tenant_id == ctx.tenant_id)
    )).scalars().all())
    if len(supplier_rows) != len(set(payload.supplier_ids)):
        raise ValidationFailed("One or more suppliers were not found in this tenant.")
    blocked = [s.name for s in supplier_rows if s.status == "blacklisted"]
    if blocked:
        raise Conflict(f"Blacklisted suppliers cannot receive an RFQ: {', '.join(blocked)}")
    rfq = await create_rfq_from_pr(ctx.session, ctx.tenant, pr, supplier_ids=payload.supplier_ids,
                                   buyer_id=ctx.user_id, deadline_days=payload.deadline_days,
                                   incoterm=payload.incoterm, payment_terms=payload.payment_terms,
                                   mode=payload.mode, channel=payload.channel, title=payload.title,
                                   scoring_weights=payload.scoring_weights, supersede=payload.supersede)
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="rfq.created", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="rfq", entity_id=rfq.id,
                after={"code": rfq.code, "suppliers": len(supplier_rows), "supersedes": rfq.supersedes_id}, ip=ctx.ip,
                request_id=ctx.request_id)
    await ctx.session.commit()
    return {"id": rfq.id, "code": rfq.code, "status": rfq.status,
            "budget": budget_service.jsonable(budget_decision)}


class RfqPatch(BaseModel):
    mode: str | None = Field(None, pattern="^(draft_only|semi_auto|auto)$")
    deadline: datetime | None = None
    incoterm: str | None = None
    payment_terms: str | None = None
    delivery_location: str | None = None
    title: str | None = None
    stage: str | None = Field(None, pattern="^(draft|sent|replied|negotiating|closed|cancelled|expired)$")


#: Where an RFQ may move from where it is. A board drag is not a licence to reopen a closed request or to
#: send one that was cancelled: every move here is a state transition a supplier may already have seen.
RFQ_STAGE_MOVES: dict[str, set[str]] = {
    "draft": {"sent", "cancelled"},
    "sent": {"replied", "negotiating", "closed", "cancelled", "expired"},
    "replied": {"negotiating", "closed", "cancelled"},
    "negotiating": {"closed", "cancelled"},
    "closed": set(),
    "cancelled": set(),
    "expired": set(),
}


@router.patch("/rfqs/{rfq_id}", summary="Update RFQ settings / move stage on the board")
async def patch_rfq(rfq_id: str, payload: RfqPatch, ctx: Context = Depends(require("rfq:update"))):
    rfq = await _tenant_rfq(ctx, rfq_id)
    changes = payload.model_dump(exclude_none=True)
    stage = changes.pop("stage", None)
    if changes.get("mode") in {"semi_auto", "auto"} and "negotiation:auto" not in ctx.permissions:
        # Enabling autonomous negotiation is a separate permission on PUT /policy; it is one here too.
        raise ValidationFailed("Your role cannot enable semi-auto or auto negotiation.")
    for key, value in changes.items():
        setattr(rfq, key, value)
    if stage and stage != rfq.status:
        if stage not in RFQ_STAGE_MOVES.get(rfq.status, set()):
            raise Conflict(
                f"An RFQ in '{rfq.status}' cannot move to '{stage}'.",
                code="rfq_stage_transition_refused",
                extra={"from": rfq.status, "to": stage,
                       "allowed": sorted(RFQ_STAGE_MOVES.get(rfq.status, set()))},
            )
        if stage == "closed":
            await close_rfq(ctx.session, rfq, ctx.user_id, "manual")
        else:
            append_stage(rfq, stage, ctx.user_id)
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="rfq.updated", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="rfq", entity_id=rfq.id,
                after={**changes, "stage": stage}, ip=ctx.ip, request_id=ctx.request_id)
    await ctx.session.commit()
    return {"ok": True, "status": rfq.status}


@router.get("/rfqs/{rfq_id}", summary="RFQ detail (lines, invitations, offers, messages, policy)")
async def get_rfq(rfq_id: str, ctx: Context = Depends(require("rfq:read"))):
    rfq = await _tenant_rfq(ctx, rfq_id)
    rfq_lines = list((await ctx.session.execute(
        select(RFQLine).where(RFQLine.rfq_id == rfq.id).order_by(RFQLine.line_no)
    )).scalars().all())
    invitations = list((await ctx.session.execute(
        select(RFQSupplier).where(RFQSupplier.rfq_id == rfq.id)
    )).scalars().all())
    suppliers = {s.id: s for s in (await ctx.session.execute(
        select(Supplier).where(Supplier.id.in_([i.supplier_id for i in invitations] or ["none"]))
    )).scalars().all()}
    offers = list((await ctx.session.execute(
        select(Offer).where(Offer.rfq_id == rfq.id).order_by(Offer.created_at)
    )).scalars().all())
    messages = list((await ctx.session.execute(
        select(ChannelMessage).where(ChannelMessage.rfq_id == rfq.id)
        .order_by(ChannelMessage.created_at.desc()).limit(50)
    )).scalars().all())
    policy = await negotiation.policy_for(ctx.session, ctx.tenant, rfq)
    pr = (await ctx.session.execute(
        select(PurchaseRequisition).where(PurchaseRequisition.id == rfq.pr_id)
    )).scalar_one_or_none() if rfq.pr_id else None
    return {
        "id": rfq.id, "code": rfq.code, "title": rfq.title, "status": rfq.status, "mode": rfq.mode,
        "currency": rfq.currency, "incoterm": rfq.incoterm, "payment_terms": rfq.payment_terms,
        "delivery_location": rfq.delivery_location, "deadline": rfq.deadline,
        "validity_date": rfq.validity_date, "buyer_id": rfq.buyer_id, "sent_at": rfq.sent_at,
        "stage_history": rfq.stage_history, "scoring_weights": rfq.scoring_weights,
        "notes": rfq.notes, "pr": {"id": pr.id, "code": pr.code, "title": pr.title} if pr else None,
        "lines": [{"id": line.id, "line_no": line.line_no, "description": line.description,
                   "quantity": str(line.quantity), "uom": line.uom,
                   "target_price": str(line.target_price or "")} for line in rfq_lines],
        # Who we invited, what they quoted and what was said to them is the supplier record. A role
        # without `supplier:read` - the warehouse, the buyer / requester, the controller - gets the
        # RFQ itself and an empty list here, so the screen and the payload agree.
        "suppliers": [{
            "invitation_id": i.id, "supplier_id": i.supplier_id,
            "name": suppliers[i.supplier_id].name if i.supplier_id in suppliers else "",
            "name_ar": suppliers[i.supplier_id].name_ar if i.supplier_id in suppliers else "",
            "channel": i.channel, "status": i.status, "sent_at": i.sent_at,
            "reminder_count": i.reminder_count,
            # What identifies the firm on the quote: the buyer matching a phone call to a supplier
            # reads these, not just the name (three traders in one zone can share one).
            "tax_registration_no": suppliers[i.supplier_id].vat_id if i.supplier_id in suppliers else None,
            "commercial_registry_no": (suppliers[i.supplier_id].commercial_registry_no
                                       if i.supplier_id in suppliers else None),
        } for i in invitations] if "supplier:read" in ctx.permissions else [],
        "offers": [{"id": o.id, "supplier_id": o.supplier_id, "total_base": str(o.total_base),
                    "tco_total": str(o.tco_total), "currency": o.currency, "status": o.status,
                    "weighted_score": float(o.weighted_score or 0), "lead_time_days": o.lead_time_days,
                    "is_low_confidence": o.is_low_confidence, "extraction_id": o.extraction_id}
                   for o in offers] if "supplier:read" in ctx.permissions else [],
        "messages": [{"id": m.id, "direction": m.direction, "channel": m.channel, "status": m.status,
                      "delivery_status": m.delivery_status,
                      "delivery": (m.extra or {}).get("delivery", {}),
                      "body": m.body[:4000], "author_type": m.author_type, "created_at": m.created_at}
                     for m in messages] if "supplier:read" in ctx.permissions else [],
        "policy": {
            "target_price": str(policy.target_price), "walkaway_price": str(policy.walkaway_price),
            "max_rounds": policy.max_rounds, "allowed_concessions": policy.allowed_concessions,
            "mode": policy.mode, "value_threshold": str(policy.value_threshold), "tone": policy.tone,
            "version": policy.version,
        } if policy else None,
    }


class RecordedOfferLine(BaseModel):
    """One RFQ line the supplier priced. A line they did not quote is simply absent."""

    rfq_line_id: str = Field(min_length=1, max_length=36)
    unit_price: str = Field(min_length=1, max_length=40)
    quantity: str | None = Field(None, max_length=40)
    uom: CleanText | None = Field(None, max_length=16)
    description: CleanText | None = Field(None, max_length=400)


class RecordedOfferIn(BaseModel):
    """What a buyer has in hand after a phone call or a forwarded e-mail.

    The bounds are the columns': a payment term longer than 120 characters and an incoterm that is
    not three letters are refused here as a 422 instead of being truncated on the way to the row.
    """

    supplier_id: str = Field(min_length=1, max_length=36)
    lines: list[RecordedOfferLine] = Field(min_length=1, max_length=200)
    currency: str | None = Field(None, pattern=r"^[A-Za-z]{3}$")
    incoterm: str | None = Field(None, pattern=r"^[A-Za-z]{3}$")
    payment_terms: CleanText | None = Field(None, max_length=120)
    lead_time_days: int | None = Field(None, ge=0, le=offers.MAX_LEAD_TIME_DAYS)
    validity_days: int | None = Field(None, ge=1, le=offers.MAX_VALIDITY_DAYS)
    moq: str | None = Field(None, max_length=40)
    notes: CleanText = Field("", max_length=2000)
    # The two numbers an Egyptian buyer reads off the quote's letterhead. Optional: a supplier already
    # on record carries them, and a number that contradicts that record is refused rather than
    # overwritten (see `services/offers.py:record_offer`).
    tax_registration_no: str | None = Field(None, pattern=offers.TAX_REGISTRATION_PATTERN)
    commercial_registry_no: str | None = Field(None, pattern=offers.COMMERCIAL_REGISTRY_PATTERN)


@router.post("/rfqs/{rfq_id}/offers", status_code=201,
             summary="Record an offer received by phone or e-mail")
async def record_offer(rfq_id: str, payload: RecordedOfferIn,
                       ctx: Context = Depends(require("offer:verify"))):
    """Write the offer a supplier gave verbally, through the same rules a parsed reply passes.

    `offer:verify` is the authority: this is the same act as confirming the numbers in the
    verification drawer, only the source is a person who read them out instead of a message the
    parser read. Nothing is sent to the supplier and no award follows from it.
    """
    rfq = await _tenant_rfq(ctx, rfq_id)
    supplier = (await ctx.session.execute(
        select(Supplier).where(Supplier.id == payload.supplier_id, Supplier.tenant_id == ctx.tenant_id)
    )).scalar_one_or_none()
    if supplier is None:
        raise NotFound("Supplier not found.")
    offer = await offers.record_offer(
        ctx.session, ctx.tenant, rfq, supplier=supplier,
        quoted_lines=[line.model_dump() for line in payload.lines],
        currency=payload.currency, incoterm=payload.incoterm, payment_terms=payload.payment_terms,
        lead_time_days=payload.lead_time_days, validity_days=payload.validity_days,
        moq=payload.moq, notes=payload.notes,
        tax_registration_no=payload.tax_registration_no,
        commercial_registry_no=payload.commercial_registry_no,
        actor_id=ctx.user_id,
    )
    invitation = (await ctx.session.execute(
        select(RFQSupplier).where(RFQSupplier.rfq_id == rfq.id, RFQSupplier.supplier_id == supplier.id)
    )).scalar_one()
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="offer.recorded", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="offer", entity_id=offer.id,
                after={"rfq_id": rfq.id, "supplier_id": supplier.id, "currency": offer.currency,
                       "subtotal": str(offer.subtotal), "lines": len(payload.lines),
                       "rfq_status": rfq.status, "invitation_status": invitation.status,
                       "tax_registration_no": supplier.vat_id,
                       "commercial_registry_no": supplier.commercial_registry_no},
                ip=ctx.ip, request_id=ctx.request_id)
    await ctx.session.commit()
    lines = list((await ctx.session.execute(
        select(OfferLine).where(OfferLine.offer_id == offer.id).order_by(OfferLine.created_at)
    )).scalars().all())
    return {
        "id": offer.id, "rfq_id": rfq.id, "supplier_id": supplier.id, "supplier_name": supplier.name,
        "status": offer.status, "currency": offer.currency, "subtotal": str(offer.subtotal),
        "total_base": str(offer.total_base), "incoterm": offer.incoterm,
        "payment_terms": offer.payment_terms, "lead_time_days": offer.lead_time_days,
        "validity_date": offer.validity_date, "rfq_status": rfq.status,
        "invitation_status": invitation.status,
        "tax_registration_no": supplier.vat_id,
        "commercial_registry_no": supplier.commercial_registry_no,
        "lines": [{"rfq_line_id": line.rfq_line_id, "unit_price": str(line.unit_price),
                   "quantity": str(line.quantity), "uom": line.uom,
                   "line_total": str(line.line_total)} for line in lines],
    }


class DispatchIn(BaseModel):
    channels: dict[str, str] = Field(default_factory=dict)


@router.post("/rfqs/{rfq_id}/dispatch", summary="Send the RFQ to invited suppliers (email/WhatsApp/web link)")
async def dispatch(rfq_id: str, payload: DispatchIn | None = Body(default=None),
                   ctx: Context = Depends(require("rfq:send"))):
    rfq = await _tenant_rfq(ctx, rfq_id)
    if rfq.status in {"closed", "cancelled"}:
        raise Conflict("This RFQ is closed.")
    channels = payload.channels if payload else None
    result = await dispatch_rfq(ctx.session, ctx.tenant, rfq, channels=channels, actor_id=ctx.user_id)
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="rfq.dispatched", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="rfq", entity_id=rfq.id,
                after={"sent": result["sent"], "results": result["results"]}, ip=ctx.ip,
                request_id=ctx.request_id)
    await ctx.session.commit()
    return result


@router.get("/rfqs/{rfq_id}/preview", summary="Template preview (AR/EN) before sending")
async def preview(rfq_id: str, ctx: Context = Depends(require("rfq:read")), locale: str = "ar"):
    rfq = await _tenant_rfq(ctx, rfq_id)
    rfq_lines = list((await ctx.session.execute(
        select(RFQLine).where(RFQLine.rfq_id == rfq.id).order_by(RFQLine.line_no)
    )).scalars().all())
    template = await pick_template(ctx.session, ctx.tenant, "rfq_invitation", "email", locale)
    context = {
        "rfq_code": rfq.code, "title": rfq.title, "supplier_name": "{{supplier_name}}",
        "tenant_name": ctx.tenant.name, "buyer_name": ctx.user.full_name,
        "quantity_summary": "; ".join(f"{line.quantity} {line.uom} {line.description}" for line in rfq_lines),
        "deadline": rfq.deadline.strftime("%Y-%m-%d") if rfq.deadline else "",
        "incoterm": rfq.incoterm, "delivery_location": rfq.delivery_location or "Buyer premises",
        "payment_terms": rfq.payment_terms, "web_form_url": "{{web_form_url}}",
    }
    return {"locale": locale, "subject": render_template(template.subject if template else "", context),
            "body": render_template(template.body if template else "", context),
            "template_id": template.id if template else None}


@router.post("/rfqs/{rfq_id}/reminders", summary="Run the reminder cadence for this RFQ")
async def reminders(rfq_id: str, ctx: Context = Depends(require("rfq:send"))):
    rfq = await _tenant_rfq(ctx, rfq_id)
    # Scoped to this RFQ: the tenant-wide sweep belongs to the scheduler, and a reminder for one request
    # must not message the suppliers of every other one (or close the expired ones).
    result = await send_reminders(ctx.session, ctx.tenant, rfq_id=rfq.id)
    await ctx.session.commit()
    return result


@router.post("/rfqs/{rfq_id}/close", summary="Close an RFQ")
async def close(rfq_id: str, ctx: Context = Depends(require("rfq:cancel"))):
    rfq = await _tenant_rfq(ctx, rfq_id)
    await close_rfq(ctx.session, rfq, ctx.user_id, "manual")
    # Commitment control: a cancelled request must not keep holding a reservation.
    from app.db.models.entities import PurchaseRequisition
    from app.services import budget as budget_service

    released = None
    # Closed or cancelled: either way the request is no longer buying, so its reservation goes back.
    if rfq.status in {"cancelled", "closed"} and rfq.pr_id:
        pr = (await ctx.session.execute(
            select(PurchaseRequisition).where(PurchaseRequisition.id == rfq.pr_id))).scalar_one_or_none()
        if pr:
            released = await budget_service.release_document(
                ctx.session, ctx.tenant, cost_center_id=pr.cost_center_id,
                category_code=pr.category_code, ref_type="requisition", ref_id=pr.id,
                actor_id=ctx.user_id, reason=f"requisition released by cancelling {rfq.code}")
            await audit(ctx.session, tenant_id=ctx.tenant_id, action="budget.released_on_cancel",
                        actor_id=ctx.user_id, actor_label=ctx.user.email, entity_type="purchase_requisition",
                        entity_id=pr.id, after=released)
    await ctx.session.commit()
    return {"ok": True, "status": rfq.status, "budget_release": released}


# ------------------------------------------------------------------ templates
@router.get("/templates", summary="Message templates (per channel and locale)")
async def templates(ctx: Context = Depends(require("rfq:read")), channel: str | None = None):
    query = select(MessageTemplate).where(MessageTemplate.tenant_id == ctx.tenant_id)
    if channel:
        query = query.where(MessageTemplate.channel == channel)
    rows = list((await ctx.session.execute(query.order_by(MessageTemplate.code))).scalars().all())
    return {"items": [{"id": t.id, "code": t.code, "channel": t.channel, "locale": t.locale,
                       "name": t.name, "subject": t.subject, "body": t.body,
                       "whatsapp_template_name": t.whatsapp_template_name, "version": t.version,
                       "is_active": t.is_active} for t in rows]}


class TemplateIn(BaseModel):
    code: str
    channel: str
    locale: str = "ar"
    name: str
    subject: str = ""
    body: str
    whatsapp_template_name: str = ""


@router.post("/templates", status_code=201, summary="Create or version a template")
async def create_template(payload: TemplateIn, ctx: Context = Depends(require("admin:templates"))):
    previous = (await ctx.session.execute(
        select(MessageTemplate).where(MessageTemplate.tenant_id == ctx.tenant_id,
                                      MessageTemplate.code == payload.code,
                                      MessageTemplate.channel == payload.channel,
                                      MessageTemplate.locale == payload.locale)
    )).scalars().all()
    version = max((t.version for t in previous), default=0) + 1
    for row in previous:
        row.is_active = False
    template = MessageTemplate(tenant_id=ctx.tenant_id, version=version, **payload.model_dump())
    ctx.session.add(template)
    await ctx.session.flush()
    await ctx.session.commit()
    return {"id": template.id, "version": version}


# ------------------------------------------------------------------ messages & simulated replies
@router.get("/rfqs/{rfq_id}/messages", summary="Thread timeline for an RFQ (all suppliers)")
async def rfq_messages(rfq_id: str, ctx: Context = Depends(require("rfq:read")),
                       supplier_id: str | None = None):
    await _tenant_rfq(ctx, rfq_id)
    query = select(ChannelMessage).where(ChannelMessage.rfq_id == rfq_id)
    if supplier_id:
        query = query.where(ChannelMessage.supplier_id == supplier_id)
    rows = list((await ctx.session.execute(query.order_by(ChannelMessage.created_at))).scalars().all())
    return {"items": [{
        "id": m.id, "supplier_id": m.supplier_id, "direction": m.direction, "channel": m.channel,
        "author_type": m.author_type, "status": m.status, "subject": m.subject, "body": m.body,
        "body_ar": m.body_ar, "created_at": m.created_at,
        # The transport's answer, not the intent: `delivery_status` is what the inbox prints, and the
        # attempt says which server took it or why nothing was sent.
        "delivery_status": m.delivery_status,
        "sent_at": m.sent_at.isoformat() if m.sent_at else None,
        "provider_message_id": m.provider_message_id,
        "delivery": (m.extra or {}).get("delivery", {}),
    } for m in rows]}


class MessageIn(BaseModel):
    supplier_id: str
    subject: str
    body: str
    channel: str = Field("email", pattern="^(email|whatsapp|web_form|phone)$")


@router.post("/rfqs/{rfq_id}/messages", summary="Send a manual message to a supplier")
async def post_message(rfq_id: str, payload: MessageIn, ctx: Context = Depends(require("negotiation:send"))):
    rfq = await _tenant_rfq(ctx, rfq_id)
    supplier = (await ctx.session.execute(
        select(Supplier).where(Supplier.id == payload.supplier_id, Supplier.tenant_id == ctx.tenant_id)
    )).scalar_one_or_none()
    if not supplier:
        raise NotFound("Supplier not found.")
    result = await send_message(ctx.session, ctx.tenant, rfq=rfq, supplier=supplier,
                                subject=payload.subject, body=payload.body, channel=payload.channel,
                                author_type="user", author_id=ctx.user_id)
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="message.sent", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="rfq", entity_id=rfq.id,
                after={"supplier_id": supplier.id, "ok": result.get("ok"), "channel": payload.channel},
                ip=ctx.ip, request_id=ctx.request_id)
    await ctx.session.commit()
    return result


def _sample_pdf(supplier_name: str, price: str, lead: int, currency: str) -> bytes:
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4)
    pdf.setFont("Helvetica-Bold", 13)
    pdf.drawString(40, 800, f"{supplier_name} - Quotation")
    pdf.setFont("Helvetica", 10)
    pdf.drawString(40, 775, "Dear Procurement team,")
    pdf.drawString(40, 755, f"Unit price: {price} {currency} per ton")
    pdf.drawString(40, 740, f"Lead time: {lead} days")
    pdf.drawString(40, 725, "Validity: 14 days")
    pdf.drawString(40, 710, "Payment terms: Net 30")
    pdf.drawString(40, 695, "Incoterm: DAP Cairo")
    pdf.drawString(40, 670, "Quantity: 500 ton rebar 12mm")
    pdf.showPage()
    pdf.save()
    return buffer.getvalue()


def _sample_excel(supplier_name: str, price: str, currency: str) -> bytes:
    import openpyxl

    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.append([f"{supplier_name} quotation", "", "", ""])
    sheet.append(["Description", "Quantity", "Unit", "Unit price"])
    sheet.append(["Rebar 12mm B420D", 500, "ton", float(price)])
    sheet.append(["", "", "Currency", currency])
    sheet.append(["", "", "Lead time", "18 days"])
    sheet.append(["", "", "Validity", "21 days"])
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


class SimulateReplyIn(BaseModel):
    supplier_id: str
    kind: str = Field("text", pattern="^(text|pdf|excel|whatsapp|voice_note)$")
    unit_price: str | None = None
    lead_time_days: int = 21


@router.post("/rfqs/{rfq_id}/simulate-reply", summary="Inject a supplier reply through the real parsing pipeline")
async def simulate_reply(rfq_id: str, payload: SimulateReplyIn, ctx: Context = Depends(require("offer:verify"))):
    """Uses the configured adapters (Fake by default). Identical code path to a real webhook."""
    rfq = await _tenant_rfq(ctx, rfq_id)
    supplier = (await ctx.session.execute(
        select(Supplier).where(Supplier.id == payload.supplier_id, Supplier.tenant_id == ctx.tenant_id)
    )).scalar_one_or_none()
    if not supplier:
        raise NotFound("Supplier not found.")
    base_price = numbers.parse_decimal(payload.unit_price) if payload.unit_price else Decimal("21500")
    if base_price is None or base_price <= 0:
        raise ValidationFailed("unit_price must be a positive number.")
    if base_price >= numbers.MAX_AMOUNT:
        raise ValidationFailed("unit_price is out of range.")
    attachments: list[tuple[str, bytes]] = []
    if payload.kind == "pdf":
        attachments.append(("quotation.pdf", _sample_pdf(supplier.name, str(base_price), payload.lead_time_days,
                                                         rfq.currency)))
        body = f"Please find our quotation attached.\nSupplier: {supplier.name}\nRFQ: {rfq.code}"
        channel = "email"
    elif payload.kind == "excel":
        attachments.append(("quotation.xlsx", _sample_excel(supplier.name, str(base_price), rfq.currency)))
        body = f"Attached our price list.\nRFQ: {rfq.code}"
        channel = "email"
    elif payload.kind == "whatsapp":
        body = (f"أهلاً، بخصوص طلب عرض السعر {rfq.code}: سعر الطن {base_price} {rfq.currency}، "
                f"التسليم خلال {payload.lead_time_days} يوم، العرض صالح 14 يوم، الدفع Net 30.")
        channel = "whatsapp"
    else:
        body = (f"Quotation for {rfq.code}\nUnit price: {base_price} {rfq.currency} per ton\n"
                f"Lead time: {payload.lead_time_days} days\nValidity: 14 days\nPayment terms: Net 30\n"
                "Incoterm: DAP")
        channel = "email"
    # Reply as the supplier's real contact address so the inbound matcher behaves exactly as it
    # does for a live email/webhook (no special cases for simulated traffic).
    from app.services.suppliers import contact_pii, primary_contact

    contact = await primary_contact(ctx.session, ctx.tenant, supplier.id)
    sender = ""
    if contact:
        sender, _phone = await contact_pii(ctx.session, ctx.tenant, contact)
    inbound = InboundMessage(channel=channel, external_id=f"sim-{supplier.id[:8]}-{payload.kind}",
                             sender=sender or f"sales@{supplier.domain or 'supplier.example'}",
                             subject=f"RFQ {rfq.code}", body=body)
    result = await ingest_inbound(ctx.session, ctx.tenant, inbound, attachment_payloads=attachments)
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="reply.simulated", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="rfq", entity_id=rfq.id,
                after={"supplier_id": supplier.id, "kind": payload.kind, "matched": result.get("matched")},
                ip=ctx.ip, request_id=ctx.request_id)
    await ctx.session.commit()
    return result
