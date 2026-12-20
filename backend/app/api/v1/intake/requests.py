"""Requirement intake and master-data endpoints (FR-IN-1..7, FR-SUP-1..6)."""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends
from sqlalchemy import select

from app.api.deps import Context, require
from app.api.v1.pagination import Page, paged
from app.core.errors import NotFound
from app.db.models.entities import (
    ClarificationQuestion,
    PRLine,
    PurchaseRequisition,
)

log = logging.getLogger("procureai.api.intake")
router = APIRouter(tags=["intake"])


# ------------------------------------------------------------------ PRs
@router.get("/requests", summary="List purchase requisitions")
async def list_prs(ctx: Context = Depends(require("pr:read")), status: str | None = None,
                   q: str | None = None, pager: Page = Depends(paged())):
    from sqlalchemy import func

    filters = [PurchaseRequisition.tenant_id == ctx.tenant_id, PurchaseRequisition.deleted_at.is_(None)]
    if status:
        filters.append(PurchaseRequisition.status == status)
    if q:
        filters.append(PurchaseRequisition.title.ilike(f"%{q}%"))
    total = (await ctx.session.execute(
        select(func.count()).select_from(PurchaseRequisition).where(*filters)
    )).scalar_one()
    rows = list((await ctx.session.execute(
        select(PurchaseRequisition).where(*filters)
        .order_by(PurchaseRequisition.created_at.desc())
        .limit(pager.size).offset(pager.offset)
    )).scalars().all())
    return {"items": [{
        "id": pr.id, "code": pr.code, "title": pr.title, "status": pr.status, "source": pr.source,
        "currency": pr.currency, "total_estimate": str(pr.total_estimate),
        "confidence": float(pr.confidence or 0), "needed_by": pr.needed_by,
        "clarification_resolved": pr.clarification_resolved, "created_at": pr.created_at,
        "department": pr.department, "assigned_to": pr.assigned_to, "assigned_at": pr.assigned_at,
    } for pr in rows], "total": int(total), "page": pager.number, "page_size": pager.size}


@router.get("/requests/{pr_id}", summary="Requisition detail with lines and open questions")
async def get_pr(pr_id: str, ctx: Context = Depends(require("pr:read"))):
    pr = (await ctx.session.execute(
        select(PurchaseRequisition).where(PurchaseRequisition.id == pr_id,
                                          PurchaseRequisition.tenant_id == ctx.tenant_id)
    )).scalar_one_or_none()
    if not pr:
        raise NotFound("Requisition not found.")
    lines = list((await ctx.session.execute(
        select(PRLine).where(PRLine.pr_id == pr.id).order_by(PRLine.line_no)
    )).scalars().all())
    questions = list((await ctx.session.execute(
        select(ClarificationQuestion).where(ClarificationQuestion.pr_id == pr.id)
        .order_by(ClarificationQuestion.asked_at)
    )).scalars().all())
    from app.services.catalog_data import TAXONOMY
    from app.services.taxonomy import Classifier

    classifier = Classifier(TAXONOMY)
    return {
        "id": pr.id, "code": pr.code, "title": pr.title, "status": pr.status, "source": pr.source,
        "currency": pr.currency, "total_estimate": str(pr.total_estimate),
        "confidence": float(pr.confidence or 0), "needed_by": pr.needed_by,
        "clarification_resolved": pr.clarification_resolved, "notes": pr.notes,
        "plant_id": pr.plant_id, "raw_input": pr.raw_input[:4000],
        "department": pr.department, "assigned_to": pr.assigned_to, "assigned_at": pr.assigned_at,
        "requested_by": pr.requested_by,
        "lines": [{
            "id": line.id, "line_no": line.line_no, "description": line.description,
            "quantity": str(line.quantity), "uom": line.uom, "taxonomy_code": line.taxonomy_code,
            "category_code": line.category_code, "target_price": str(line.target_price or ""),
            "currency": line.currency, "confidence": float(line.normalization_confidence or 0),
            "needs_review": float(line.normalization_confidence or 0) < 0.75,
            "candidates": [c.__dict__ for c in classifier.classify(line.description)],
            "attributes": line.attributes, "quoted_text": line.quoted_text,
        } for line in lines],
        "clarifications": [{
            "id": q.id, "field": q.field, "question": q.question, "question_ar": q.question_ar,
            "status": q.status, "answer": q.answer,
        } for q in questions],
    }


