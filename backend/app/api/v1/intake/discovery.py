"""Requirement intake and master-data endpoints (FR-IN-1..7, FR-SUP-1..6)."""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.api.deps import Context, require
from app.services.audit import audit
from app.services.discovery import approve_candidates, list_candidates, reject_candidates, run_discovery

log = logging.getLogger("procureai.api.intake")
router = APIRouter(tags=["intake"])


# ------------------------------------------------------------------ discovery
class DiscoveryIn(BaseModel):
    query: str
    country: str = "EG"
    category_code: str | None = None
    max_results: int = Field(24, ge=1, le=60)


@router.post("/suppliers/discovery", status_code=201, summary="Run autonomous supplier discovery")
async def discover(payload: DiscoveryIn, ctx: Context = Depends(require("supplier:discovery"))):
    job = await run_discovery(ctx.session, ctx.tenant, query=payload.query, country=payload.country,
                              category_code=payload.category_code, max_results=payload.max_results,
                              requested_by=ctx.user_id)
    candidates = await list_candidates(ctx.session, ctx.tenant_id, job.id)
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="discovery.run", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="discovery_job", entity_id=job.id,
                after={"query": payload.query, "found": job.found_count}, ip=ctx.ip, request_id=ctx.request_id)
    await ctx.session.commit()
    return {"job_id": job.id, "status": job.status, "provider": job.provider,
            "found": job.found_count, "candidates": [{
                "id": c.id, "name": c.name, "name_ar": c.name_ar, "website": c.website,
                "city": c.city, "country": c.country, "confidence": float(c.confidence or 0),
                "source_url": c.source_url, "dedup_status": c.dedup_status, "status": c.status,
                "contact_email": c.contact_email, "evidence": c.evidence,
            } for c in candidates]}


@router.get("/suppliers/discovery/{job_id}", summary="Discovery job results")
async def discovery_job(job_id: str, ctx: Context = Depends(require("supplier:read"))):
    candidates = await list_candidates(ctx.session, ctx.tenant_id, job_id)
    return {"job_id": job_id, "candidates": [{
        "id": c.id, "name": c.name, "name_ar": c.name_ar, "website": c.website, "city": c.city,
        "confidence": float(c.confidence or 0), "source_url": c.source_url,
        "dedup_status": c.dedup_status, "status": c.status, "evidence": c.evidence,
    } for c in candidates]}


class ApproveCandidatesIn(BaseModel):
    candidate_ids: list[str]


@router.post("/suppliers/discovery/approve", summary="Buyer approves discovered candidates (gate before contact)")
async def approve_discovered(payload: ApproveCandidatesIn, ctx: Context = Depends(require("supplier:approve"))):
    suppliers = await approve_candidates(ctx.session, ctx.tenant, payload.candidate_ids, created_by=ctx.user_id)
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="discovery.approved", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="supplier", after={"count": len(suppliers)}, ip=ctx.ip)
    await ctx.session.commit()
    return {"created": [{"id": s.id, "name": s.name} for s in suppliers]}


@router.post("/suppliers/discovery/reject", summary="Reject discovered candidates")
async def reject_discovered(payload: ApproveCandidatesIn, ctx: Context = Depends(require("supplier:approve"))):
    count = await reject_candidates(ctx.session, ctx.tenant_id, payload.candidate_ids)
    await ctx.session.commit()
    return {"rejected": count}
