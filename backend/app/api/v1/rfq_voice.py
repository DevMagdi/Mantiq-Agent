"""AI voice calls: start one, read its transcript, and the prepared manual script.

Split out of `app/api/v1/rfq.py`, which held the RFQ lifecycle, the extraction queue, the
comparison surface, the approval inbox and the voice calls in one 1,235-line module. The routes,
their order and their handlers are unchanged; only the file each one lives in changed.
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import select

from app.api.deps import Context, require
from app.api.v1.rfq_common import _tenant_rfq
from app.core.errors import NotFound
from app.db.models.entities import (
    Supplier,
    VoiceCall,
)
from app.services import voice
from app.services.audit import audit

log = logging.getLogger("procureai.api.rfq_voice")
router = APIRouter(tags=["rfq"])


class VoiceCallIn(BaseModel):
    supplier_id: str
    language: str = "ar-EG"


@router.post("/rfqs/{rfq_id}/voice-calls", summary="Start an AI supplier call (disclosure + consent)")
async def start_voice_call(rfq_id: str, payload: VoiceCallIn, ctx: Context = Depends(require("rfq:send"))):
    rfq = await _tenant_rfq(ctx, rfq_id)
    supplier = (await ctx.session.execute(
        select(Supplier).where(Supplier.id == payload.supplier_id, Supplier.tenant_id == ctx.tenant_id)
    )).scalar_one_or_none()
    if not supplier:
        raise NotFound("Supplier not found.")
    result = await voice.start_call(ctx.session, ctx.tenant, rfq=rfq, supplier=supplier,
                                    language=payload.language, requested_by=ctx.user_id)
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="voice.call_started", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="rfq", entity_id=rfq.id,
                after={"supplier_id": supplier.id, "status": result.get("status"),
                       "consent": result.get("consent_given")}, ip=ctx.ip, request_id=ctx.request_id)
    await ctx.session.commit()
    return result


@router.get("/voice-calls/{call_id}", summary="Voice call console state")
async def get_call(call_id: str, ctx: Context = Depends(require("rfq:read"))):
    call = (await ctx.session.execute(
        select(VoiceCall).where(VoiceCall.id == call_id, VoiceCall.tenant_id == ctx.tenant_id)
    )).scalar_one_or_none()
    if not call:
        raise NotFound("Call not found.")
    return {"id": call.id, "status": call.status, "disclosure_played": call.disclosure_played,
            "consent_given": call.consent_given, "transcript": call.transcript,
            "recording": bool(call.recording_uri), "duration_seconds": call.duration_seconds,
            "summary": call.summary, "policy_snapshot": call.policy_snapshot,
            "extracted_offer_id": call.extracted_offer_id}


@router.get("/rfqs/{rfq_id}/manual-script", summary="Prepared script for switching a call to manual")
async def manual_script(rfq_id: str, ctx: Context = Depends(require("rfq:read")), supplier_id: str = Query(...)):
    rfq = await _tenant_rfq(ctx, rfq_id)
    supplier = (await ctx.session.execute(
        select(Supplier).where(Supplier.id == supplier_id, Supplier.tenant_id == ctx.tenant_id)
    )).scalar_one_or_none()
    if not supplier:
        raise NotFound("Supplier not found.")
    return await voice.manual_script(ctx.session, ctx.tenant, rfq, supplier)
