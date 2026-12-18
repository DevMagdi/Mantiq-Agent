"""Budget control surface: the envelopes, their derived state, the ledger drill-down and coding.

The rules this module keeps:

* the budget row holds the cap only. Committed, consumed and available are read from the append-only
  ledger every time (`app.services.budget.budget_state`), never stored, so no number on this surface
  can drift from the entries that justify it;
* money crosses the wire as decimal strings (API.md §Conventions). Percentages are the only floats
  here, because they are a display ratio and not an amount;
* a refusal is never a bare 409: every budget refusal carries the budget code, the amount that was
  requested and what is available, plus a stable ``code`` the Arabic UI translates instead of
  printing an English sentence;
* the requisition coding step (cost centre + category) lives here rather than in ``intake.py`` so the
  budget feature owns the one place a document is charged to an envelope.

The override (granting one document permission to exceed the cap, with a reason and an author) is
deliberately absent until the service exposes it: a grant nothing consults at submit time would be a
fake feature, so the endpoint arrives with the service function that enforces it.
"""
from __future__ import annotations

import logging
from datetime import UTC, datetime
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select

from app.api.deps import Context, require, tenant_row
from app.core.config import settings
from app.core.errors import Conflict, NotFound, ValidationFailed
from app.db.models.entities import (
    Budget,
    BudgetLedgerEntry,
    BudgetOverride,
    Category,
    CostCenter,
    PurchaseRequisition,
)
from app.services import budget as budget_service
from app.services import numbers
from app.services.audit import audit

log = logging.getLogger("procureai.api.budget")
router = APIRouter(tags=["budget"])

MAX_PAGE_SIZE = 200
LEDGER_KINDS = ("commit", "consume", "release", "adjust")
BUDGET_STATUSES = ("active", "closed")


# ------------------------------------------------------------------ errors
def _refuse(message: str, *, code: str, status: int = 422, **extra) -> ValidationFailed:
    """A budget refusal the UI can translate: the code is the contract, the message is a fallback."""
    error = ValidationFailed(message, extra={"code": code, **extra})
    error.status_code = status
    return error


def refusal(exc: budget_service.BudgetRefused) -> Conflict:
    """A budget refusal as an HTTP answer, not a sentence.

    The code, the envelope, the amounts and the remedies travel in the body, so a screen can render
    "short by 3,200 EGP on BUD-014 - grant an override, or raise the cap" and an integration can read
    the next call instead of parsing prose. 409, because the document conflicts with a state of the
    ledger rather than being malformed.
    """
    return Conflict(str(exc), extra={"code": exc.code, **exc.detail})


def _service_error(exc: budget_service.BudgetError) -> ValidationFailed:
    """Map a service rule violation onto the code the rule carries.

    The code is decided where the refusal is raised. It used to be recovered here by matching the
    message text, which meant rewording a refusal silently changed what the screen showed.
    """
    return _refuse(str(exc), code=exc.code)


# ------------------------------------------------------------------ shapes
def _pct(part: Decimal, whole: Decimal) -> float:
    if whole is None or whole == 0:
        return 0.0
    return float((Decimal(part) / Decimal(whole) * 100).quantize(Decimal("0.01")))


def _state_view(budget: Budget, committed: Decimal, consumed: Decimal,
                tenant=None) -> dict:
    """The three numbers and the ratios derived from them. One place, so list and detail agree.

    The enforcement block travels with the numbers on purpose: a cap, a percentage and an "over cap"
    flag look identical whether or not anything refuses, and the only thing that tells them apart is
    this state. A screen that shows the numbers without it is showing a control that may not exist.
    """
    if tenant is not None:
        enforcement = budget_service.enforcement_state(tenant)
    else:
        # No tenant in hand (a pure arithmetic call): report the deployment default rather than
        # inventing a tenant's decision.
        enabled = bool(settings.budget_enforcement_enabled)
        enforcement = {"mode": "enforce" if enabled else "off", "source": "deployment_default",
                       "enforced": enabled,
                       "effect": "refuses_over_cap" if enabled else "records_only"}
    cap = numbers.money(budget.amount)
    committed = numbers.money(committed)
    consumed = numbers.money(consumed)
    available = numbers.money(cap - committed - consumed)
    return {
        "budget_id": budget.id,
        "code": budget.code,
        "currency": budget.currency,
        "cap": str(cap),
        "committed": str(committed),
        "consumed": str(consumed),
        "available": str(available),
        "pct_committed": _pct(committed, cap),
        "pct_consumed": _pct(consumed, cap),
        "pct_available": _pct(max(available, Decimal("0")), cap),
        "pct_used": _pct(committed + consumed, cap),
        "over_cap": available < 0,
        # Kept for the screens that already read it; `enforcement` is the answer that also says which
        # layer decided and what the mode does.
        "enforcement_enabled": enforcement["enforced"],
        "enforcement": enforcement,
    }


async def _sums(session, tenant_id: str, budget_ids: list[str]) -> dict[str, dict[str, Decimal]]:
    """Committed / consumed per budget in one grouped pass.

    The formula is the service's (`commit - consume - release`, floored at zero), batched so a list of
    25 envelopes does not cost 100 queries. `test_api_budget_routes` asserts it equals
    `budget_state` for the same budget, so the two cannot drift apart unnoticed.
    """
    totals: dict[str, dict[str, Decimal]] = {
        budget_id: {"commit": Decimal("0"), "consume": Decimal("0"), "release": Decimal("0")}
        for budget_id in budget_ids
    }
    if not budget_ids:
        return totals
    rows = (await session.execute(
        select(BudgetLedgerEntry.budget_id, BudgetLedgerEntry.kind,
               func.coalesce(func.sum(BudgetLedgerEntry.amount_base), 0))
        .where(BudgetLedgerEntry.tenant_id == tenant_id,
               BudgetLedgerEntry.budget_id.in_(budget_ids))
        .group_by(BudgetLedgerEntry.budget_id, BudgetLedgerEntry.kind)
    )).all()
    for budget_id, kind, total in rows:
        if kind in totals.get(budget_id, {}):
            totals[budget_id][kind] = numbers.money(total)
    return totals


def _derived(budget: Budget, sums: dict[str, Decimal]) -> tuple[Decimal, Decimal]:
    committed = sums["commit"] - sums["consume"] - sums["release"]
    return max(committed, Decimal("0")), sums["consume"]


async def _scope(session, tenant_id: str, cost_center_id: str | None,
                 category_code: str | None) -> dict:
    """Human labels for the scope. A budget stores ids/codes, the screen shows names in both languages."""
    centre = None
    if cost_center_id:
        centre = (await session.execute(
            select(CostCenter).where(CostCenter.tenant_id == tenant_id,
                                     or_(CostCenter.id == cost_center_id,
                                         CostCenter.code == cost_center_id))
        )).scalars().first()
    category = None
    if category_code:
        category = (await session.execute(
            select(Category).where(Category.tenant_id == tenant_id, Category.code == category_code)
        )).scalars().first()
    return {
        "cost_center_id": cost_center_id,
        "cost_center_code": centre.code if centre else cost_center_id,
        "cost_center_name": centre.name if centre else "",
        "cost_center_name_ar": (centre.name_ar if centre else "") or "",
        "category_code": category_code,
        "category_name": category.name if category else "",
        "category_name_ar": (category.name_ar if category else "") or "",
    }


async def _budget_view(session, budget: Budget, sums: dict[str, Decimal],
                       tenant=None) -> dict:
    committed, consumed = _derived(budget, sums)
    scope = await _scope(session, budget.tenant_id, budget.cost_center_id, budget.category_code)
    return {
        "id": budget.id,
        "code": budget.code,
        "name": budget.name,
        "name_ar": budget.name_ar,
        "status": budget.status,
        "period_start": budget.period_start,
        "period_end": budget.period_end,
        "amount": str(numbers.money(budget.amount)),
        "currency": budget.currency,
        "notes": budget.notes,
        "created_at": budget.created_at,
        **scope,
        "state": _state_view(budget, committed, consumed, tenant),
        # The override action is offered only when the service can honour it: a button that posts to
        # a route nothing serves is worse than no button.
        "overrides_available": _overrides_available(),
    }


def _overrides_available() -> bool:
    """Whether the budget service exposes the grant primitive yet (it lands separately)."""
    return hasattr(budget_service, "grant_override")


def _entry_view(entry: BudgetLedgerEntry) -> dict:
    return {
        "id": entry.id,
        "kind": entry.kind,
        "amount": str(numbers.money(entry.amount)),
        "currency": entry.currency,
        "rate_to_base": str(entry.rate_to_base),
        "amount_base": str(numbers.money(entry.amount_base)),
        "ref_type": entry.ref_type,
        "ref_id": entry.ref_id,
        "actor_type": entry.actor_type,
        "actor_id": entry.actor_id,
        "reason": entry.reason,
        "created_at": entry.created_at,
    }


async def _tenant_budget(ctx: Context, budget_id: str) -> Budget:
    return await tenant_row(ctx.session, Budget, budget_id, tenant_id=ctx.tenant_id,
                            message="Budget not found.")


# ------------------------------------------------------------------ reads
@router.get("/budgets", summary="List budgets with their derived state")
async def list_budgets(ctx: Context = Depends(require("budget:read")),
                       status: str | None = None, cost_center_id: str | None = None,
                       category_code: str | None = None, q: str | None = None,
                       period: Literal["active", "all"] = "all",
                       page: int = 1, page_size: int = 25):
    filters = [Budget.tenant_id == ctx.tenant_id, Budget.deleted_at.is_(None)]
    if status:
        filters.append(Budget.status == status)
    if cost_center_id:
        filters.append(Budget.cost_center_id == cost_center_id)
    if category_code:
        filters.append(Budget.category_code == category_code)
    if q:
        needle = f"%{q.strip()}%"
        filters.append(or_(Budget.code.ilike(needle), Budget.name.ilike(needle),
                           Budget.name_ar.ilike(needle)))
    if period == "active":
        now = datetime.now(UTC)
        filters += [Budget.period_start <= now, Budget.period_end >= now]

    total = (await ctx.session.execute(
        select(func.count()).select_from(Budget).where(*filters)
    )).scalar_one()
    page_size = min(max(page_size, 1), MAX_PAGE_SIZE)
    page = max(page, 1)
    rows = list((await ctx.session.execute(
        select(Budget).where(*filters).order_by(Budget.period_start.desc(), Budget.code)
        .limit(page_size).offset((page - 1) * page_size)
    )).scalars().all())
    sums = await _sums(ctx.session, ctx.tenant_id, [row.id for row in rows])
    items = [await _budget_view(ctx.session, row, sums[row.id], ctx.tenant) for row in rows]
    return {"items": items, "total": int(total), "page": page, "page_size": page_size}


@router.get("/budgets/scope-options", summary="Cost centres and categories a requisition can be coded to")
async def scope_options(ctx: Context = Depends(require("pr:read"))):
    centres = list((await ctx.session.execute(
        select(CostCenter).where(CostCenter.tenant_id == ctx.tenant_id, CostCenter.is_active.is_(True))
        .order_by(CostCenter.code)
    )).scalars().all())
    categories = list((await ctx.session.execute(
        select(Category).where(Category.tenant_id == ctx.tenant_id).order_by(Category.code)
    )).scalars().all())
    return {
        "cost_centers": [{"id": row.id, "code": row.code, "name": row.name,
                          "name_ar": row.name_ar} for row in centres],
        "categories": [{"code": row.code, "name": row.name, "name_ar": row.name_ar}
                       for row in categories],
    }


class EnforcementIn(BaseModel):
    """The tenant's own decision. `""` hands the question back to the deployment default."""

    mode: str = Field(pattern="^(|off|enforce)$")
    reason: str = Field(default="", max_length=400)


@router.get("/budgets/enforcement", summary="Whether this tenant refuses an over-budget commitment")
async def get_enforcement(ctx: Context = Depends(require("budget:read"))):
    return {"tenant": ctx.tenant.slug, **budget_service.enforcement_state(ctx.tenant),
            "available_modes": list(budget_service.MODES),
            "deployment_default": bool(settings.budget_enforcement_enabled)}


@router.patch("/budgets/enforcement", summary="Turn budget enforcement on or off for this tenant")
async def set_enforcement(payload: EnforcementIn, ctx: Context = Depends(require("budget:write"))):
    """Record the tenant's decision. It takes effect on the next commitment, not retroactively.

    Audited with the reason: "we turned enforcement off" is the single most useful line in a review
    of why an over-budget order was issued.
    """
    decision = await budget_service.set_enforcement(ctx.session, ctx.tenant, mode=payload.mode,
                                                    actor_id=ctx.user_id, reason=payload.reason)
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="budget.enforcement_changed",
                actor_id=ctx.user_id, actor_label=ctx.user.email, entity_type="tenant",
                entity_id=ctx.tenant_id, before=decision["before"], after={**decision["after"],
                "reason": decision["reason"]}, ip=ctx.ip, request_id=ctx.request_id)
    await ctx.session.commit()
    return {"tenant": ctx.tenant.slug, **decision["after"], "changed_from": decision["before"]}


@router.get("/budgets/{budget_id}", summary="Budget detail with its scope labels and state")
async def get_budget(budget_id: str, ctx: Context = Depends(require("budget:read"))):
    budget = await _tenant_budget(ctx, budget_id)
    sums = await _sums(ctx.session, ctx.tenant_id, [budget.id])
    view = await _budget_view(ctx.session, budget, sums[budget.id], ctx.tenant)
    entries = (await ctx.session.execute(
        select(func.count()).select_from(BudgetLedgerEntry)
        .where(BudgetLedgerEntry.budget_id == budget.id,
               BudgetLedgerEntry.tenant_id == ctx.tenant_id)
    )).scalar_one()
    view["ledger_entries"] = int(entries)
    view["last_movement_at"] = (await ctx.session.execute(
        select(func.max(BudgetLedgerEntry.created_at))
        .where(BudgetLedgerEntry.budget_id == budget.id,
               BudgetLedgerEntry.tenant_id == ctx.tenant_id)
    )).scalar_one()
    view["overrides_active"] = int((await ctx.session.execute(
        select(func.count()).select_from(BudgetOverride)
        .where(BudgetOverride.budget_id == budget.id, BudgetOverride.tenant_id == ctx.tenant_id,
               BudgetOverride.status == "active")
    )).scalar_one())
    return view


@router.get("/budgets/{budget_id}/state", summary="Cap, committed, consumed, available and the ratios")
async def budget_state(budget_id: str, ctx: Context = Depends(require("budget:read"))):
    budget = await _tenant_budget(ctx, budget_id)
    state = await budget_service.budget_state(ctx.session, ctx.tenant_id, budget.id)
    view = _state_view(budget, Decimal(state["committed"]), Decimal(state["consumed"]),
                       ctx.tenant)
    # The service is the source of truth for the numbers; the view adds the ratios and the flag.
    view["cap"] = str(numbers.money(Decimal(state["amount"])))
    view["available"] = str(numbers.money(Decimal(state["available"])))
    return view


def _override_view(row: BudgetOverride) -> dict:
    return {
        "override_id": row.id,
        "budget_id": row.budget_id,
        "ref_type": row.ref_type,
        "ref_id": row.ref_id,
        "amount": str(numbers.money(row.amount)),
        "currency": row.currency,
        "reason": row.reason,
        "granted_by": row.granted_by,
        "granted_at": row.granted_at,
        "status": row.status,
        "revoked_at": row.revoked_at,
        "revoked_by": row.revoked_by,
        "revoke_reason": row.revoke_reason,
    }


@router.get("/budgets/{budget_id}/overrides", summary="Grants that let a document exceed this cap")
async def list_overrides(budget_id: str, ctx: Context = Depends(require("budget:read")),
                         status: Literal["active", "revoked"] | None = None):
    """A grant is only auditable if it can be read back, so the budget lists its own grants.

    Revoked grants stay in the list: the history of who was let through, and who stopped it, is the
    point. A document that never needed its grant still shows here until someone revokes it.
    """
    budget = await _tenant_budget(ctx, budget_id)
    filters = [BudgetOverride.budget_id == budget.id, BudgetOverride.tenant_id == ctx.tenant_id]
    if status:
        filters.append(BudgetOverride.status == status)
    rows = list((await ctx.session.execute(
        select(BudgetOverride).where(*filters)
        .order_by(BudgetOverride.granted_at.desc(), BudgetOverride.id)
        .limit(MAX_PAGE_SIZE)
    )).scalars().all())
    return {"items": [_override_view(row) for row in rows], "total": len(rows),
            "available": _overrides_available()}


@router.get("/budgets/{budget_id}/ledger", summary="Ledger drill-down: filtered, paginated, append-only")
async def budget_ledger(budget_id: str, ctx: Context = Depends(require("budget:read")),
                        kind: str | None = None, ref_type: str | None = None,
                        ref_id: str | None = None, q: str | None = None,
                        date_from: datetime | None = None, date_to: datetime | None = None,
                        page: int = 1, page_size: int = 50):
    budget = await _tenant_budget(ctx, budget_id)
    filters = [BudgetLedgerEntry.budget_id == budget.id]
    if kind:
        if kind not in LEDGER_KINDS:
            raise _refuse(f"Unknown ledger kind: {kind}", code="budget_unknown_kind")
        filters.append(BudgetLedgerEntry.kind == kind)
    if ref_type:
        filters.append(BudgetLedgerEntry.ref_type == ref_type)
    if ref_id:
        filters.append(BudgetLedgerEntry.ref_id == ref_id)
    if q:
        needle = f"%{q.strip()}%"
        filters.append(or_(BudgetLedgerEntry.reason.ilike(needle),
                           BudgetLedgerEntry.ref_id.ilike(needle)))
    if date_from:
        filters.append(BudgetLedgerEntry.created_at >= date_from)
    if date_to:
        filters.append(BudgetLedgerEntry.created_at <= date_to)

    total = (await ctx.session.execute(
        select(func.count()).select_from(BudgetLedgerEntry).where(*filters)
    )).scalar_one()
    totals = (await ctx.session.execute(
        select(BudgetLedgerEntry.kind, func.coalesce(func.sum(BudgetLedgerEntry.amount_base), 0))
        .where(*filters).group_by(BudgetLedgerEntry.kind)
    )).all()
    page_size = min(max(page_size, 1), MAX_PAGE_SIZE)
    page = max(page, 1)
    rows = list((await ctx.session.execute(
        select(BudgetLedgerEntry).where(*filters)
        .order_by(BudgetLedgerEntry.created_at.desc(), BudgetLedgerEntry.id)
        .limit(page_size).offset((page - 1) * page_size)
    )).scalars().all())
    return {
        "items": [_entry_view(entry) for entry in rows],
        "total": int(total), "page": page, "page_size": page_size,
        "budget": {"id": budget.id, "code": budget.code, "currency": budget.currency},
        "totals": {kind_name: str(numbers.money(amount)) for kind_name, amount in totals},
        "kinds": list(LEDGER_KINDS),
    }


# ------------------------------------------------------------------ writes
class BudgetIn(BaseModel):
    code: str = Field(default="", max_length=24)
    name: str = Field(min_length=2, max_length=160)
    name_ar: str = Field(default="", max_length=160)
    period_start: datetime
    period_end: datetime
    cost_center_id: str | None = None
    category_code: str | None = None
    amount: Decimal
    currency: str = "EGP"
    notes: str = ""


class BudgetPatch(BaseModel):
    """Only the fields that cannot rewrite history. Scope, period and currency are fixed at creation."""

    name: str | None = Field(default=None, min_length=2, max_length=160)
    name_ar: str | None = Field(default=None, max_length=160)
    amount: Decimal | None = None
    status: Literal["active", "closed"] | None = None
    notes: str | None = None


def _check_currency(currency: str) -> str:
    code = (currency or "").upper()[:3]
    if code not in numbers.SUPPORTED_CURRENCIES:
        raise _refuse(f"Unsupported currency: {currency}", code="budget_unknown_currency")
    return code


@router.post("/budgets", status_code=201, summary="Create a spending envelope")
async def create_budget(payload: BudgetIn, ctx: Context = Depends(require("budget:write"))):
    currency = _check_currency(payload.currency)
    if payload.amount < 0:
        raise _refuse("A budget amount cannot be negative.", code="budget_negative_amount")
    try:
        budget = await budget_service.create_budget(
            ctx.session, ctx.tenant, code=payload.code, name=payload.name,
            name_ar=payload.name_ar, period_start=payload.period_start,
            period_end=payload.period_end, cost_center_id=payload.cost_center_id or None,
            category_code=payload.category_code or None, amount=payload.amount,
            currency=currency, actor_id=ctx.user_id, notes=payload.notes,
        )
    except budget_service.BudgetError as exc:
        raise _service_error(exc) from exc
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="budget.created", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="budget", entity_id=budget.id,
                after={"code": budget.code, "amount": str(budget.amount), "currency": budget.currency,
                       "cost_center_id": budget.cost_center_id,
                       "category_code": budget.category_code},
                ip=ctx.ip, request_id=ctx.request_id)
    await ctx.session.commit()
    sums = await _sums(ctx.session, ctx.tenant_id, [budget.id])
    return await _budget_view(ctx.session, budget, sums[budget.id], ctx.tenant)


@router.patch("/budgets/{budget_id}", summary="Rename, re-cap, close or annotate a budget")
async def update_budget(budget_id: str, payload: BudgetPatch,
                        ctx: Context = Depends(require("budget:write"))):
    # Locked for the duration: the cap is what every concurrent commitment is checked against.
    budget = (await ctx.session.execute(
        select(Budget).where(Budget.id == budget_id, Budget.tenant_id == ctx.tenant_id)
        .with_for_update()
    )).scalar_one_or_none()
    if not budget:
        raise NotFound("Budget not found.")
    if budget.deleted_at is not None:
        raise NotFound("Budget not found.")
    before = {"name": budget.name, "name_ar": budget.name_ar, "amount": str(budget.amount),
              "status": budget.status, "notes": budget.notes}
    if payload.amount is not None:
        if payload.amount < 0:
            raise _refuse("A budget amount cannot be negative.", code="budget_negative_amount")
        budget.amount = numbers.money(payload.amount)
    if payload.name is not None:
        budget.name = payload.name
    if payload.name_ar is not None:
        budget.name_ar = payload.name_ar
    if payload.status is not None:
        budget.status = payload.status
    if payload.notes is not None:
        budget.notes = payload.notes
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="budget.updated", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="budget", entity_id=budget.id,
                before=before,
                after={"name": budget.name, "name_ar": budget.name_ar, "amount": str(budget.amount),
                       "status": budget.status, "notes": budget.notes},
                ip=ctx.ip, request_id=ctx.request_id)
    await ctx.session.commit()
    sums = await _sums(ctx.session, ctx.tenant_id, [budget.id])
    return await _budget_view(ctx.session, budget, sums[budget.id], ctx.tenant)


# ------------------------------------------------------------------ overrides
#: The documents an override can be granted for. A grant names exactly one of them.
OVERRIDE_REF_TYPES = ("requisition", "purchase_order", "award")
MIN_OVERRIDE_REASON = 10


class OverrideIn(BaseModel):
    """A grant to let one named document exceed the cap, on a named person's authority."""

    ref_type: Literal["requisition", "purchase_order", "award"]
    ref_id: str = Field(min_length=1, max_length=36)
    amount: Decimal
    reason: str
    currency: str | None = None


class OverrideRevokeIn(BaseModel):
    reason: str = ""


@router.post("/budgets/{budget_id}/overrides", status_code=201,
             summary="Grant one document permission to exceed the cap, with a reason")
async def grant_budget_override(budget_id: str, payload: OverrideIn,
                                ctx: Context = Depends(require("budget:override"))):
    """Record a grant. The service writes the audit trail, so this endpoint must not write a second.

    The reason floor matches the screen on purpose: a script should not be able to grant an override
    with a one-word reason the UI would have refused.
    """
    if not _overrides_available():
        raise _refuse("This deployment cannot record overrides yet.",
                      code="budget_override_unavailable", status=503)
    budget = await _tenant_budget(ctx, budget_id)
    reason = (payload.reason or "").strip()
    if len(reason) < MIN_OVERRIDE_REASON:
        raise _refuse("An override needs a written reason.", code="budget_override_reason_required")
    if payload.amount <= 0:
        raise _refuse("An override ceiling must be positive.",
                      code="budget_override_amount_invalid")
    if payload.ref_type not in OVERRIDE_REF_TYPES:
        raise _refuse(f"An override cannot be granted for {payload.ref_type}.",
                      code="budget_override_unknown_document")
    try:
        result = await budget_service.grant_override(
            ctx.session, ctx.tenant, budget,
            ref_type=payload.ref_type, ref_id=payload.ref_id.strip(),
            amount=numbers.money(payload.amount), reason=reason, granted_by=ctx.user_id,
            currency=_check_currency(payload.currency or budget.currency),
        )
    except budget_service.BudgetError as exc:
        raise _refuse(str(exc), code="budget_override_refused", status=409) from exc
    await ctx.session.commit()
    log.warning("budget %s override granted by %s for %s %s: %s", budget.code, ctx.user_id,
                payload.ref_type, payload.ref_id, reason[:120])
    return result


@router.post("/budgets/{budget_id}/overrides/{override_id}/revoke",
             summary="Stop honouring a grant, keeping the record of it")
async def revoke_budget_override(budget_id: str, override_id: str, payload: OverrideRevokeIn,
                                 ctx: Context = Depends(require("budget:override"))):
    if not _overrides_available():
        raise _refuse("This deployment cannot record overrides yet.",
                      code="budget_override_unavailable", status=503)
    budget = await _tenant_budget(ctx, budget_id)
    # The path names a budget and an override; without this check the budget id was decoration, and an
    # override belonging to another envelope (or, with RLS off, another tenant) could be revoked through
    # the wrong budget's URL.
    owned = (await ctx.session.execute(
        select(BudgetOverride.id).where(BudgetOverride.id == override_id,
                                        BudgetOverride.budget_id == budget.id,
                                        BudgetOverride.tenant_id == ctx.tenant_id)
    )).scalar_one_or_none()
    if not owned:
        raise NotFound("Override not found on this budget.")
    try:
        result = await budget_service.revoke_override(
            ctx.session, ctx.tenant, override_id, actor_id=ctx.user_id,
            reason=(payload.reason or "").strip(),
        )
    except budget_service.BudgetError as exc:
        raise _refuse(str(exc), code="budget_override_refused", status=409) from exc
    await ctx.session.commit()
    log.warning("budget %s override %s revoked by %s", budget.code, override_id, ctx.user_id)
    return result


# ------------------------------------------------------------------ requisition coding
class CodingIn(BaseModel):
    """The scope a requisition is charged to. Null clears the coding (the document leaves budgets)."""

    cost_center_id: str | None = None
    category_code: str | None = None


async def _tenant_pr(ctx: Context, pr_id: str) -> PurchaseRequisition:
    return await tenant_row(ctx.session, PurchaseRequisition, pr_id, tenant_id=ctx.tenant_id,
                            message="Requisition not found.")


async def _committed_entry(ctx: Context, pr_id: str) -> str | None:
    """The commitment this requisition already holds, if any.

    `status` cannot answer this: intake marks a requisition `ready` as soon as its questions are
    answered, and `submit` uses the same value. The ledger is the only honest record that money has
    already been committed against the current coding.
    """
    return (await ctx.session.execute(
        select(BudgetLedgerEntry.id).where(
            BudgetLedgerEntry.tenant_id == ctx.tenant_id,
            BudgetLedgerEntry.ref_type == "requisition",
            BudgetLedgerEntry.ref_id == pr_id,
            BudgetLedgerEntry.kind == budget_service.COMMIT,
        ).limit(1)
    )).scalar_one_or_none()


async def _coding_view(ctx: Context, pr: PurchaseRequisition) -> dict:
    scope = await _scope(ctx.session, ctx.tenant_id, pr.cost_center_id, pr.category_code)
    resolved = await budget_service.resolve_for(
        ctx.session, ctx.tenant, cost_center_id=pr.cost_center_id,
        category_code=pr.category_code,
    )
    budget_view = None
    if resolved:
        sums = await _sums(ctx.session, ctx.tenant_id, [resolved.id])
        budget_view = await _budget_view(ctx.session, resolved, sums[resolved.id], ctx.tenant)
    return {
        "pr_id": pr.id, "code": pr.code, "status": pr.status,
        "total_estimate": str(numbers.money(pr.total_estimate or 0)), "currency": pr.currency,
        **scope,
        "coded": bool(pr.cost_center_id or pr.category_code),
        "locked": bool(await _committed_entry(ctx, pr.id)),
        # The card paints "exceeds by X" from these numbers, so it has to carry the mode that decides
        # whether anything will refuse. Without it a red warning reads as a block that is not there.
        "enforcement": budget_service.enforcement_state(ctx.tenant),
        "commitment": await budget_service.require_committed(ctx.session, ctx.tenant,
                                                             ref_type="requisition", ref_id=pr.id),
        "budget": budget_view,
    }


@router.get("/requests/{pr_id}/coding", summary="The budget coding of a requisition, with the envelope it resolves to")
async def get_coding(pr_id: str, ctx: Context = Depends(require("pr:read"))):
    return await _coding_view(ctx, await _tenant_pr(ctx, pr_id))


@router.patch("/requests/{pr_id}/coding", summary="Code a requisition to a cost centre and category")
async def set_coding(pr_id: str, payload: CodingIn, ctx: Context = Depends(require("pr:update"))):
    pr = await _tenant_pr(ctx, pr_id)
    if await _committed_entry(ctx, pr.id):
        # Re-coding would orphan the commitment already recorded against the old scope; the
        # release/re-commit that would fix it belongs to the intake service, not to this screen.
        raise _refuse("This requisition is already committed to a budget and cannot be re-coded.",
                      code="requisition_already_committed", status=409)
    before = {"cost_center_id": pr.cost_center_id, "category_code": pr.category_code}
    cost_center_id = (payload.cost_center_id or "").strip() or None
    category_code = (payload.category_code or "").strip() or None
    if cost_center_id:
        known = (await ctx.session.execute(
            select(CostCenter).where(CostCenter.tenant_id == ctx.tenant_id,
                                     or_(CostCenter.id == cost_center_id,
                                         CostCenter.code == cost_center_id))
        )).scalars().first()
        if not known:
            raise _refuse(f"Unknown cost centre: {cost_center_id}", code="budget_unknown_cost_center")
        cost_center_id = known.id
    if category_code:
        known_category = (await ctx.session.execute(
            select(Category).where(Category.tenant_id == ctx.tenant_id,
                                   Category.code == category_code)
        )).scalars().first()
        if not known_category:
            raise _refuse(f"Unknown category: {category_code}", code="budget_unknown_category")
    pr.cost_center_id = cost_center_id
    pr.category_code = category_code
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="budget.requisition_coded",
                actor_id=ctx.user_id, actor_label=ctx.user.email,
                entity_type="purchase_requisition", entity_id=pr.id, before=before,
                after={"cost_center_id": cost_center_id, "category_code": category_code},
                ip=ctx.ip, request_id=ctx.request_id)
    await ctx.session.commit()
    return await _coding_view(ctx, pr)
