"""Requirement intake and master-data endpoints (FR-IN-1..7, FR-SUP-1..6)."""
from __future__ import annotations

import logging
from datetime import UTC, datetime

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select

from app.api.deps import Context, require, require_any
from app.core.errors import Conflict, NotFound, ValidationFailed
from app.db.models.entities import (
    ClarificationQuestion,
    PRLine,
    PurchaseRequisition,
    TaxonomyNode,
    User,
)
from app.services import intake
from app.services.audit import audit
from app.services.common import notify

log = logging.getLogger("procureai.api.intake")
router = APIRouter(tags=["intake"])


# ------------------------------------------------------------------ clarifications & normalization
class AnswerIn(BaseModel):
    answer: str | None = None
    waive: bool = False


@router.post("/requests/{pr_id}/clarifications/{question_id}/answer", summary="Answer or waive a clarification")
async def answer_clarification(pr_id: str, question_id: str, payload: AnswerIn,
                               ctx: Context = Depends(require("pr:update"))):
    question = (await ctx.session.execute(
        select(ClarificationQuestion).where(ClarificationQuestion.id == question_id,
                                            ClarificationQuestion.tenant_id == ctx.tenant_id,
                                            ClarificationQuestion.pr_id == pr_id)
    )).scalar_one_or_none()
    if not question:
        raise NotFound("Question not found.")
    if not payload.waive and not payload.answer:
        raise ValidationFailed("Provide an answer or waive the question.")
    await intake.answer_clarification(ctx.session, ctx.tenant, question, answer=payload.answer,
                                      waived=payload.waive, user_id=ctx.user_id)
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="pr.clarification_answered",
                actor_id=ctx.user_id, actor_label=ctx.user.email, entity_type="clarification_question",
                entity_id=question.id, after={"status": question.status}, ip=ctx.ip,
                request_id=ctx.request_id)
    await ctx.session.commit()
    return {"ok": True, "status": question.status}


class NormalizeIn(BaseModel):
    taxonomy_code: str


@router.post("/requests/{pr_id}/lines/{line_id}/normalize", summary="Confirm/correct item normalization")
async def normalize_line_endpoint(pr_id: str, line_id: str, payload: NormalizeIn,
                                  ctx: Context = Depends(require_any("pr:update", "pr:verify"))):
    line = (await ctx.session.execute(
        select(PRLine).where(PRLine.id == line_id, PRLine.pr_id == pr_id, PRLine.tenant_id == ctx.tenant_id)
    )).scalar_one_or_none()
    if not line:
        raise NotFound("Line not found.")
    node = (await ctx.session.execute(
        select(TaxonomyNode).where(TaxonomyNode.code == payload.taxonomy_code)
    )).scalar_one_or_none()
    if not node:
        raise ValidationFailed("Unknown taxonomy code.")
    await intake.confirm_line_normalization(ctx.session, ctx.tenant, line, payload.taxonomy_code, ctx.user)
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="pr.line_normalized", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="pr_line", entity_id=line.id,
                after={"taxonomy_code": payload.taxonomy_code})
    await ctx.session.commit()
    return {"ok": True, "taxonomy_code": line.taxonomy_code}


@router.post("/requests/{pr_id}/submit", summary="Mark a requisition ready for RFQ creation")
async def submit_pr(pr_id: str, ctx: Context = Depends(require("pr:update"))):
    pr = (await ctx.session.execute(
        select(PurchaseRequisition).where(PurchaseRequisition.id == pr_id,
                                          PurchaseRequisition.tenant_id == ctx.tenant_id)
    )).scalar_one_or_none()
    if not pr:
        raise NotFound("Requisition not found.")
    open_questions = list((await ctx.session.execute(
        select(ClarificationQuestion).where(ClarificationQuestion.pr_id == pr.id,
                                            ClarificationQuestion.status == "open")
    )).scalars().all())
    if open_questions:
        raise ValidationFailed("Resolve or waive all clarification questions before creating an RFQ.",
                               extra={"open_questions": [q.field for q in open_questions]})
    # Commitment control: the requisition's money is decided here, once, and the decision is audited
    # whether it allows or refuses. It used to be skipped whenever the estimate was missing or zero,
    # which made "no estimate" a way to spend without a decision. With enforcement off for this
    # tenant nothing is refused and the decision says so in the response; with it on, an uncoded,
    # unpriced or over-cap requisition is refused with the numbers and the remedies that fix it.
    from app.api.v1.budget import refusal as budget_refusal
    from app.services import budget as budget_service

    try:
        budget_decision = await budget_service.commit_document(
            ctx.session, ctx.tenant, ref_type="requisition", ref_id=pr.id,
            amount=pr.total_estimate, currency=pr.currency,
            cost_center_id=pr.cost_center_id, category_code=pr.category_code,
            actor_type="user", actor_id=ctx.user_id, reason=f"requisition {pr.code}",
            label=f"requisition {pr.code}",
        )
    except budget_service.BudgetRefused as refused:
        await audit(ctx.session, tenant_id=ctx.tenant_id, action="budget.requisition_refused",
                    actor_id=ctx.user_id, actor_label=ctx.user.email, entity_type="purchase_requisition",
                    entity_id=pr.id, after={"pr_id": pr.id, "code": refused.code,
                                            "detail": budget_service.jsonable(refused.detail)})
        await ctx.session.commit()
        raise budget_refusal(refused) from refused
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="budget.requisition_checked",
                actor_id=ctx.user_id, actor_label=ctx.user.email, entity_type="budget",
                entity_id=budget_decision.get("budget") or pr.id,
                after={"pr_id": pr.id, "decision": budget_service.jsonable(budget_decision),
                       "mode": budget_decision.get("mode")})
    pr.status = "ready"
    pr.clarification_resolved = True
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="pr.submitted", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="purchase_requisition", entity_id=pr.id)
    await ctx.session.commit()
    # The decision travels with the answer: a screen that says "submitted" without saying whether the
    # money was checked is the state this branch exists to remove.
    return {"ok": True, "status": pr.status,
            "budget": budget_service.jsonable(budget_decision)}


class AssignIn(BaseModel):
    """Route a requisition to a named procurement owner (phase 2, requirement 1.1)."""

    assigned_to: str | None = None
    department: str = ""


@router.post("/requests/{pr_id}/assign", summary="Route a requisition to a procurement owner")
async def assign_pr(pr_id: str, payload: AssignIn, ctx: Context = Depends(require("pr:update"))):
    pr = (await ctx.session.execute(
        select(PurchaseRequisition).where(PurchaseRequisition.id == pr_id,
                                          PurchaseRequisition.tenant_id == ctx.tenant_id)
    )).scalar_one_or_none()
    if not pr:
        raise NotFound("Requisition not found.")
    if pr.status in {"cancelled", "rfq_created"}:
        raise Conflict(f"A requisition in status '{pr.status}' can no longer be routed.")
    owner_id = payload.assigned_to or ctx.user_id
    owner = (await ctx.session.execute(
        select(User).where(User.id == owner_id, User.tenant_id == ctx.tenant_id)
    )).scalar_one_or_none()
    if not owner:
        raise NotFound("The named owner is not a user of this tenant.")
    if not ({owner.primary_role, *(owner.roles or [])} & {"buyer", "procurement_manager", "admin"}):
        raise ValidationFailed("A requisition can only be routed to procurement (buyer or manager).")
    before = {"status": pr.status, "assigned_to": pr.assigned_to, "department": pr.department}
    pr.assigned_to = owner.id
    pr.assigned_at = datetime.now(UTC)
    if payload.department.strip():
        pr.department = payload.department.strip()[:120]
    # Routing is what moves a request from the requesting department into procurement.
    if pr.status in {"draft", "clarifying", "ready"}:
        pr.status = "in_procurement"
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="pr.assigned", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="purchase_requisition", entity_id=pr.id,
                before=before, after={"status": pr.status, "assigned_to": pr.assigned_to,
                                      "department": pr.department},
                ip=ctx.ip, request_id=ctx.request_id)
    await notify(ctx.session, tenant_id=ctx.tenant_id, user_id=owner.id, kind="requisition_assigned",
                 title=f"Requisition {pr.code} routed to you",
                 title_ar=f"تم تحويل الطلب {pr.code} إليك",
                 body=f"{pr.title} · {payload.department or pr.department}".strip(" ·"),
                 link=f"/requests/{pr.id}", severity="warning")
    await ctx.session.commit()
    return {"ok": True, "status": pr.status, "assigned_to": pr.assigned_to,
            "assigned_to_name": owner.full_name or owner.email, "department": pr.department,
            "assigned_at": pr.assigned_at}


