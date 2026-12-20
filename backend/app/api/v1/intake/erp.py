"""Requirement intake and master-data endpoints (FR-IN-1..7, FR-SUP-1..6)."""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, Query

from app.api.deps import Context, require
from app.services.erp_service import import_requisitions, test_connection

log = logging.getLogger("procureai.api.intake")
router = APIRouter(tags=["intake"])


# ------------------------------------------------------------------ ERP
@router.get("/erp/test", summary="Test the configured ERP connector")
async def erp_test(ctx: Context = Depends(require("admin:integrations"))):
    return await test_connection()


@router.post("/erp/import", summary="Import requisitions from the ERP connector")
async def erp_import(ctx: Context = Depends(require("pr:create")), limit: int = Query(20, le=100)):
    created = await import_requisitions(ctx.session, ctx.tenant, limit=limit, requested_by=ctx.user_id)
    await ctx.session.commit()
    return {"imported": created, "count": len(created)}


