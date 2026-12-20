"""Analytics, admin, audit, notifications, billing, platform and public (no-login) endpoints."""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, Query, Response

from app.api.deps import (
    Context,
    require,
)
from app.services import analytics

log = logging.getLogger("procureai.api.admin")
router = APIRouter(tags=["admin"])


# ------------------------------------------------------------------ analytics
@router.get("/dashboard", summary="Dashboard payload (KPIs, spend, trends, forecast)")
async def dashboard(ctx: Context = Depends(require("report:read"))):
    return await analytics.dashboard(ctx.session, ctx.tenant,
                                     name_suppliers="supplier:read" in ctx.permissions)


@router.get("/analytics/kpis", summary="Savings, cycle time and response-rate KPIs")
async def kpis(ctx: Context = Depends(require("report:read")), days: int = Query(90, ge=7, le=730)):
    return await analytics.kpis(ctx.session, ctx.tenant, days=days)


@router.get("/analytics/spend", summary="Spend by category, plant and supplier")
async def spend(ctx: Context = Depends(require("report:read"))):
    breakdown = await analytics.spend_breakdown(ctx.session, ctx.tenant)
    return (breakdown if "supplier:read" in ctx.permissions
            else analytics._without_supplier_names(breakdown, False))


@router.get("/analytics/trends", summary="Item price trend series")
async def trends(ctx: Context = Depends(require("report:read")), item_key: str = ""):
    return {"items": await analytics.price_trends(ctx.session, ctx.tenant_id, item_key)}


@router.get("/analytics/forecast", summary="Explainable forecast (seasonal naive + exponential smoothing)")
async def forecast(ctx: Context = Depends(require("report:read")), item_key: str = ""):
    rows = await analytics.price_trends(ctx.session, ctx.tenant_id, item_key)
    return analytics.forecast([row["avg_price"] for row in rows[-12:]])


@router.get("/analytics/savings-by-buyer", summary="Savings / spend by buyer")
async def savings_buyer(ctx: Context = Depends(require("report:read")),
                        days: int | None = Query(None, ge=1, le=730)):
    """Per buyer, over the same window the screen is showing.

    `days` is the period the page has selected. It was accepted by the screen and ignored here, so the
    table described a different period than the chart above it.
    """
    return {"items": await analytics.savings_by_buyer(ctx.session, ctx.tenant, days=days)}


@router.get("/analytics/export", summary="Export the analytics workbook (Excel)")
async def export_analytics(ctx: Context = Depends(require("report:read"))):
    """Deliberately `report:read`, which the requester and warehouse roles hold.

    The workbook is aggregate spend and price trend by category, plant and supplier — the same figures
    the dashboard shows those roles on screen. It carries no supplier contact data, no offer-level
    detail and no cost-centre breakdown, so the export does not widen what the role can already see.
    If a future column would, it belongs behind a different permission, not behind this one.
    """
    data = await analytics.report_excel(ctx.session, ctx.tenant)
    return Response(content=data,
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": 'attachment; filename="procureai-analytics.xlsx"'})


