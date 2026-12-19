"""The approval chain as a person sees it: the inbox, decisions, delegation and escalation.

Split out of `app/api/v1/rfq.py`, which held the RFQ lifecycle, the extraction queue, the
comparison surface, the approval inbox and the voice calls in one 1,235-line module. The routes,
their order and their handlers are unchanged; only the file each one lives in changed.
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.deps import Context, require
from app.api.v1.rfq_common import _tenant_rfq
from app.core.errors import NotFound, ValidationFailed
from app.db.models.entities import (
    RFQ,
    Approval,
)
from app.services import numbers
from app.services.approval import award_commitment, escalate_overdue, offers_for_award, request_approval
from app.services.approval import decide as approval_decide
from app.services.approval import delegate as approval_delegate
from app.services.audit import audit

log = logging.getLogger("procureai.api.approvals")
router = APIRouter(tags=["rfq"])


@router.get("/approvals", summary="Approval inbox")
async def approvals(ctx: Context = Depends(require("approval:read")), status: str | None = None):
    query = select(Approval).where(Approval.tenant_id == ctx.tenant_id)
    if status:
        query = query.where(Approval.status == status)
    rows = list((await ctx.session.execute(
        query.order_by(Approval.created_at.desc()).limit(100)
    )).scalars().all())
    # The inbox used to run two queries per row (the RFQ, then its chain). Both are batched: one query for
    # the page's RFQs, one for every approval belonging to them.
    rfq_ids = {row.rfq_id for row in rows}
    rfqs = {r.id: r for r in (await ctx.session.execute(
        select(RFQ).where(RFQ.id.in_(rfq_ids or {""}), RFQ.tenant_id == ctx.tenant_id)
    )).scalars().all()}
    chains: dict[str, list[Approval]] = {}
    for row in (await ctx.session.execute(
        select(Approval).where(Approval.tenant_id == ctx.tenant_id,
                               Approval.rfq_id.in_(rfq_ids or {""}))
        .order_by(Approval.rfq_id, Approval.step_no)
    )).scalars().all():
        chains.setdefault(row.rfq_id, []).append(row)
    out = []
    for row in rows:
        rfq = rfqs.get(row.rfq_id)
        chain = chains.get(row.rfq_id, [])
        out.append({
            "id": row.id, "rfq_id": row.rfq_id, "rfq_code": rfq.code if rfq else "",
            "rfq_title": rfq.title if rfq else "", "step_no": row.step_no,
            "status": row.status, "approver_role": row.approver_role,
            "amount": str(row.amount), "currency": row.currency, "due_at": row.due_at,
            "created_at": row.created_at, "offer_id": row.offer_id,
            # The administrator decides any step (Mo's decision: the chain never stalls waiting for a
            # second approver), so the button is offered to it on every step. A delegated approver is
            # not offered the button: `can_decide` reads the step's role, and the delegation path is
            # `POST /approvals/{id}/decide`, which the service accepts for the delegate. Mirroring the
            # whole authority rule here would make two copies of it, and two copies are how they drift.
            "can_decide": row.status == "pending" and (
                row.approver_role in (ctx.user.roles or [])
                or bool(getattr(ctx.user, "is_superadmin", False))
                or "admin" in (ctx.user.roles or [])
            ),
            "chain": [{"step_no": a.step_no, "role": a.approver_role, "status": a.status,
                       "decided_at": a.decided_at} for a in chain],
        })
    return {"items": out}


class DecisionIn(BaseModel):
    decision: str = Field(pattern="^(approve|reject|request_revision|split_award)$")
    comment: str = ""
    split: list[dict] = Field(default_factory=list)


@router.post("/approvals/{approval_id}/decide", summary="Approve / reject / request revision / split award")
async def decide(approval_id: str, payload: DecisionIn, ctx: Context = Depends(require("approval:decide"))):
    approval = (await ctx.session.execute(
        select(Approval).where(Approval.id == approval_id, Approval.tenant_id == ctx.tenant_id)
    )).scalar_one_or_none()
    if not approval:
        raise NotFound("Approval not found.")
    if payload.decision == "split_award" and not payload.split:
        raise ValidationFailed("Split award requires at least one {offer_id, share} entry.")
    # Authority (role, segregation of duties, the approver's own limit) is enforced inside the
    # service so every caller passes through it. There is no administrator bypass here.
    result = await approval_decide(ctx.session, ctx.tenant, approval, decision=payload.decision,
                                   comment=payload.comment, user=ctx.user,
                                   split=payload.split if payload.decision == "split_award" else None)
    if not result.get("ok"):
        # A refusal (or a second decision on an already-decided step) must not look like success.
        codes = result.get("codes") or []
        raise ValidationFailed(result.get("error") or "This approval can no longer be decided.",
                               code=codes[0].lower() if codes else "approval_refused",
                               extra={"refusal_codes": codes})
    await audit(ctx.session, tenant_id=ctx.tenant_id, action=f"approval.{payload.decision}",
                actor_id=ctx.user_id, actor_label=ctx.user.email, entity_type="approval",
                entity_id=approval.id, after={"result": result, "comment": payload.comment}, ip=ctx.ip,
                request_id=ctx.request_id)
    await ctx.session.commit()
    return result


class DelegateIn(BaseModel):
    to_user_id: str
    comment: str = ""


@router.post("/approvals/{approval_id}/delegate", summary="Delegate an approval")
async def delegate(approval_id: str, payload: DelegateIn, ctx: Context = Depends(require("approval:delegate"))):
    approval = (await ctx.session.execute(
        select(Approval).where(Approval.id == approval_id, Approval.tenant_id == ctx.tenant_id)
    )).scalar_one_or_none()
    if not approval:
        raise NotFound("Approval not found.")
    result = await approval_delegate(ctx.session, ctx.tenant, approval, payload.to_user_id, ctx.user,
                                     payload.comment)
    if not result.get("ok"):
        raise ValidationFailed(result.get("error") or "This approval cannot be delegated.",
                               code="approval_delegate_not_eligible")
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="approval.delegated", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="approval", entity_id=approval.id,
                after={"delegated_to": payload.to_user_id, "comment": payload.comment}, ip=ctx.ip,
                request_id=ctx.request_id)
    await ctx.session.commit()
    return result


class RequestApprovalIn(BaseModel):
    offer_ids: list[str] = Field(min_length=1)
    #: Deprecated. The amount is derived from the named offers' `total_base` — the field the award writes
    #: onto the purchase order. A value that disagrees with the derived one is refused, so an older client
    #: cannot authorise a different number from the one the award records.
    amount: str | None = None
    split: list[dict] = Field(default_factory=list)


@router.post("/rfqs/{rfq_id}/request-approval", summary="Start the multi-level approval chain")
async def start_approval(rfq_id: str, payload: RequestApprovalIn,
                         ctx: Context = Depends(require("comparison:read", "rfq:update"))):
    rfq = await _tenant_rfq(ctx, rfq_id)
    declared = numbers.parse_decimal(payload.amount) if payload.amount else None
    if declared is not None and abs(declared) >= numbers.MAX_AMOUNT:
        raise ValidationFailed("amount is out of range.")
    if declared is None:
        # No amount from the client: the chain approves what the named offers commit, which is the same
        # number the award will check itself against.
        offers, _foreign = await offers_for_award(ctx.session, ctx.tenant, rfq, payload.offer_ids)
        # A split award commits the shares, not the whole quotes: deriving the amount from the full
        # offers would refuse the very amount the award will record.
        shares = {str(entry.get("offer_id")): numbers.parse_decimal(entry.get("share"))
                  for entry in payload.split if entry.get("offer_id") and entry.get("share")}
        declared = await award_commitment(ctx.session, ctx.tenant, rfq, offers,
                                          {k: v for k, v in shares.items() if v is not None} or None)
    approvals_rows = await request_approval(ctx.session, ctx.tenant, rfq, offer_ids=payload.offer_ids,
                                            amount=declared, requested_by=ctx.user_id,
                                            split=payload.split)
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="approval.requested", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="rfq", entity_id=rfq.id,
                after={"amount": str(approvals_rows[0].amount if approvals_rows else ""),
                       "declared_amount": str(declared) if declared is not None else None,
                       "steps": len(approvals_rows)}, ip=ctx.ip, request_id=ctx.request_id)
    await ctx.session.commit()
    return {"approvals": [{"id": a.id, "step": a.step_no, "role": a.approver_role} for a in approvals_rows]}


@router.post("/approvals/escalate", summary="Run SLA escalation for overdue approvals")
async def escalate(ctx: Context = Depends(require("approval:decide"))):
    count = await escalate_overdue(ctx.session, ctx.tenant)
    await ctx.session.commit()
    return {"escalated": count}
