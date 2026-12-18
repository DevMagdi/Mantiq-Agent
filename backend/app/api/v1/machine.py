"""The machine surface: what an API key can reach, and nothing else.

A key authenticates here and nowhere else. The routes are read-only by construction - there is no
write, no approval, no send - so a key that leaks costs its tenant a read, not a decision. Each route
declares the scope it needs, and the scope is checked against the key's own list, never against a
role: a key has no user behind it, and inheriting a user's permissions would make "scoped" a word in a
documentation file.

`whoami` needs no scope. It exists so an integration can prove a key works, see what it may read, and
see whether this tenant enforces budgets (`mode`, and which layer decided) - the same state the
screens show, from the same function.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select

from app.api.deps import key_context, require_key
from app.db.models.entities import PurchaseOrder
from app.services import budget as budget_service
from app.services import numbers
from app.services.api_keys import KeyContext

router = APIRouter(prefix="/machine", tags=["machine"])

MAX_PAGE_SIZE = 200


@router.get("/whoami", summary="What this API key is, and what it may read")
async def whoami(ctx: KeyContext = Depends(key_context)):
    return {
        "tenant": {"id": ctx.tenant.id, "slug": ctx.tenant.slug, "name": ctx.tenant.name},
        "key": {"id": ctx.key.id, "name": ctx.key.name, "prefix": ctx.key.prefix,
                "scopes": sorted(ctx.scopes), "last_used_at": ctx.key.last_used_at},
        "budget_enforcement": budget_service.enforcement_state(ctx.tenant),
        "readable": sorted(ctx.scopes),
    }


@router.get("/purchase-orders", summary="Read purchase orders (scope po:read)")
async def purchase_orders(ctx: KeyContext = Depends(require_key("po:read")),
                          limit: int = Query(50, ge=1, le=MAX_PAGE_SIZE),
                          offset: int = Query(0, ge=0)):
    """The orders this tenant has issued, newest first.

    Amounts cross the wire as decimal strings, like everywhere else: a float would round a total the
    supplier is owed. Only this tenant's rows are visible, because the session is bound to the key's
    tenant before the read.
    """
    rows = list((await ctx.session.execute(
        select(PurchaseOrder).where(PurchaseOrder.tenant_id == ctx.tenant_id)
        .order_by(PurchaseOrder.created_at.desc()).limit(limit).offset(offset)
    )).scalars().all())
    return {
        "items": [{"id": row.id, "code": row.code, "status": row.status,
                   "amount": str(numbers.money(row.amount)), "currency": row.currency,
                   "supplier_id": row.supplier_id, "issued_at": row.issued_at,
                   "promised_at": row.promised_at} for row in rows],
        "limit": limit, "offset": offset, "count": len(rows),
    }


@router.get("/budgets", summary="Read spending envelopes and their state (scope budget:read)")
async def budgets(ctx: KeyContext = Depends(require_key("budget:read")),
                  limit: int = Query(50, ge=1, le=MAX_PAGE_SIZE),
                  offset: int = Query(0, ge=0)):
    """Envelopes with their derived numbers and the enforcement state they sit under."""
    from app.db.models.entities import Budget

    state = budget_service.enforcement_state(ctx.tenant)
    rows = list((await ctx.session.execute(
        select(Budget).where(Budget.tenant_id == ctx.tenant_id, Budget.deleted_at.is_(None))
        .order_by(Budget.code).limit(limit).offset(offset)
    )).scalars().all())
    items = []
    for row in rows:
        current = await budget_service.budget_state(ctx.session, ctx.tenant_id, row.id)
        items.append({"id": row.id, "code": row.code, "name": row.name, "currency": row.currency,
                      "period_start": row.period_start, "period_end": row.period_end,
                      "status": row.status, "cap": current["amount"],
                      "committed": current["committed"], "consumed": current["consumed"],
                      "available": current["available"], "enforced": state["enforced"]})
    return {"items": items, "enforcement": state, "limit": limit, "offset": offset,
            "count": len(items)}
