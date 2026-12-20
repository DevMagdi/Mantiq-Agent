"""Analytics, admin, audit, notifications, billing, platform and public (no-login) endpoints."""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, Response
from sqlalchemy import select

from app.api.deps import (
    Context,
    require,
)
from app.db.models.entities import (
    Invoice,
    Plan,
    Subscription,
    UsageEvent,
)
from app.services.billing_helpers import generate_invoice
from app.services.common import usage_summary

log = logging.getLogger("procureai.api.admin")
router = APIRouter(tags=["admin"])


# ------------------------------------------------------------------ billing
@router.get("/billing/usage", summary="Usage metering against plan limits")
async def billing_usage(ctx: Context = Depends(require("admin:billing"))):
    summary = await usage_summary(ctx.session, ctx.tenant_id)
    sub = (await ctx.session.execute(
        select(Subscription).where(Subscription.tenant_id == ctx.tenant_id)
        .order_by(Subscription.created_at.desc()).limit(1)
    )).scalar_one_or_none()
    plan = (await ctx.session.execute(select(Plan).where(Plan.code == ctx.tenant.plan_code))).scalar_one_or_none()
    return {**summary, "subscription": {
        "plan": sub.plan_code if sub else ctx.tenant.plan_code, "status": sub.status if sub else "active",
        "seats": sub.seats if sub else 10, "period_end": sub.period_end if sub else None,
    } if sub else None, "plan_price": str(plan.price_monthly) if plan else None,
        "features": plan.features if plan else []}


@router.get("/billing/plans", summary="Subscription plans")
async def billing_plans(ctx: Context = Depends(require("settings:read"))):
    rows = list((await ctx.session.execute(select(Plan).where(Plan.is_active.is_(True)))).scalars().all())
    return {"items": [{"code": p.code, "name": p.name, "price_monthly": str(p.price_monthly),
                       "currency": p.currency, "limits": p.limits, "features": p.features} for p in rows]}


@router.get("/billing/invoices", summary="Invoices")
async def invoices(ctx: Context = Depends(require("admin:billing"))):
    rows = list((await ctx.session.execute(
        select(Invoice).where(Invoice.tenant_id == ctx.tenant_id).order_by(Invoice.created_at.desc())
    )).scalars().all())
    return {"items": [{"id": i.id, "number": i.number, "amount": str(i.amount), "currency": i.currency,
                       "status": i.status, "issued_at": i.issued_at, "paid_at": i.paid_at} for i in rows]}


@router.post("/billing/invoices", status_code=201, summary="Generate the current period invoice")
async def create_invoice(ctx: Context = Depends(require("admin:billing"))):
    invoice = await generate_invoice(ctx.session, ctx.tenant)
    await ctx.session.commit()
    return {"id": invoice.id, "number": invoice.number, "amount": str(invoice.amount),
            "status": invoice.status}


@router.get("/billing/usage-export", summary="Export usage events (CSV)")
async def usage_export(ctx: Context = Depends(require("admin:billing"))):
    rows = list((await ctx.session.execute(
        select(UsageEvent).where(UsageEvent.tenant_id == ctx.tenant_id)
        .order_by(UsageEvent.occurred_at.desc()).limit(5000)
    )).scalars().all())
    # The export speaks the tenant's language like every other document, and carries a BOM so a
    # spreadsheet opens Arabic headers as Arabic instead of mojibake.
    from app.services import documents

    arabic = documents.language(ctx.tenant) == "ar"
    header = ("التاريخ,النوع,الكمية,التكلفة بالدولار" if arabic
              else "timestamp,kind,quantity,cost_usd")
    lines = [header]
    lines += [f"{r.occurred_at.isoformat()},{r.kind},{r.quantity},{r.cost_usd}" for r in rows]
    body = "\n".join(lines)
    return Response("\ufeff" + body if arabic else body, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="usage.csv"'})


