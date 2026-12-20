"""Analytics, admin, audit, notifications, billing, platform and public (no-login) endpoints."""
from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import select

from app.api.deps import (
    Context,
    require,
)
from app.core.errors import NotFound
from app.db.models.entities import (
    DataErasureRequest,
    RetentionPolicy,
)
from app.services.audit import audit

log = logging.getLogger("procureai.api.admin")
router = APIRouter(tags=["admin"])


# ------------------------------------------------------------------ retention & erasure
@router.get("/retention", summary="Data retention policies")
async def retention(ctx: Context = Depends(require("settings:read"))):
    rows = list((await ctx.session.execute(
        select(RetentionPolicy).where(RetentionPolicy.tenant_id == ctx.tenant_id)
    )).scalars().all())
    return {"items": [{"id": r.id, "entity": r.entity, "retain_days": r.retain_days,
                       "notes": r.notes} for r in rows],
            "defaults": {"procurement_records_days": 2555, "logs_days": 365, "purge_after_request_days": 30}}


class RetentionIn(BaseModel):
    entity: str
    retain_days: int = Field(ge=30, le=3650)


@router.put("/retention", summary="Set a retention policy")
async def put_retention(payload: RetentionIn, ctx: Context = Depends(require("settings:update"))):
    row = (await ctx.session.execute(
        select(RetentionPolicy).where(RetentionPolicy.tenant_id == ctx.tenant_id,
                                      RetentionPolicy.entity == payload.entity)
    )).scalar_one_or_none()
    if row:
        row.retain_days = payload.retain_days
    else:
        row = RetentionPolicy(tenant_id=ctx.tenant_id, entity=payload.entity,
                              retain_days=payload.retain_days)
        ctx.session.add(row)
    await ctx.session.commit()
    return {"ok": True}


class ErasureIn(BaseModel):
    subject_email: EmailStr
    subject_type: str = Field("contact", pattern="^(contact|user)$")
    notes: str = ""


@router.post("/erasure-requests", status_code=201, summary="GDPR / PDPL right-to-erasure request")
async def create_erasure(payload: ErasureIn, ctx: Context = Depends(require("settings:update"))):
    row = DataErasureRequest(tenant_id=ctx.tenant_id, subject_email=payload.subject_email,
                             subject_type=payload.subject_type, status="pending",
                             requested_at=datetime.now(UTC),
                             due_at=datetime.now(UTC) + timedelta(days=30), notes=payload.notes)
    ctx.session.add(row)
    await ctx.session.flush()
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="privacy.erasure_requested",
                actor_id=ctx.user_id, actor_label=ctx.user.email, entity_type="data_erasure_request",
                entity_id=row.id, after={"subject_type": payload.subject_type})
    await ctx.session.commit()
    return {"id": row.id, "due_at": row.due_at}


@router.get("/erasure-requests", summary="List erasure requests")
async def list_erasure(ctx: Context = Depends(require("settings:read"))):
    rows = list((await ctx.session.execute(
        select(DataErasureRequest).where(DataErasureRequest.tenant_id == ctx.tenant_id)
    )).scalars().all())
    return {"items": [{"id": r.id, "status": r.status, "requested_at": r.requested_at,
                       "due_at": r.due_at, "completed_at": r.completed_at} for r in rows]}


@router.post("/erasure-requests/{request_id}/execute", summary="Execute erasure (PII purge, within 30 days)")
async def execute_erasure(request_id: str, ctx: Context = Depends(require("settings:update"))):
    row = (await ctx.session.execute(
        select(DataErasureRequest).where(DataErasureRequest.id == request_id,
                                         DataErasureRequest.tenant_id == ctx.tenant_id)
    )).scalar_one_or_none()
    if not row:
        raise NotFound("Erasure request not found.")
    from app.services.privacy import execute_erasure as purge

    purged = await purge(ctx.session, ctx.tenant, row)
    await ctx.session.commit()
    return {"ok": True, "purged": purged}


@router.get("/data-export", summary="Data-subject export (JSON bundle)")
async def data_export(ctx: Context = Depends(require("settings:update")), subject_email: str = Query(...)):
    from app.services.privacy import export_subject_data

    data = await export_subject_data(ctx.session, ctx.tenant, subject_email)
    return data


