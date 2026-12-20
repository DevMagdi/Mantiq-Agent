"""Analytics, admin, audit, notifications, billing, platform and public (no-login) endpoints."""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends
from sqlalchemy import select

from app.api.deps import (
    Context,
    require,
)
from app.api.v1.pagination import Page, paged
from app.core.errors import NotFound
from app.db.models.entities import (
    AgentRun,
    AgentStep,
    ToolCall,
)
from app.services.audit import list_audit, verify_chain

log = logging.getLogger("procureai.api.admin")
router = APIRouter(tags=["admin"])


# ------------------------------------------------------------------ audit & agent activity
@router.get("/audit/verify", summary="Recompute the audit hash chain and report the first broken row")
async def audit_verify(ctx: Context = Depends(require("audit:read"))):
    """Tamper evidence for the audit trail.

    Walks this tenant's chain, recomputes every row hash and returns the head hash. `ok: false` means
    a row was altered or removed in the middle of the trail, and `broken_at` names it. The head hash
    is what an operator can publish or ship to append-only storage to also cover tail deletions.
    """
    return await verify_chain(ctx.session, ctx.tenant_id)


@router.get("/audit", summary="Append-only audit trail")
async def audit_log(ctx: Context = Depends(require("audit:read")), action: str | None = None,
                    entity_type: str | None = None, entity_id: str | None = None,
                    actor_type: str | None = None, pager: Page = Depends(paged(50))):
    rows, total = await list_audit(ctx.session, ctx.tenant_id, action=action, entity_type=entity_type,
                                   entity_id=entity_id, actor_type=actor_type,
                                   limit=pager.size, offset=pager.offset)
    return {"items": [{
        "id": row.id, "created_at": row.created_at, "actor_type": row.actor_type,
        "actor_label": row.actor_label, "action": row.action, "entity_type": row.entity_type,
        "entity_id": row.entity_id, "before": row.before, "after": row.after, "ip": row.ip,
        "request_id": row.request_id,
    } for row in rows], "total": total, "page": pager.number, "page_size": pager.size}


@router.get("/agent-runs", summary="Agent activity feed (prompt/tool/reasoning audit)")
async def agent_runs(ctx: Context = Depends(require("audit:read")), kind: str | None = None,
                     pager: Page = Depends(paged(30))):
    query = select(AgentRun).where(AgentRun.tenant_id == ctx.tenant_id)
    if kind:
        query = query.where(AgentRun.kind == kind)
    rows = list((await ctx.session.execute(
        query.order_by(AgentRun.created_at.desc()).limit(pager.size).offset(pager.offset)
    )).scalars().all())
    return {"items": [{
        "id": r.id, "kind": r.kind, "status": r.status, "model": r.model, "ref_type": r.ref_type,
        "ref_id": r.ref_id, "input_summary": r.input_summary, "output_summary": r.output_summary,
        "tokens_in": r.tokens_in, "tokens_out": r.tokens_out, "cost_usd": str(r.cost_usd),
        "latency_ms": r.latency_ms, "policy_decision": r.policy_decision, "created_at": r.created_at,
    } for r in rows], "page": pager.number, "page_size": pager.size}


@router.get("/agent-runs/{run_id}", summary="Agent run detail with steps and tool calls")
async def agent_run_detail(run_id: str, ctx: Context = Depends(require("audit:read"))):
    run = (await ctx.session.execute(
        select(AgentRun).where(AgentRun.id == run_id, AgentRun.tenant_id == ctx.tenant_id)
    )).scalar_one_or_none()
    if not run:
        raise NotFound("Agent run not found.")
    steps = list((await ctx.session.execute(
        select(AgentStep).where(AgentStep.run_id == run.id).order_by(AgentStep.step_no)
    )).scalars().all())
    calls = list((await ctx.session.execute(
        select(ToolCall).where(ToolCall.run_id == run.id).order_by(ToolCall.created_at)
    )).scalars().all())
    return {
        "id": run.id, "kind": run.kind, "status": run.status, "model": run.model,
        "input_summary": run.input_summary, "output_summary": run.output_summary,
        "reasoning": run.reasoning, "policy_decision": run.policy_decision,
        "tokens_in": run.tokens_in, "tokens_out": run.tokens_out, "cost_usd": str(run.cost_usd),
        "latency_ms": run.latency_ms, "created_at": run.created_at,
        "steps": [{"step_no": s.step_no, "node": s.node, "status": s.status, "input": s.input,
                   "output": s.output, "reasoning": s.reasoning, "latency_ms": s.latency_ms} for s in steps],
        "tool_calls": [{"id": c.id, "tool": c.tool_name, "args": c.args, "result": c.result,
                        "status": c.status, "error": c.error, "latency_ms": c.latency_ms} for c in calls],
    }


