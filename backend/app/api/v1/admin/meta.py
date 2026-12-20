"""Analytics, admin, audit, notifications, billing, platform and public (no-login) endpoints."""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import func, select

from app.api.deps import (
    Context,
    current_context,
    require,
)
from app.core.config import settings
from app.db.models.entities import (
    Supplier,
    User,
)
from app.services import features
from app.services.audit import audit

log = logging.getLogger("procureai.api.admin")
router = APIRouter(tags=["admin"])


# ------------------------------------------------------------------ meta / capabilities / onboarding
@router.get("/meta/capabilities", summary="Which adapters are live vs Fake (owner action list)")
async def capabilities(ctx: Context = Depends(current_context)):
    def configured(kind: str) -> dict:
        mapping = {
            "email": (settings.email_provider, bool(settings.smtp_host and settings.email_provider == "smtp")),
            "whatsapp": (settings.whatsapp_provider, bool(settings.whatsapp_token)),
            "telephony": (settings.telephony_provider, bool(settings.telephony_sid)),
            "search": (settings.search_provider, bool(settings.search_api_key)),
            "llm": (settings.llm_provider, bool(settings.llm_api_key or settings.llm_provider == "self_hosted")),
            "payment": (settings.payment_provider, bool(settings.stripe_key)),
            "erp": (settings.erp_provider, settings.erp_provider != "file"),
        }
        provider, live = mapping.get(kind, ("fake", False))
        return {"provider": provider, "live": live, "mode": "live" if live else "sandbox"}
    return {
        "adapters": {kind: configured(kind) for kind in
                     ["email", "whatsapp", "telephony", "search", "llm", "payment", "erp"]},
        "features": {
            "sso": bool((ctx.tenant.settings or {}).get("sso", {}).get("enabled")),
            "self_hosted_llm": settings.llm_provider in {"self_hosted", "openai_compatible"},
            # Both halves matter: the tenant's feature flag and a telephony provider that can place a
            # call. `settings.telephony_provider != "fake" or True` was always True, which told the
            # operator that voice was live while every call went to the scripted fake.
            "voice_calling": features.is_enabled(ctx.tenant, "voice_ai_calls")
                             and settings.telephony_provider != "fake",
            "discovery_review_gate": bool((ctx.tenant.settings or {}).get("discovery_review_gate", True)),
        },
    }


@router.get("/onboarding/checklist", summary="First-run checklist state")
async def onboarding(ctx: Context = Depends(current_context)):
    from app.db.models.entities import RFQ as RFQModel
    from app.db.models.entities import PurchaseRequisition

    suppliers = (await ctx.session.execute(
        select(func.count()).select_from(Supplier).where(Supplier.tenant_id == ctx.tenant_id)
    )).scalar_one()
    prs = (await ctx.session.execute(
        select(func.count()).select_from(PurchaseRequisition).where(PurchaseRequisition.tenant_id == ctx.tenant_id)
    )).scalar_one()
    rfqs = (await ctx.session.execute(
        select(func.count()).select_from(RFQModel).where(RFQModel.tenant_id == ctx.tenant_id)
    )).scalar_one()
    approvals = (await ctx.session.execute(
        select(func.count()).select_from(User).where(User.tenant_id == ctx.tenant_id)
    )).scalar_one()
    steps = [
        {"key": "import_suppliers", "done": suppliers > 0, "label_en": "Import or discover suppliers",
         "label_ar": "استورد أو اكتشف الموردين", "link": "/suppliers"},
        {"key": "first_request", "done": prs > 0, "label_en": "Upload your first Excel or text request",
         "label_ar": "ارفع أول طلب من إكسل أو نص", "link": "/requests/new"},
        {"key": "invite_team", "done": approvals > 1, "label_en": "Invite your team",
         "label_ar": "ادعُ فريقك", "link": "/admin/users"},
        {"key": "first_rfq", "done": rfqs > 0, "label_en": "Create and send your first RFQ",
         "label_ar": "أنشئ وأرسل أول طلب عرض سعر", "link": "/rfqs"},
    ]
    return {"steps": steps, "completed": sum(1 for s in steps if s["done"]), "total": len(steps)}


@router.get("/agent/tools", summary="Agent tool registry (no accept/sign/pay tools exist)")
async def agent_tools(ctx: Context = Depends(require("audit:read"))):
    from app.agents.tools import FORBIDDEN_TOOL_NAMES, tool_catalog

    return {"items": tool_catalog(), "forbidden": sorted(FORBIDDEN_TOOL_NAMES),
            "policy": "The LLM proposes; the policy engine disposes. Human approval is mandatory."}


class GraphRunIn(BaseModel):
    pr_id: str | None = None
    rfq_id: str | None = None
    auto_dispatch: bool = False
    stop_before: str | None = None


@router.post("/agent/run", summary="Run the orchestration graph (stops at human-interrupt nodes)")
async def run_graph(payload: GraphRunIn, ctx: Context = Depends(require("rfq:update"))):
    from app.agents.graph import AgentGraph, GraphState

    state = GraphState(tenant_id=ctx.tenant_id, pr_id=payload.pr_id, rfq_id=payload.rfq_id)
    graph = AgentGraph()
    result = await graph.run(ctx.session, ctx.tenant, state, actor_id=ctx.user_id,
                             auto_dispatch=payload.auto_dispatch, stop_before=payload.stop_before)
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="agent.graph_run", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="rfq", entity_id=payload.rfq_id,
                after={"completed": result.completed, "waiting": result.waiting_for_human},
                ip=ctx.ip, request_id=ctx.request_id)
    await ctx.session.commit()
    return result.to_dict()


