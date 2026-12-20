"""Analytics, admin, audit, notifications, billing, platform and public (no-login) endpoints."""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import func, select

from app.api.deps import (
    Context,
    platform_context,
    require,
)
from app.core.config import settings
from app.core.errors import NotFound
from app.db.models.entities import (
    AgentRun,
    DiscoveryJob,
    Supplier,
    Tenant,
    User,
)
from app.services.audit import audit
from app.services.common import usage_summary

log = logging.getLogger("procureai.api.admin")
router = APIRouter(tags=["admin"])


# ------------------------------------------------------------------ platform (vendor SuperAdmin)
@router.get("/platform/tenants", summary="All tenants with health and usage")
async def platform_tenants(ctx: Context = Depends(platform_context),
                           _perm: Context = Depends(require("platform:tenants"))):
    tenants = list((await ctx.session.execute(select(Tenant).order_by(Tenant.created_at))).scalars().all())
    out = []
    for tenant in tenants:
        users = (await ctx.session.execute(
            select(func.count()).select_from(User).where(User.tenant_id == tenant.id)
        )).scalar_one()
        usage = await usage_summary(ctx.session, tenant.id, period_days=30)
        out.append({"id": tenant.id, "name": tenant.name, "slug": tenant.slug, "kind": tenant.kind,
                    "plan": tenant.plan_code, "status": tenant.status, "users": int(users),
                    "usage": usage["usage"], "data_region": tenant.data_region,
                    "created_at": tenant.created_at})
    return {"items": out}


class ImpersonateIn(BaseModel):
    user_id: str
    reason: str


@router.post("/platform/impersonate", summary="Time-boxed, audited impersonation")
async def impersonate(payload: ImpersonateIn, ctx: Context = Depends(platform_context),
                          _perm: Context = Depends(require("platform:impersonate"))):
    from app.core.security import create_access_token

    user = (await ctx.session.execute(select(User).where(User.id == payload.user_id))).scalar_one_or_none()
    if not user:
        raise NotFound("User not found.")
    token = create_access_token(user_id=user.id, tenant_id=user.tenant_id, roles=list(user.roles or []))
    await audit(ctx.session, tenant_id=user.tenant_id, action="platform.impersonation", actor_id=ctx.user_id,
                actor_label=ctx.user.email, actor_type="superadmin", entity_type="user", entity_id=user.id,
                after={"reason": payload.reason, "expires_in_minutes": settings.access_token_ttl_minutes},
                ip=ctx.ip, request_id=ctx.request_id)
    await ctx.session.commit()
    return {"access_token": token, "expires_in": settings.access_token_ttl_minutes * 60,
            "note": "Impersonation is audited and short-lived."}


@router.get("/platform/health", summary="Platform health summary")
async def platform_health(ctx: Context = Depends(platform_context),
                          _perm: Context = Depends(require("platform:tenants"))):
    counts = {}
    for model, label in [(Tenant, "tenants"), (User, "users"), (Supplier, "suppliers"),
                         (AgentRun, "agent_runs"), (DiscoveryJob, "discovery_jobs")]:
        counts[label] = int((await ctx.session.execute(select(func.count()).select_from(model))).scalar_one())
    return {**counts, "adapters": {"llm": settings.llm_provider, "email": settings.email_provider,
                                  "whatsapp": settings.whatsapp_provider, "search": settings.search_provider},
            "env": settings.app_env}


