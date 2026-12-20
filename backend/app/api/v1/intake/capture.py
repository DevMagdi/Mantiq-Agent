"""Requirement intake and master-data endpoints (FR-IN-1..7, FR-SUP-1..6)."""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, File, UploadFile
from pydantic import BaseModel, Field

from app.api.deps import Context, require
from app.api.v1.uploads import read_upload
from app.api.validation import CleanText
from app.services import intake
from app.services.audit import audit

log = logging.getLogger("procureai.api.intake")
router = APIRouter(tags=["intake"])


# ------------------------------------------------------------------ text / voice / scan / email
class TextIntakeIn(BaseModel):
    # `CleanText` refuses a NUL byte: PostgreSQL cannot store one, and the client used to get a 500.
    # `title` is bounded by `purchase_requisition.title` (varchar 240) — an unbounded title was the
    # same overflow class as the settings and API-key names, reachable from this route.
    text: CleanText = Field(min_length=2, max_length=20000)
    plant_code: str | None = Field(None, max_length=32)
    title: CleanText | None = Field(None, max_length=240)


@router.post("/intake/text", status_code=201, summary="Create a requisition from free text (AR/EN)")
async def intake_text(payload: TextIntakeIn, ctx: Context = Depends(require("pr:create"))):
    pr = await intake.intake_free_text(ctx.session, ctx.tenant, text=payload.text, source="text",
                                       requested_by=ctx.user_id, plant_code=payload.plant_code,
                                       title=payload.title)
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="intake.text", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="purchase_requisition", entity_id=pr.id,
                after={"code": pr.code}, ip=ctx.ip, request_id=ctx.request_id)
    await ctx.session.commit()
    return {"id": pr.id, "code": pr.code, "status": pr.status}


@router.post("/intake/voice", status_code=201, summary="Voice request via the STT adapter")
async def intake_voice(ctx: Context = Depends(require("pr:create")), file: UploadFile = File(...)):
    data, filename = await read_upload(file, fallback_name="voice.webm")
    pr, transcript = await intake.intake_voice(ctx.session, ctx.tenant, data=data,
                                               filename=filename,
                                               requested_by=ctx.user_id)
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="intake.voice", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="purchase_requisition", entity_id=pr.id,
                after={"code": pr.code}, ip=ctx.ip, request_id=ctx.request_id)
    await ctx.session.commit()
    return {"id": pr.id, "code": pr.code, "status": pr.status, "transcript": transcript}


@router.post("/intake/scan", status_code=201, summary="Scanned / photographed request via OCR")
async def intake_scan(ctx: Context = Depends(require("pr:create")), file: UploadFile = File(...)):
    data, filename = await read_upload(file, fallback_name="scan.png")
    pr, text = await intake.intake_scan(ctx.session, ctx.tenant, data=data,
                                        filename=filename, requested_by=ctx.user_id)
    await ctx.session.commit()
    return {"id": pr.id, "code": pr.code, "status": pr.status, "ocr_text": text}


class EmailIntakeIn(BaseModel):
    sender: str = Field(max_length=320)
    subject: CleanText = Field(max_length=240)
    body: CleanText = Field(max_length=20000)


@router.post("/intake/email", status_code=201, summary="Email-to-PR (inbound address / forwarded mail)")
async def intake_email(payload: EmailIntakeIn, ctx: Context = Depends(require("pr:create"))):
    pr = await intake.intake_email(ctx.session, ctx.tenant, sender=payload.sender, subject=payload.subject,
                                   body=payload.body, requested_by=ctx.user_id)
    await ctx.session.commit()
    return {"id": pr.id, "code": pr.code, "status": pr.status}


@router.get("/intake/inbound-address", summary="Per-tenant inbound email address")
async def inbound_address(ctx: Context = Depends(require("pr:read"))):
    from app.services.common import inbound_address as address

    return {"address": address(ctx.tenant), "note": "Forward or send requirements to this address."}


