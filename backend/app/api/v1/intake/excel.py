"""Requirement intake and master-data endpoints (FR-IN-1..7, FR-SUP-1..6)."""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, File, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.deps import Context, require
from app.api.v1.uploads import read_upload
from app.core.errors import NotFound, ValidationFailed
from app.db.models.entities import (
    Attachment,
)
from app.services import intake
from app.services.audit import audit

log = logging.getLogger("procureai.api.intake")
router = APIRouter(tags=["intake"])


# ------------------------------------------------------------------ Excel intake
@router.post("/intake/excel/preview", summary="Upload Excel/CSV and preview auto-mapping + validation")
async def excel_preview(ctx: Context = Depends(require("pr:create")), file: UploadFile = File(...)):
    filename = file.filename or "upload.xlsx"
    if not filename.lower().endswith((".xlsx", ".xls", ".xlsm", ".csv")):
        raise ValidationFailed("Only .xlsx, .xls, .xlsm and .csv are supported.")
    data, filename = await read_upload(file, fallback_name=filename)
    payload = await intake.parse_spreadsheet(ctx.session, ctx.tenant, data=data, filename=filename)
    attachment = await intake.store_upload(ctx.session, ctx.tenant, data=data, filename=filename,
                                           payload=payload, uploaded_by=ctx.user_id)
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="intake.excel_parsed", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="attachment", entity_id=attachment.id,
                after={"rows": payload["stats"]["rows"]}, ip=ctx.ip, request_id=ctx.request_id)
    await ctx.session.commit()
    return {**payload, "attachment_id": attachment.id}


class ImportConfirmIn(BaseModel):
    attachment_id: str
    mapping: dict[str, str] = Field(default_factory=dict)
    rows: list[dict] = Field(default_factory=list)
    plant_code: str | None = None
    title: str | None = None


@router.post("/intake/excel/confirm", status_code=201, summary="Confirm mapping and create the requisition")
async def excel_confirm(payload: ImportConfirmIn, ctx: Context = Depends(require("pr:create"))):
    attachment = (await ctx.session.execute(
        select(Attachment).where(Attachment.id == payload.attachment_id,
                                 Attachment.tenant_id == ctx.tenant_id)
    )).scalar_one_or_none()
    if not attachment:
        raise NotFound("Upload not found.")
    pr = await intake.confirm_excel_import(ctx.session, ctx.tenant, attachment=attachment,
                                           rows=payload.rows, mapping=payload.mapping,
                                           plant_code=payload.plant_code, requested_by=ctx.user_id,
                                           title=payload.title)
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="intake.excel_imported", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="purchase_requisition", entity_id=pr.id,
                after={"code": pr.code}, ip=ctx.ip, request_id=ctx.request_id)
    await ctx.session.commit()
    return {"id": pr.id, "code": pr.code, "status": pr.status,
            "clarification_resolved": pr.clarification_resolved}


