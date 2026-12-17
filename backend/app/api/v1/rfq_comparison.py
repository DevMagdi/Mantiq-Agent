"""What the offers add up to: comparison, recommendation, negotiation policy and the timeline.

Split out of `app/api/v1/rfq.py`, which held the RFQ lifecycle, the extraction queue, the
comparison surface, the approval inbox and the voice calls in one 1,235-line module. The routes,
their order and their handlers are unchanged; only the file each one lives in changed.
"""
from __future__ import annotations

import logging
import math
from decimal import Decimal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.deps import Context, require
from app.api.v1.rfq_common import _tenant_rfq
from app.core.errors import Conflict, NotFound, ValidationFailed
from app.db.models.entities import (
    NegotiationMessage,
    Offer,
    Supplier,
)
from app.services import comparison, negotiation, numbers
from app.services.audit import audit
from app.services.rfq import (
    mark_negotiating,
)

log = logging.getLogger("procureai.api.rfq_comparison")
router = APIRouter(tags=["rfq"])


@router.get("/rfqs/{rfq_id}/comparison", summary="Offer comparison matrix with TCO and weighted scores")
async def comparison_matrix(rfq_id: str, ctx: Context = Depends(require("comparison:read"))):
    rfq = await _tenant_rfq(ctx, rfq_id)
    return await comparison.build_matrix(ctx.session, ctx.tenant, rfq)


@router.put("/rfqs/{rfq_id}/weights", summary="Set comparison weights for this RFQ")
async def set_weights(rfq_id: str, weights: dict[str, float], ctx: Context = Depends(require("rfq:update"))):
    rfq = await _tenant_rfq(ctx, rfq_id)
    if not weights:
        raise ValidationFailed("Provide at least one comparison weight.")
    # `{"price": 2.0, "lead_time": -1.0}` sums to 1.0 and passed the sum check while scoring a slower
    # delivery as better. A weight is a share of the score, so it is non-negative and finite.
    if any((not math.isfinite(value)) or value < 0 for value in weights.values()):
        raise ValidationFailed("Every weight must be a non-negative, finite number.")
    if abs(sum(weights.values()) - 1.0) > 0.05:
        raise ValidationFailed("Weights must sum to 1.0 (±0.05).")
    await comparison.update_weights(ctx.session, rfq, weights)
    await ctx.session.commit()
    return {"weights": rfq.scoring_weights}


@router.post("/rfqs/{rfq_id}/recommend", summary="Top-3 recommendation with traceable justification")
async def recommend(rfq_id: str, ctx: Context = Depends(require("comparison:read", "rfq:update"))):
    rfq = await _tenant_rfq(ctx, rfq_id)
    result = await comparison.recommend(ctx.session, ctx.tenant, rfq, actor_id=ctx.user_id)
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="comparison.recommended", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="rfq", entity_id=rfq.id,
                after={"recommended": len(result.get("recommended", []))}, ip=ctx.ip,
                request_id=ctx.request_id)
    await ctx.session.commit()
    return result


@router.get("/benchmark", summary="Price history and anonymised benchmark for an item")
async def benchmark(ctx: Context = Depends(require("offer:read")), item_key: str = Query(...)):
    return await comparison.benchmark_for(ctx.session, ctx.tenant_id, item_key)


# ------------------------------------------------------------------ negotiation
class PolicyIn(BaseModel):
    supplier_id: str | None = None
    target_price: str
    walkaway_price: str
    max_rounds: int = Field(3, ge=1, le=10)
    allowed_concessions: list[str] = Field(default_factory=lambda: ["nothing"])
    tone: str = "professional"
    mode: str = Field("draft_only", pattern="^(draft_only|semi_auto|auto)$")
    value_threshold: str = "0"
    currency: str = "EGP"
    notes: str = ""


@router.put("/rfqs/{rfq_id}/policy", summary="Create a versioned negotiation policy")
async def put_policy(rfq_id: str, payload: PolicyIn, ctx: Context = Depends(require("negotiation:policy"))):
    rfq = await _tenant_rfq(ctx, rfq_id)
    try:
        target = numbers.bounded(numbers.parse_decimal(payload.target_price), numbers.MAX_AMOUNT,
                                 field="target_price")
        walkaway = numbers.bounded(numbers.parse_decimal(payload.walkaway_price), numbers.MAX_AMOUNT,
                                   field="walkaway_price")
        threshold = numbers.bounded(numbers.parse_decimal(payload.value_threshold) or Decimal("0"),
                                    numbers.MAX_AMOUNT, field="value_threshold")
    except ValueError as exc:
        raise ValidationFailed(str(exc)) from exc
    if not target or not walkaway:
        raise ValidationFailed("target_price and walkaway_price must be numeric.")
    if walkaway < target:
        raise ValidationFailed("walkaway_price must be greater than or equal to target_price.")
    if payload.mode in {"semi_auto", "auto"} and "negotiation:auto" not in ctx.permissions:
        raise ValidationFailed("Your role cannot enable semi-auto or auto negotiation.")
    policy = await negotiation.upsert_policy(
        ctx.session, ctx.tenant, rfq=rfq, supplier_id=payload.supplier_id, target_price=target,
        walkaway_price=walkaway, max_rounds=payload.max_rounds,
        allowed_concessions=payload.allowed_concessions, tone=payload.tone, mode=payload.mode,
        value_threshold=threshold,
        currency=payload.currency, notes=payload.notes, created_by=ctx.user_id,
    )
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="negotiation.policy_set", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="negotiation_policy", entity_id=policy.id,
                after=payload.model_dump(), ip=ctx.ip, request_id=ctx.request_id)
    await ctx.session.commit()
    return {"id": policy.id, "version": policy.version, "mode": policy.mode}


@router.get("/rfqs/{rfq_id}/policy", summary="Active negotiation policy")
async def get_policy(rfq_id: str, ctx: Context = Depends(require("negotiation:read")),
                     supplier_id: str | None = None):
    rfq = await _tenant_rfq(ctx, rfq_id)
    policy = await negotiation.policy_for(ctx.session, ctx.tenant, rfq, supplier_id)
    if not policy:
        return {"policy": None}
    return {"policy": {
        "id": policy.id, "target_price": str(policy.target_price), "walkaway_price": str(policy.walkaway_price),
        "max_rounds": policy.max_rounds, "allowed_concessions": policy.allowed_concessions,
        "mode": policy.mode, "value_threshold": str(policy.value_threshold), "tone": policy.tone,
        "currency": policy.currency, "version": policy.version,
    }}


class DraftIn(BaseModel):
    supplier_id: str
    offer_id: str
    round_no: int = 1
    concession: str | None = None
    send: bool = False


@router.post("/rfqs/{rfq_id}/negotiate", summary="Draft (and optionally send) a policy-checked counter-offer")
async def negotiate(rfq_id: str, payload: DraftIn, ctx: Context = Depends(require("negotiation:draft"))):
    rfq = await _tenant_rfq(ctx, rfq_id)
    supplier = (await ctx.session.execute(
        select(Supplier).where(Supplier.id == payload.supplier_id, Supplier.tenant_id == ctx.tenant_id)
    )).scalar_one_or_none()
    if not supplier:
        raise NotFound("Supplier not found.")
    offer = (await ctx.session.execute(
        select(Offer).where(Offer.id == payload.offer_id, Offer.tenant_id == ctx.tenant_id)
    )).scalar_one_or_none()
    if not offer:
        raise NotFound("Offer not found.")
    policy = await negotiation.policy_for(ctx.session, ctx.tenant, rfq, payload.supplier_id)
    if not policy:
        raise Conflict("Define a negotiation policy before drafting counter-offers.")
    if payload.send and "negotiation:send" not in ctx.permissions:
        raise ValidationFailed("Your role cannot send negotiation messages.")
    result = await negotiation.draft_counter_offer(
        ctx.session, ctx.tenant, rfq=rfq, supplier=supplier, offer=offer, policy=policy,
        round_no=payload.round_no, concession=payload.concession, actor_id=ctx.user_id,
        send_requested=payload.send,
    )
    await mark_negotiating(ctx.session, rfq, ctx.user_id)
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="negotiation.drafted", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="negotiation_message", entity_id=result["message_id"],
                after={"decision": result["decision"], "status": result["status"],
                       "leaks": result["leak_violations"]}, ip=ctx.ip, request_id=ctx.request_id)
    await ctx.session.commit()
    return result


@router.post("/negotiations/{message_id}/send", summary="Send an approved draft (re-validated at send time)")
async def send_draft(message_id: str, ctx: Context = Depends(require("negotiation:send"))):
    message = (await ctx.session.execute(
        select(NegotiationMessage).where(NegotiationMessage.id == message_id,
                                         NegotiationMessage.tenant_id == ctx.tenant_id)
    )).scalar_one_or_none()
    if not message:
        raise NotFound("Negotiation message not found.")
    if message.status not in {"draft", "blocked"}:
        raise Conflict(f"Message is '{message.status}' and cannot be sent.")
    result = await negotiation.approve_and_send_draft(ctx.session, ctx.tenant, message, ctx.user_id)
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="negotiation.sent", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="negotiation_message", entity_id=message.id,
                after={"ok": result.get("ok")}, ip=ctx.ip, request_id=ctx.request_id)
    await ctx.session.commit()
    return result


@router.get("/rfqs/{rfq_id}/suppliers/{supplier_id}/timeline", summary="Negotiation timeline + reasoning")
async def timeline(rfq_id: str, supplier_id: str, ctx: Context = Depends(require("negotiation:read"))):
    await _tenant_rfq(ctx, rfq_id)
    return await negotiation.timeline(ctx.session, ctx.tenant_id, rfq_id, supplier_id)
