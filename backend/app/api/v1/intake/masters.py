"""Requirement intake and master-data endpoints (FR-IN-1..7, FR-SUP-1..6)."""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select

from app.api.deps import Context, require
from app.db.models.entities import (
    Category,
    Plant,
    TaxonomyNode,
)
from app.services import numbers
from app.services.audit import audit

log = logging.getLogger("procureai.api.intake")
router = APIRouter(tags=["intake"])


# ------------------------------------------------------------------ masters
@router.get("/plants", summary="List plants")
async def list_plants(ctx: Context = Depends(require("pr:read"))):
    rows = list((await ctx.session.execute(
        select(Plant).where(Plant.tenant_id == ctx.tenant_id, Plant.deleted_at.is_(None)).order_by(Plant.name)
    )).scalars().all())
    return {"items": [{"id": p.id, "code": p.code, "name": p.name, "name_ar": p.name_ar,
                       "city": p.city, "country": p.country, "is_active": p.is_active} for p in rows]}


class PlantIn(BaseModel):
    code: str
    name: str
    name_ar: str = ""
    city: str = ""
    country: str = "EG"
    address: str = ""


@router.post("/plants", status_code=201, summary="Create a plant")
async def create_plant(payload: PlantIn, ctx: Context = Depends(require("settings:update"))):
    plant = Plant(tenant_id=ctx.tenant_id, created_by=ctx.user_id, **payload.model_dump())
    ctx.session.add(plant)
    await ctx.session.flush()
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="plant.created", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="plant", entity_id=plant.id, after=payload.model_dump())
    await ctx.session.commit()
    return {"id": plant.id}


@router.get("/categories", summary="List tenant categories")
async def list_categories(ctx: Context = Depends(require("pr:read"))):
    rows = list((await ctx.session.execute(
        select(Category).where(Category.tenant_id == ctx.tenant_id).order_by(Category.code)
    )).scalars().all())
    return {"items": [{"id": c.id, "code": c.code, "name": c.name, "name_ar": c.name_ar,
                       "taxonomy_code": c.taxonomy_code, "weights": c.default_weights} for c in rows]}


@router.get("/taxonomy", summary="UNSPSC-based taxonomy (searchable)")
async def taxonomy(ctx: Context = Depends(require("pr:read")), q: str = ""):
    rows = list((await ctx.session.execute(select(TaxonomyNode).order_by(TaxonomyNode.code))).scalars().all())
    if q:
        from app.services.taxonomy import normalize_text

        needle = normalize_text(q)
        rows = [r for r in rows if needle in normalize_text(r.name) or needle in normalize_text(r.name_ar)
                or any(needle in normalize_text(k) for k in (r.keywords or []))]
    return {"items": [{"code": r.code, "name": r.name, "name_ar": r.name_ar, "parent_code": r.parent_code,
                       "default_uom": r.default_uom, "keywords": r.keywords} for r in rows]}


@router.get("/unit-conversions", summary="Unit conversion table used by normalization")
async def unit_conversions(ctx: Context = Depends(require("pr:read"))):
    return {"items": [
        {"from": from_unit, "to": to_unit,
         "factor": str(numbers.unit_factor(from_unit, to_unit) or "")}
        for from_unit, to_unit in [("t", "kg"), ("kg", "t"), ("lb", "kg"), ("m", "ft"), ("doz", "pcs"),
                                    ("drum", "l")]
    ]}


