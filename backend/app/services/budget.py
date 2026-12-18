"""Budget control: commitment, consumption and release against a spending envelope (FR-BUD-*).

The rules this module enforces:

* the budget row holds the cap only; committed, consumed and available are always derived from the
  append-only ledger, so the two can never disagree;
* a commitment that would exceed the cap is refused while enforcement is on, and recorded while it is
  off (the feature is off by default so an existing install behaves exactly as before);
* consuming a commitment turns it into actual spend without changing what is available;
* a release returns a commitment to available and can never release more than was committed;
* every movement stores the FX rate used at the moment it was made, so a later rate change cannot
  rewrite history;
* the budget row is locked for the duration of a movement, so two concurrent documents cannot both
  pass the availability check.
"""
from __future__ import annotations

import logging
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models.entities import Budget, BudgetLedgerEntry, BudgetOverride, Tenant
from app.services import numbers
from app.services.audit import audit
from app.services.common import get_fx_rate, next_code

log = logging.getLogger("procureai.budget")

COMMIT = "commit"
CONSUME = "consume"
RELEASE = "release"
REVERSAL = "reversal"
CREDIT = "credit"
ADJUST = "adjust"
KINDS = frozenset({COMMIT, CONSUME, RELEASE, REVERSAL, CREDIT, ADJUST})


class BudgetError(RuntimeError):
    """A budget movement that would corrupt the ledger.

    ``code`` is the part a screen translates; the message is the fallback a developer reads. The
    route layer used to recover the code by matching the message text, so rewording a refusal
    silently changed what a budget screen showed. The code is set where the rule is raised.
    """

    code = "budget_rule"

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        if code:
            self.code = code


class BudgetExceeded(BudgetError):
    """The movement would take the budget past its cap."""


class BudgetRefused(BudgetError):
    """A refusal an operator can act on: the numbers, the envelope and the way out.

    A bare "409, over budget" tells nobody what to do next, and it is indistinguishable from a bug.
    ``detail`` carries the document, its scope, the envelope it charged, the amounts involved and the
    remedies available to the caller, so the screen can say "short by 3,200 EGP on BUD-014: grant an
    override with a reason, or raise the cap" instead of "Something went wrong".
    """

    def __init__(self, message: str, *, code: str, detail: dict) -> None:
        super().__init__(message, code=code)
        self.detail = detail


async def create_budget(session: AsyncSession, tenant: Tenant, *, code: str, name: str, name_ar: str,
                        period_start: datetime, period_end: datetime, cost_center_id: str | None,
                        category_code: str | None, amount: Decimal, currency: str,
                        actor_id: str | None, notes: str = "") -> Budget:
    """Create an envelope. Two envelopes cannot overlap on the same scope and period."""
    if period_end <= period_start:
        raise BudgetError("period_end must be after period_start", code="budget_invalid_period")
    if amount < 0:
        raise BudgetError("a budget amount cannot be negative", code="budget_negative_amount")
    overlapping = (await session.execute(
        select(Budget).where(Budget.tenant_id == tenant.id,
                             Budget.cost_center_id == cost_center_id,
                             Budget.category_code == category_code,
                             Budget.deleted_at.is_(None),
                             Budget.period_start <= period_end,
                             Budget.period_end >= period_start)
    )).scalars().first()
    if overlapping:
        raise BudgetError(f"budget {overlapping.code} already covers that scope and period",
                          code="budget_overlap")
    budget = Budget(
        tenant_id=tenant.id, code=code or await next_code(session, Budget, tenant.id, "BUD"),
        name=name, name_ar=name_ar, period_start=period_start, period_end=period_end,
        cost_center_id=cost_center_id, category_code=category_code,
        amount=numbers.money(amount), currency=currency.upper()[:3], created_by=actor_id,
        notes=notes,
    )
    session.add(budget)
    await session.flush()
    return budget


# ------------------------------------------------------------------ enforcement mode

MODE_OFF = "off"
MODE_ENFORCE = "enforce"
MODES = (MODE_OFF, MODE_ENFORCE)


def enforcement_state(tenant: Tenant) -> dict:
    """The mode in force for this tenant, and which layer decided it.

    One authority at a time. A tenant that has chosen (`off` or `enforce`) is the authority; a tenant
    that has not chosen inherits the deployment default (`BUDGET_ENFORCEMENT_ENABLED`, off unless an
    operator changed it), which is what keeps an install that predates the column behaving as it did.
    The answer always names the mode *and* its source, because "is this tenant refusing anything?"
    is a question an operator asks and a screen has to answer without guessing.
    """
    chosen = (getattr(tenant, "budget_enforcement", "") or "").strip().lower()
    if chosen in MODES:
        mode, source = chosen, "tenant"
    else:
        mode = MODE_ENFORCE if settings.budget_enforcement_enabled else MODE_OFF
        source = "deployment_default"
    return {
        "mode": mode,
        "source": source,
        "enforced": mode == MODE_ENFORCE,
        # What this mode does to a commitment that would breach the cap. The words are the contract
        # the screens render, so a screen never infers "off" from the absence of a refusal.
        "effect": "refuses_over_cap" if mode == MODE_ENFORCE else "records_only",
    }


async def set_enforcement(session: AsyncSession, tenant: Tenant, *, mode: str,
                          actor_id: str | None, reason: str = "") -> dict:
    """Record the tenant's own decision. Refuses a mode nothing would honour."""
    wanted = (mode or "").strip().lower()
    if wanted not in MODES:
        raise BudgetError(
            f"unknown budget enforcement mode {wanted!r}: use one of {', '.join(MODES)}",
            code="budget_unknown_mode",
        )
    before = enforcement_state(tenant)
    tenant.budget_enforcement = wanted
    await session.flush()
    after = enforcement_state(tenant)
    log.warning("budget enforcement for tenant %s: %s -> %s by %s", tenant.slug, before["mode"],
                after["mode"], actor_id)
    return {"before": before, "after": after, "reason": (reason or "").strip()[:400],
            "actor_id": actor_id}


def jsonable(value):
    """Decimals as strings, for audit payloads and API responses (JSON has no exact decimal)."""
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {key: jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(item) for item in value]
    return value


async def resolve_for(session: AsyncSession, tenant: Tenant, *, cost_center_id: str | None,
                      category_code: str | None, on: datetime | None = None) -> Budget | None:
    """The active envelope covering a document's scope on a date, or None.

    None is a normal answer: most documents are not coded to a budget, and a tenant that never
    creates one must never notice this code exists.
    """
    if not cost_center_id and not category_code:
        return None
    on = on or datetime.now(UTC)
    query = select(Budget).where(Budget.tenant_id == tenant.id, Budget.deleted_at.is_(None),
                                 Budget.status == "active", Budget.period_start <= on,
                                 Budget.period_end >= on)
    query = query.where(Budget.cost_center_id == cost_center_id) if cost_center_id else query
    query = query.where(Budget.category_code == category_code) if category_code else query
    return (await session.execute(query)).scalars().first()


async def _sum(session: AsyncSession, budget_id: str, kind: str) -> Decimal:
    total = (await session.execute(
        select(func.coalesce(func.sum(BudgetLedgerEntry.amount_base), 0))
        .where(BudgetLedgerEntry.budget_id == budget_id, BudgetLedgerEntry.kind == kind)
    )).scalar_one()
    return numbers.money(total)


async def budget_state(session: AsyncSession, tenant_id: str, budget_id: str) -> dict:
    """Committed, consumed and available, derived from the ledger every time."""
    budget = (await session.execute(
        select(Budget).where(Budget.id == budget_id, Budget.tenant_id == tenant_id)
    )).scalar_one()
    # A reversal undoes a consumption (goods refused at inspection): the spend goes back to being a
    # commitment, so it is added back to committed and taken off consumed.
    committed = await _sum(session, budget_id, COMMIT) - await _sum(session, budget_id, CONSUME) \
        - await _sum(session, budget_id, RELEASE) + await _sum(session, budget_id, REVERSAL)
    consumed = (await _sum(session, budget_id, CONSUME) - await _sum(session, budget_id, REVERSAL)
                - await _sum(session, budget_id, CREDIT))
    committed = max(committed, Decimal("0"))
    return {
        "budget_id": budget.id,
        "code": budget.code,
        "currency": budget.currency,
        "amount": numbers.money(budget.amount),
        "committed": numbers.money(committed),
        "consumed": numbers.money(consumed),
        "available": numbers.money(budget.amount - committed - consumed),
    }


async def budget_ledger(session: AsyncSession, tenant_id: str, budget_id: str,
                        *, limit: int = 200) -> list[dict]:
    """Every movement against a budget, newest first: the drill-down behind the three numbers.

    Each row names the document that caused it (`ref_type`, `ref_id`), so a screen can link straight
    to the requisition, order, receipt or invoice instead of showing an unexplained total.
    """
    rows = list((await session.execute(
        select(BudgetLedgerEntry).where(BudgetLedgerEntry.budget_id == budget_id,
                                        BudgetLedgerEntry.tenant_id == tenant_id)
        .order_by(BudgetLedgerEntry.created_at.desc()).limit(max(1, min(limit, 1000)))
    )).scalars().all())
    return [{"id": row.id, "kind": row.kind, "amount": str(numbers.money(row.amount)),
             "currency": row.currency, "amount_base": str(numbers.money(row.amount_base)),
             "rate_to_base": str(row.rate_to_base), "ref_type": row.ref_type, "ref_id": row.ref_id,
             "actor_type": row.actor_type, "actor_id": row.actor_id, "reason": row.reason,
             "created_at": row.created_at.isoformat() if row.created_at else None} for row in rows]


async def _lock(session: AsyncSession, tenant_id: str, budget_id: str) -> Budget:
    """Lock the budget row so two documents cannot both pass the availability check."""
    return (await session.execute(
        select(Budget).where(Budget.id == budget_id, Budget.tenant_id == tenant_id).with_for_update()
    )).scalar_one()


async def _entry(session: AsyncSession, tenant: Tenant, budget: Budget, *, kind: str, amount: Decimal,
                 currency: str, ref_type: str, ref_id: str, actor_type: str = "system",
                 actor_id: str | None = None, reason: str = "") -> BudgetLedgerEntry:
    if kind not in KINDS:
        raise BudgetError(f"unknown ledger kind {kind}", code="budget_rule")
    amount = numbers.money(amount)
    if amount <= 0:
        raise BudgetError("a ledger movement must be positive", code="budget_rule")
    rate = await get_fx_rate(session, currency.upper()[:3], budget.currency, tenant_id=tenant.id)
    entry = BudgetLedgerEntry(
        tenant_id=tenant.id, budget_id=budget.id, kind=kind, amount=amount,
        currency=currency.upper()[:3], rate_to_base=numbers.money(rate, 10),
        amount_base=numbers.money(amount * rate), ref_type=ref_type, ref_id=ref_id,
        actor_type=actor_type, actor_id=actor_id, reason=reason[:400],
        created_at=datetime.now(UTC),
    )
    session.add(entry)
    await session.flush()
    return entry


async def _existing(session: AsyncSession, budget_id: str, *, kind: str, ref_type: str,
                    ref_id: str) -> BudgetLedgerEntry | None:
    return (await session.execute(
        select(BudgetLedgerEntry).where(BudgetLedgerEntry.budget_id == budget_id,
                                        BudgetLedgerEntry.kind == kind,
                                        BudgetLedgerEntry.ref_type == ref_type,
                                        BudgetLedgerEntry.ref_id == ref_id)
    )).scalars().first()


async def commit(session: AsyncSession, tenant: Tenant, budget: Budget, *, amount: Decimal,
                 ref_type: str, ref_id: str, currency: str | None = None, actor_type: str = "system",
                 actor_id: str | None = None, reason: str = "") -> BudgetLedgerEntry:
    """Commit an amount. Idempotent per (kind, ref_type, ref_id); refused above the cap.

    This always checks. It used to take ``enforce=False``, which made "record a commitment nobody
    approved" a public entry point: any caller could hold money the cap never allowed and the ledger
    would look exactly like one that had been checked. The one path that records without checking is
    the gate below, and only while the tenant's mode is ``off`` - where "off" is the tenant's own
    visible decision rather than a default nobody looked at.
    """
    await _lock(session, tenant.id, budget.id)
    existing = await _existing(session, budget.id, kind=COMMIT, ref_type=ref_type, ref_id=ref_id)
    if existing:
        return existing
    state = await budget_state(session, tenant.id, budget.id)
    rate = await get_fx_rate(session, (currency or budget.currency).upper()[:3], budget.currency,
                             tenant_id=tenant.id)
    if numbers.money(amount * rate) > state["available"]:
        raise BudgetExceeded(
            f"{ref_type} {ref_id} needs {numbers.money(amount * rate)} {budget.currency} but "
            f"budget {budget.code} has {state['available']} available",
            code="budget_rule",
        )
    return await _record(session, tenant, budget, amount=amount, currency=currency,
                        ref_type=ref_type, ref_id=ref_id, actor_type=actor_type, actor_id=actor_id,
                        reason=reason)


async def _record(session: AsyncSession, tenant: Tenant, budget: Budget, *, amount: Decimal,
                  ref_type: str, ref_id: str, currency: str | None = None,
                  actor_type: str = "system", actor_id: str | None = None,
                  reason: str = "") -> BudgetLedgerEntry:
    """Write the commitment. No cap check: the caller has already decided (see `commit_document`)."""
    return await _entry(session, tenant, budget, kind=COMMIT, amount=amount,
                        currency=currency or budget.currency, ref_type=ref_type, ref_id=ref_id,
                        actor_type=actor_type, actor_id=actor_id, reason=reason)


async def consume(session: AsyncSession, tenant: Tenant, budget: Budget, *, amount: Decimal,
                  ref_type: str, ref_id: str, currency: str | None = None,
                  actor_type: str = "system", actor_id: str | None = None,
                  reason: str = "") -> BudgetLedgerEntry:
    """Turn a commitment into actual spend (a receipt or an invoice arrived)."""
    await _lock(session, tenant.id, budget.id)
    existing = await _existing(session, budget.id, kind=CONSUME, ref_type=ref_type, ref_id=ref_id)
    if existing:
        return existing
    state = await budget_state(session, tenant.id, budget.id)
    rate = await get_fx_rate(session, (currency or budget.currency).upper()[:3], budget.currency,
                             tenant_id=tenant.id)
    requested = numbers.money(amount * rate)
    if requested > state["committed"]:
        # Actual spend cannot exceed what was committed for it: that would be a movement nobody
        # approved, and it would make the three numbers stop reconciling.
        raise BudgetError(
            f"cannot consume {requested} {budget.currency} on budget {budget.code}: only "
            f"{state['committed']} is committed",
            code="budget_rule",
        )
    return await _entry(session, tenant, budget, kind=CONSUME, amount=amount,
                        currency=currency or budget.currency, ref_type=ref_type, ref_id=ref_id,
                        actor_type=actor_type, actor_id=actor_id, reason=reason)


async def release(session: AsyncSession, tenant: Tenant, budget: Budget, *, amount: Decimal,
                  ref_type: str, ref_id: str, currency: str | None = None,
                  actor_type: str = "system", actor_id: str | None = None,
                  reason: str = "") -> BudgetLedgerEntry:
    """Give a commitment back (the document was cancelled or rejected)."""
    await _lock(session, tenant.id, budget.id)
    existing = await _existing(session, budget.id, kind=RELEASE, ref_type=ref_type, ref_id=ref_id)
    if existing:
        return existing
    state = await budget_state(session, tenant.id, budget.id)
    requested = numbers.money(amount * await get_fx_rate(session, (currency or budget.currency).upper()[:3],
                                                         budget.currency, tenant_id=tenant.id))
    if requested > state["committed"]:
        raise BudgetError(
            f"cannot release {requested} {budget.currency} from budget {budget.code}: "
            f"only {state['committed']} is committed",
            code="budget_rule",
        )
    return await _entry(session, tenant, budget, kind=RELEASE, amount=amount,
                        currency=currency or budget.currency, ref_type=ref_type, ref_id=ref_id,
                        actor_type=actor_type, actor_id=actor_id, reason=reason)


async def release_document(session: AsyncSession, tenant: Tenant, *, cost_center_id: str | None,
                            category_code: str | None, ref_type: str, ref_id: str,
                            actor_id: str | None = None, reason: str = "") -> dict:
    """Give back whatever a cancelled document still holds, and nothing more.

    Cancelling a requisition or an order must not leave a reservation behind that blocks the next
    purchase. The amount released is what the ledger says that reference still has open, so a
    half-consumed order only returns the remainder. Silent when the document is not budgeted.
    """
    budget = await resolve_for(session, tenant, cost_center_id=cost_center_id,
                               category_code=category_code)
    if not budget:
        return {"released": False, "reason": "no budget for this scope"}
    await _lock(session, tenant.id, budget.id)
    committed = await _sum(session, budget.id, COMMIT) - await _sum(session, budget.id, CONSUME) \
        - await _sum(session, budget.id, RELEASE) + await _sum(session, budget.id, REVERSAL)
    rows = list((await session.execute(
        select(BudgetLedgerEntry).where(BudgetLedgerEntry.budget_id == budget.id,
                                        BudgetLedgerEntry.ref_type == ref_type,
                                        BudgetLedgerEntry.ref_id == ref_id)
    )).scalars().all())
    held = Decimal("0")
    for row in rows:
        if row.kind in {COMMIT, REVERSAL}:
            held += row.amount_base
        elif row.kind in {CONSUME, RELEASE}:
            held -= row.amount_base
    held = numbers.money(min(max(held, Decimal("0")), max(committed, Decimal("0"))))
    if held <= 0:
        return {"released": False, "budget_id": budget.id, "amount": "0",
                "reason": "nothing open on this reference"}
    entry = await _entry(session, tenant, budget, kind=RELEASE, amount=held,
                         currency=budget.currency, ref_type=ref_type, ref_id=ref_id,
                         actor_type="user" if actor_id else "system", actor_id=actor_id,
                         reason=reason or f"released on cancellation of {ref_type} {ref_id}")
    return {"released": True, "budget_id": budget.id, "entry_id": entry.id,
            "amount": str(held), "state": jsonable(await budget_state(session, tenant.id, budget.id))}


async def open_commitment(session: AsyncSession, tenant: Tenant, *, ref_type: str, ref_id: str,
                          consumed_refs: list[tuple[str, str]] | None = None) -> dict:
    """What a document still holds on its budget, without moving anything.

    The same arithmetic `release_reference` uses, exposed for the screens: a dialog that promises money
    back has to read the ledger, because the order amount is not the answer when the order is not
    coded to a budget, when the remainder was already released on close, or when a receipt consumed
    part of it.
    """
    pairs = [(ref_type, ref_id), *(consumed_refs or [])]
    rows = list((await session.execute(
        select(BudgetLedgerEntry).where(BudgetLedgerEntry.tenant_id == tenant.id,
                                        BudgetLedgerEntry.ref_type.in_({pair[0] for pair in pairs}),
                                        BudgetLedgerEntry.ref_id.in_({pair[1] for pair in pairs}))
    )).scalars().all())
    mine = {(ref_type, ref_id)}
    if not rows:
        return {"amount": "0", "currency": "", "budgeted": False}
    held_total = Decimal("0")
    currency = ""
    for budget_id in {row.budget_id for row in rows}:
        budget = (await session.execute(
            select(Budget).where(Budget.id == budget_id, Budget.tenant_id == tenant.id))).scalar_one()
        held = Decimal("0")
        for row in rows:
            if row.budget_id != budget_id:
                continue
            own = (row.ref_type, row.ref_id) in mine
            if own and row.kind in {COMMIT, REVERSAL}:
                held += row.amount_base
            elif own and row.kind == RELEASE:
                held -= row.amount_base
            elif not own and row.kind == CONSUME:
                held -= row.amount_base
            elif not own and row.kind == REVERSAL:
                held += row.amount_base
        state = await budget_state(session, tenant.id, budget.id)
        held = numbers.money(min(max(held, Decimal("0")), max(state["committed"], Decimal("0"))))
        held_total += held
        currency = currency or budget.currency
    return {"amount": str(numbers.money(held_total)), "currency": currency, "budgeted": True}


async def release_reference(session: AsyncSession, tenant: Tenant, *, ref_type: str, ref_id: str,
                           consumed_refs: list[tuple[str, str]] | None = None,
                           actor_id: str | None = None, reason: str = "") -> dict:
    """Release what a cancelled document still holds, found through the ledger rather than its paper.

    `release_document` resolves the budget from the document's requisition, which is the right route
    while the requisition still exists. A cancellation has to work when it does not: the requisition
    may be gone or recoded, and the order still holds money. The ledger the order itself wrote is the
    durable record of where that money is held, so it is what gets read here.

    Only the open part is released. What the document consumed is not held any more, and the goods
    arriving is when that happened — a receipt consumes against *its own* reference, not the order's,
    so `consumed_refs` names the documents whose spend belongs to this one. Without it the order
    would look as if it still held everything and the release would be refused by the budget for
    over-releasing, which is how a cancellation would silently stop giving money back.

    A budget that does not reconcile is logged and skipped rather than undoing the cancellation,
    exactly as a delivery is never lost to a budget mismatch.
    """
    pairs = [(ref_type, ref_id), *(consumed_refs or [])]
    rows = list((await session.execute(
        select(BudgetLedgerEntry).where(BudgetLedgerEntry.tenant_id == tenant.id,
                                        BudgetLedgerEntry.ref_type.in_({pair[0] for pair in pairs}),
                                        BudgetLedgerEntry.ref_id.in_({pair[1] for pair in pairs}))
    )).scalars().all())
    mine = {(ref_type, ref_id)}
    if not rows:
        return {"released": False, "amount": "0", "consumed_kept": "0",
                "reason": "nothing committed on this reference"}

    movements: list[dict] = []
    released_total = Decimal("0")
    consumed_total = Decimal("0")
    currency = ""
    for budget_id in {row.budget_id for row in rows}:
        budget = (await session.execute(
            select(Budget).where(Budget.id == budget_id, Budget.tenant_id == tenant.id))).scalar_one()
        held = Decimal("0")
        consumed = Decimal("0")
        for row in rows:
            if row.budget_id != budget_id:
                continue
            own = (row.ref_type, row.ref_id) in mine
            if own and row.kind in {COMMIT, REVERSAL}:
                held += row.amount_base
            elif own and row.kind == RELEASE:
                held -= row.amount_base
            if own and row.kind == CONSUME:
                consumed += row.amount_base
            elif row.kind == REVERSAL:
                # A reversal on this document or on a receipt of it returns spend to being held.
                consumed -= row.amount_base
                if not own:
                    held += row.amount_base
            elif not own and row.kind == CONSUME:
                consumed += row.amount_base
                held -= row.amount_base
        consumed = numbers.money(max(consumed, Decimal("0")))
        consumed_total += consumed
        currency = currency or budget.currency
        # Never more than the budget itself still holds: the cap that keeps a release honest when
        # another document's movements are also in the ledger.
        state = await budget_state(session, tenant.id, budget.id)
        held = numbers.money(min(max(held, Decimal("0")), max(state["committed"], Decimal("0"))))
        if held <= 0:
            continue
        # `release` is idempotent per (kind, ref_type, ref_id) and returns the row it already wrote.
        # Counting that row's amount again would report a release that happened earlier as this one.
        if await _existing(session, budget.id, kind=RELEASE, ref_type=ref_type, ref_id=ref_id):
            continue
        try:
            entry = await release(session, tenant, budget, amount=held, currency=budget.currency,
                                  ref_type=ref_type, ref_id=ref_id,
                                  actor_type="user" if actor_id else "system", actor_id=actor_id,
                                  reason=reason or f"released on cancellation of {ref_type} {ref_id}")
        except BudgetError as exc:
            log.warning("could not release %s %s on budget %s: %s", ref_type, ref_id, budget.code, exc)
            movements.append({"budget_id": budget.id, "code": budget.code, "released": "0",
                              "error": str(exc)})
            continue
        released_total += entry.amount_base
        movements.append({"budget_id": budget.id, "code": budget.code, "entry_id": entry.id,
                          "released": str(entry.amount_base), "currency": budget.currency})
    return {"released": released_total > 0, "amount": str(numbers.money(released_total)),
            "currency": currency, "consumed_kept": str(numbers.money(consumed_total)),
            "movements": movements}


async def reverse_consumption(session: AsyncSession, tenant: Tenant, budget: Budget, *, amount: Decimal,
                              ref_type: str, ref_id: str, currency: str | None = None,
                              actor_type: str = "system", actor_id: str | None = None,
                              reason: str = "") -> BudgetLedgerEntry:
    """Undo a consumption: goods that were received and then refused at inspection.

    The spend returns to being a commitment on the same document, so the money is still held against
    the budget (the order has not been cancelled) but it is no longer spent. Idempotent per
    (reversal, ref_type, ref_id), and it can never reverse more than was actually consumed.
    """
    await _lock(session, tenant.id, budget.id)
    existing = await _existing(session, budget.id, kind=REVERSAL, ref_type=ref_type, ref_id=ref_id)
    if existing:
        return existing
    state = await budget_state(session, tenant.id, budget.id)
    requested = numbers.money(amount * await get_fx_rate(
        session, (currency or budget.currency).upper()[:3], budget.currency, tenant_id=tenant.id))
    if requested > state["consumed"]:
        raise BudgetError(
            f"cannot reverse {requested} {budget.currency} on budget {budget.code}: only "
            f"{state['consumed']} has been consumed",
            code="budget_rule",
        )
    return await _entry(session, tenant, budget, kind=REVERSAL, amount=amount,
                        currency=currency or budget.currency, ref_type=ref_type, ref_id=ref_id,
                        actor_type=actor_type, actor_id=actor_id, reason=reason)


async def reverse_document_consumption(session: AsyncSession, tenant: Tenant, *,
                                       cost_center_id: str | None, category_code: str | None,
                                       ref_type: str, ref_id: str, actor_id: str | None = None,
                                       reason: str = "") -> dict:
    """Reverse whatever a document still has consumed, and nothing more.

    Called when a delivery is refused at inspection: the receipt stands as a record of what arrived,
    but the money it consumed is no longer spent. Silent when the document is not budgeted or has
    nothing consumed.
    """
    budget = await resolve_for(session, tenant, cost_center_id=cost_center_id,
                               category_code=category_code)
    if not budget:
        return {"reversed": False, "reason": "no budget for this scope"}
    await _lock(session, tenant.id, budget.id)
    rows = list((await session.execute(
        select(BudgetLedgerEntry).where(BudgetLedgerEntry.budget_id == budget.id,
                                        BudgetLedgerEntry.ref_type == ref_type,
                                        BudgetLedgerEntry.ref_id == ref_id)
    )).scalars().all())
    spent = Decimal("0")
    for row in rows:
        if row.kind == CONSUME:
            spent += row.amount_base
        elif row.kind == REVERSAL:
            spent -= row.amount_base
    spent = numbers.money(spent)
    if spent <= 0:
        return {"reversed": False, "budget_id": budget.id, "amount": "0",
                "reason": "nothing consumed on this reference"}
    entry = await reverse_consumption(session, tenant, budget, amount=spent,
                                      currency=budget.currency, ref_type=ref_type, ref_id=ref_id,
                                      actor_type="user" if actor_id else "system", actor_id=actor_id,
                                      reason=reason or f"reversed on rejection of {ref_type} {ref_id}")
    return {"reversed": True, "budget_id": budget.id, "entry_id": entry.id, "amount": str(spent),
            "state": jsonable(await budget_state(session, tenant.id, budget.id))}


async def reverse_reference(session: AsyncSession, tenant: Tenant, *, ref_type: str, ref_id: str,
                           actor_id: str | None = None, reason: str = "") -> dict:
    """Reverse what a document consumed, found through the ledger rather than through its paperwork.

    A void has to work even when the document's requisition is gone or recoded, so the budget is taken
    from the ledger entries the document itself wrote. Reverses every budget that reference touched.
    """
    rows = list((await session.execute(
        select(BudgetLedgerEntry).where(BudgetLedgerEntry.tenant_id == tenant.id,
                                        BudgetLedgerEntry.ref_type == ref_type,
                                        BudgetLedgerEntry.ref_id == ref_id,
                                        BudgetLedgerEntry.kind.in_([CONSUME, REVERSAL]))
    )).scalars().all())
    if not rows:
        return {"reversed": False, "reason": "nothing consumed on this reference"}
    results = []
    for budget_id in {row.budget_id for row in rows}:
        budget = (await session.execute(
            select(Budget).where(Budget.id == budget_id, Budget.tenant_id == tenant.id))).scalar_one()
        spent = Decimal("0")
        for row in rows:
            if row.budget_id != budget_id:
                continue
            spent += row.amount_base if row.kind == CONSUME else -row.amount_base
        spent = numbers.money(spent)
        if spent <= 0:
            continue
        entry = await reverse_consumption(session, tenant, budget, amount=spent,
                                          currency=budget.currency, ref_type=ref_type, ref_id=ref_id,
                                          actor_type="user" if actor_id else "system", actor_id=actor_id,
                                          reason=reason or f"reversed {ref_type} {ref_id}")
        results.append({"budget_id": budget.id, "entry_id": entry.id, "amount": str(spent)})
    if not results:
        return {"reversed": False, "reason": "nothing consumed on this reference"}
    return {"reversed": True, "movements": results}


async def credit(session: AsyncSession, tenant: Tenant, budget: Budget, *, amount: Decimal,
                  ref_type: str, ref_id: str, currency: str | None = None, actor_type: str = "system",
                  actor_id: str | None = None, reason: str = "") -> BudgetLedgerEntry:
    """A credit note reduces what was spent: the money returns to available, the document stays open.

    Distinct from a reversal on purpose: a reversal says the spend never happened, a credit says the
    supplier gave some of it back. The reference points at the credit note, whose own row points at the
    invoice it credits.
    """
    await _lock(session, tenant.id, budget.id)
    existing = await _existing(session, budget.id, kind=CREDIT, ref_type=ref_type, ref_id=ref_id)
    if existing:
        return existing
    state = await budget_state(session, tenant.id, budget.id)
    requested = numbers.money(amount * await get_fx_rate(
        session, (currency or budget.currency).upper()[:3], budget.currency, tenant_id=tenant.id))
    if requested > state["consumed"]:
        raise BudgetError(
            f"cannot credit {requested} {budget.currency} on budget {budget.code}: only "
            f"{state['consumed']} has been consumed",
            code="budget_rule",
        )
    return await _entry(session, tenant, budget, kind=CREDIT, amount=amount,
                        currency=currency or budget.currency, ref_type=ref_type, ref_id=ref_id,
                        actor_type=actor_type, actor_id=actor_id, reason=reason)


async def set_budget_status(session: AsyncSession, tenant: Tenant, budget: Budget, *, status: str,
                            actor_id: str | None = None, reason: str = "") -> dict:
    """Switch an envelope on or off, refusing to switch it off while it still holds money.

    A deactivated budget is invisible to `resolve_for`, so every later document on that scope stops
    being checked against anything while the commitments already made stay on a budget nobody reads.
    The money must come back first (release it, or close the documents that hold it).
    """
    if status not in {"active", "inactive", "closed"}:
        raise BudgetError(f"unknown budget status {status}", code="budget_rule")
    await _lock(session, tenant.id, budget.id)
    state = await budget_state(session, tenant.id, budget.id)
    if status != "active" and state["committed"] > 0:
        raise BudgetError(
            f"budget {budget.code} still holds {state['committed']} {budget.currency} committed: "
            f"release or close those documents before setting it {status}",
            code="budget_rule",
        )
    budget.status = status
    await session.flush()
    await audit(session, tenant_id=tenant.id, action="budget.status_changed", actor_id=actor_id,
                entity_type="budget", entity_id=budget.id,
                after={"code": budget.code, "status": status, "reason": reason[:200],
                       "committed": str(state["committed"]), "consumed": str(state["consumed"])})
    return {"budget_id": budget.id, "status": status, "state": jsonable(state)}


async def grant_override(session: AsyncSession, tenant: Tenant, budget: Budget, *, ref_type: str,
                         ref_id: str, amount: Decimal, reason: str, granted_by: str,
                         currency: str | None = None) -> dict:
    """Grant one document permission to exceed its budget, for a stated amount and a stated reason.

    This is the public grant: it writes a `budget_override` row that `check_and_commit` reads before
    it refuses anything, and it audits the grant so the trail names who allowed it. A grant without
    a reason, an amount, or a named grantor is refused: an override nobody can explain is not an
    override.
    """
    if not (reason or "").strip():
        raise BudgetError("a budget override needs a reason", code="budget_rule")
    if not (granted_by or "").strip():
        raise BudgetError("a budget override needs the person granting it", code="budget_rule")
    amount = numbers.money(amount)
    if amount <= 0:
        raise BudgetError("a budget override needs a positive amount", code="budget_rule")
    currency = (currency or budget.currency).upper()[:3]
    await _lock(session, tenant.id, budget.id)
    existing = await find_override(session, tenant, budget, ref_type=ref_type, ref_id=ref_id)
    if existing:
        # One live grant per document: re-granting replaces the ceiling and the reason, in place.
        row = (await session.execute(
            select(BudgetOverride).where(BudgetOverride.id == existing["override_id"]))).scalar_one()
        before = {"amount": str(row.amount), "reason": row.reason, "granted_by": row.granted_by}
        row.amount, row.currency, row.reason, row.granted_by = amount, currency, reason.strip()[:400], granted_by
        row.granted_at = datetime.now(UTC)
        await session.flush()
        await audit(session, tenant_id=tenant.id, action="budget.override_regranted", actor_id=granted_by,
                    entity_type="budget_override", entity_id=row.id,
                    before=before, after={"amount": str(amount), "reason": reason.strip()[:400]})
        return {**existing, "amount": str(amount), "reason": reason.strip()[:400],
                "granted_by": granted_by, "regranted": True}

    row = BudgetOverride(tenant_id=tenant.id, budget_id=budget.id, ref_type=ref_type, ref_id=ref_id,
                         amount=amount, currency=currency, reason=reason.strip()[:400],
                         granted_by=granted_by, granted_at=datetime.now(UTC), status="active")
    session.add(row)
    await session.flush()
    await audit(session, tenant_id=tenant.id, action="budget.override_granted", actor_id=granted_by,
                entity_type="budget_override", entity_id=row.id,
                after={"budget_id": budget.id, "ref_type": ref_type, "ref_id": ref_id,
                       "amount": str(amount), "currency": currency, "reason": reason.strip()[:400],
                       "granted_by": granted_by})
    return {"granted": True, "override_id": row.id, "budget_id": budget.id, "ref_type": ref_type,
            "ref_id": ref_id, "amount": str(amount), "currency": currency,
            "reason": reason.strip()[:400], "granted_by": granted_by,
            "state": jsonable(await budget_state(session, tenant.id, budget.id))}


async def find_override(session: AsyncSession, tenant: Tenant, budget: Budget, *, ref_type: str,
                        ref_id: str) -> dict | None:
    """The live grant for one document, if any. Read by the refusal path before it refuses."""
    row = (await session.execute(
        select(BudgetOverride).where(BudgetOverride.tenant_id == tenant.id,
                                     BudgetOverride.budget_id == budget.id,
                                     BudgetOverride.ref_type == ref_type,
                                     BudgetOverride.ref_id == ref_id,
                                     BudgetOverride.status == "active")
    )).scalars().first()
    if not row:
        return None
    return {"override_id": row.id, "budget_id": row.budget_id, "ref_type": row.ref_type,
            "ref_id": row.ref_id, "amount": str(numbers.money(row.amount)), "currency": row.currency,
            "reason": row.reason, "granted_by": row.granted_by,
            "granted_at": row.granted_at.isoformat() if row.granted_at else None}


async def revoke_override(session: AsyncSession, tenant: Tenant, override_id: str, *, actor_id: str,
                          reason: str = "") -> dict:
    """Stop honouring a grant. The row stays: the history of who allowed what is not deletable."""
    row = (await session.execute(
        select(BudgetOverride).where(BudgetOverride.id == override_id,
                                     BudgetOverride.tenant_id == tenant.id)
    )).scalar_one_or_none()
    if not row:
        raise BudgetError(f"override {override_id} not found", code="budget_rule")
    if row.status == "revoked":
        return {"revoked": True, "override_id": row.id, "already": True}
    row.status = "revoked"
    row.revoked_at = datetime.now(UTC)
    row.revoked_by = actor_id
    row.revoke_reason = (reason or "")[:400]
    await session.flush()
    await audit(session, tenant_id=tenant.id, action="budget.override_revoked", actor_id=actor_id,
                entity_type="budget_override", entity_id=row.id,
                after={"reason": row.revoke_reason, "ref_type": row.ref_type, "ref_id": row.ref_id})
    return {"revoked": True, "override_id": row.id, "ref_type": row.ref_type, "ref_id": row.ref_id}


async def override_commit(session: AsyncSession, tenant: Tenant, budget: Budget, *, amount: Decimal,
                          ref_type: str, ref_id: str, reason: str, actor_id: str,
                          currency: str | None = None) -> dict:
    """Let one document exceed the cap, on a named person's authority and with a stated reason.

    This is the only path that may take a budget past its cap. The movement carries the override
    reason on the ledger entry itself and the decision comes back to the caller to audit and report.
    An empty reason is refused: an override nobody can explain is not an override.
    """
    if not (reason or "").strip():
        raise BudgetError("a budget override needs a reason", code="budget_rule")
    await _lock(session, tenant.id, budget.id)
    before = await budget_state(session, tenant.id, budget.id)
    entry = await _entry(session, tenant, budget, kind=COMMIT, amount=amount,
                         currency=currency or budget.currency, ref_type=ref_type, ref_id=ref_id,
                         actor_type="user", actor_id=actor_id,
                         reason=f"OVERRIDE: {reason.strip()}")
    after = await budget_state(session, tenant.id, budget.id)
    log.warning("budget %s overridden by %s for %s %s: %s", budget.code, actor_id, ref_type, ref_id,
                reason.strip()[:200])
    return {"overridden": True, "budget_id": budget.id, "entry_id": entry.id,
            "before": jsonable(before), "after": jsonable(after),
            "requested": str(numbers.money(amount)), "reason": reason.strip()[:400],
            "actor_id": actor_id}


async def check_and_commit(session: AsyncSession, tenant: Tenant, budget: Budget, *, amount: Decimal,
                           ref_type: str, ref_id: str, currency: str | None = None,
                           actor_type: str = "system", actor_id: str | None = None,
                           reason: str = "") -> dict:
    """The enforcement entry point: record the commitment, or refuse it when the cap is breached.

    With `BUDGET_ENFORCEMENT_ENABLED=false` (the default) nothing is ever refused: the commitment is
    recorded and the caller keeps working exactly as it did before the feature existed.
    """
    mode = enforcement_state(tenant)
    enforced = mode["enforced"]
    await _lock(session, tenant.id, budget.id)

    # 1) The same document submitting again is not a second commitment: return what it already holds.
    #    This has to come first, or a document that already holds a grant (or simply resubmits) is
    #    refused for an amount it has already committed.
    already = await _existing(session, budget.id, kind=COMMIT, ref_type=ref_type, ref_id=ref_id)
    if already:
        return {"enforced": enforced, "mode": mode["mode"], "source": mode["source"], "allowed": True,
                "budget": budget.id, "already_committed": True,
                "entry_id": already.id, "state": jsonable(await budget_state(session, tenant.id, budget.id))}

    rate = await get_fx_rate(session, (currency or budget.currency).upper()[:3], budget.currency,
                             tenant_id=tenant.id)
    requested = numbers.money(amount * rate)
    state = await budget_state(session, tenant.id, budget.id)

    if not enforced or requested <= state["available"]:
        await _record(session, tenant, budget, amount=amount, ref_type=ref_type, ref_id=ref_id,
                      currency=currency, actor_type=actor_type, actor_id=actor_id, reason=reason)
        return {"enforced": enforced, "mode": mode["mode"], "source": mode["source"], "allowed": True,
                "budget": budget.id, "recorded_only": not enforced,
                "state": jsonable(await budget_state(session, tenant.id, budget.id))}

    # 2) The grant lookup happens *before* the refusal. A live grant that covers the request turns a
    #    refusal into an allowed, recorded, attributed movement; without one the refusal stands.
    grant = await find_override(session, tenant, budget, ref_type=ref_type, ref_id=ref_id)
    if grant:
        granted = numbers.parse_decimal(grant["amount"]) or Decimal("0")
        granted_rate = await get_fx_rate(session, grant["currency"], budget.currency,
                                         tenant_id=tenant.id)
        if numbers.money(granted * granted_rate) >= requested:
            decision = await override_commit(
                session, tenant, budget, amount=amount, ref_type=ref_type, ref_id=ref_id,
                reason=grant["reason"], actor_id=grant["granted_by"], currency=currency,
            )
            return {"enforced": True, "mode": mode["mode"], "source": mode["source"], "allowed": True,
                    "budget": budget.id, "overridden": True,
                    "override_id": grant["override_id"], "granted_by": grant["granted_by"],
                    "reason": grant["reason"], "state": decision["after"]}

    return {"enforced": True, "mode": mode["mode"], "source": mode["source"], "allowed": False,
            "budget": budget.id, "state": jsonable(state),
            "requested": str(requested),
            "shortfall": str(numbers.money(requested - state["available"]))}


# ------------------------------------------------------------------ the document gate

def _document_label(ref_type: str, ref_id: str, label: str) -> str:
    return label or f"{ref_type} {ref_id}"


def _coding_remedy(ref_type: str, ref_id: str, action: str, note: str) -> list[dict]:
    if ref_type == "requisition":
        return [{"action": action, "permission": "pr:update", "method": "PATCH",
                 "endpoint": f"/api/v1/requests/{ref_id}/coding", "note": note}]
    return [{"action": "charge_through_requisition", "permission": "rfq:create",
             "note": f"{ref_type} {ref_id} takes its coding from the requisition it comes from"}]


def _remedies(code: str, *, ref_type: str, ref_id: str, budget: Budget | None) -> list[dict]:
    """What an operator can actually do about this refusal, with the permission each one needs.

    The list is part of the refusal, not advice in a docstring: a screen renders it as buttons and an
    integration reads it as the next call. Every remedy names the permission that grants it, so a
    caller that cannot act on any of them is told that instead of being offered a dead end.
    """
    if code == "budget_exceeded" and budget is not None:
        return [
            {"action": "grant_override", "permission": "budget:override",
             "method": "POST", "endpoint": f"/api/v1/budgets/{budget.id}/overrides",
             "note": "lets this one document exceed the cap, on a named person's authority and reason"},
            {"action": "raise_cap", "permission": "budget:write",
             "method": "PATCH", "endpoint": f"/api/v1/budgets/{budget.id}",
             "note": "change the envelope's amount so the commitment fits"},
        ]
    # A coding link is only a remedy for a requisition: the coding route takes a requisition id, so
    # offering it for an order would send the caller to a request that does not exist. An order is
    # charged through the requisition it comes from, and the remedy says that instead.
    if code == "budget_no_envelope":
        return [
            {"action": "create_envelope", "permission": "budget:write",
             "method": "POST", "endpoint": "/api/v1/budgets",
             "note": "no active envelope covers this scope and period"},
            *_coding_remedy(ref_type, ref_id, "recode_document",
                            "charge the document to a scope that has an envelope"),
        ]
    if code == "budget_uncoded":
        return _coding_remedy(ref_type, ref_id, "code_document",
                              "set the cost centre and the category the document is charged to")
    if code == "budget_amount_missing":
        if ref_type != "requisition":
            return [{"action": "set_amount", "permission": "rfq:create",
                     "note": "a commitment of zero cannot be measured against a cap"}]
        return [
            {"action": "set_estimate", "permission": "pr:update",
             "method": "PATCH", "endpoint": f"/api/v1/requests/{ref_id}",
             "note": "a commitment of zero cannot be measured against a cap"},
        ]
    return []


async def commit_document(session: AsyncSession, tenant: Tenant, *, ref_type: str, ref_id: str,
                          amount: Decimal | None, currency: str | None = None,
                          cost_center_id: str | None = None, category_code: str | None = None,
                          actor_type: str = "system", actor_id: str | None = None,
                          reason: str = "", label: str = "") -> dict:
    """The one gate every document that creates a commitment goes through.

    Returns a decision. Raises `BudgetRefused` when the tenant enforces and the document cannot be
    committed; with the mode off it refuses nothing and says so (`recorded_only`, and why nothing was
    recorded when nothing was), because a decision that is silently absent is how a control looks
    present and does nothing.

    Why one function: the same rules were reached from four places - the submit route, the intake
    transitions that mark a requisition ready, RFQ creation and the order that hardens the award - and
    each one had its own idea of when to check. A requisition could reach an award with no commitment
    at all because the only check was on submit, and an uncoded document was checked by nothing.
    """
    state = enforcement_state(tenant)
    document = _document_label(ref_type, ref_id, label)
    budget = await resolve_for(session, tenant, cost_center_id=cost_center_id,
                               category_code=category_code)
    amount_value = numbers.money(amount) if amount is not None else Decimal("0")

    if not state["enforced"]:
        decision = {"mode": state["mode"], "source": state["source"], "enforced": False,
                    "allowed": True, "recorded_only": True, "document": document,
                    "budget": budget.id if budget else None,
                    "budget_code": budget.code if budget else None}
        if budget is not None and amount_value > 0:
            # The same guard `check_and_commit` applies, and it has to be here too. With enforcement
            # off this arm wrote straight to the ledger, so submitting a request twice - or submitting
            # it and then creating its RFQ, which both call this gate for the same reference - left a
            # second COMMIT row for the same document. `available` is derived from the ledger, so that
            # permanently understates the envelope, and when the tenant later turns enforcement on,
            # valid documents are refused against commitments nobody made. The ledger is append-only
            # and has no per-duplicate reversal, so the repair would be manual entries.
            await _lock(session, tenant.id, budget.id)
            already = await _existing(session, budget.id, kind=COMMIT, ref_type=ref_type,
                                      ref_id=ref_id)
            if already:
                decision.update({"already_committed": True, "entry_id": already.id,
                                 "state": jsonable(await budget_state(session, tenant.id, budget.id))})
                decision["notice"] = (
                    f"{document} already holds a commitment on budget {budget.code}; this call "
                    "returned it and wrote nothing")
                return decision
            entry = await _record(session, tenant, budget, amount=amount_value, currency=currency,
                                  ref_type=ref_type, ref_id=ref_id, actor_type=actor_type,
                                  actor_id=actor_id, reason=reason)
            decision["entry_id"] = entry.id
            decision["state"] = jsonable(await budget_state(session, tenant.id, budget.id))
            decision["notice"] = (
                f"budget {budget.code} recorded this commitment; enforcement is off for this tenant, "
                "so nothing was refused")
        else:
            # Coded first, then priced, then covered: the order an operator would fix them in.
            decision["not_recorded"] = (
                "uncoded" if not (cost_center_id and category_code)
                else "no_amount" if amount_value <= 0 else "no_envelope")
            decision["notice"] = (
                f"nothing was recorded for {document} ({decision['not_recorded']}); enforcement is off "
                "for this tenant, so it was not refused either")
        return decision

    # --- enforced ---------------------------------------------------------------
    if not (cost_center_id and category_code):
        raise BudgetRefused(
            f"{document} is not coded to a budget: set a cost centre and a category before it can "
            f"commit spending. Budget enforcement is on for tenant {tenant.slug}.",
            code="budget_uncoded",
            detail={"mode": state["mode"], "source": state["source"], "document": document,
                    "cost_center_id": cost_center_id, "category_code": category_code,
                    "remedies": _remedies("budget_uncoded", ref_type=ref_type, ref_id=ref_id,
                                          budget=None)},
        )
    if amount_value <= 0:
        raise BudgetRefused(
            f"{document} has no amount to commit, so no envelope can hold it. Budget enforcement is "
            f"on for tenant {tenant.slug}.",
            code="budget_amount_missing",
            detail={"mode": state["mode"], "source": state["source"], "document": document,
                    "remedies": _remedies("budget_amount_missing", ref_type=ref_type, ref_id=ref_id,
                                          budget=None)},
        )
    if budget is None:
        raise BudgetRefused(
            f"{document} is charged to cost centre {cost_center_id} / category {category_code}, and no "
            f"active envelope covers that scope today. Budget enforcement is on for tenant "
            f"{tenant.slug}.",
            code="budget_no_envelope",
            detail={"mode": state["mode"], "source": state["source"], "document": document,
                    "cost_center_id": cost_center_id, "category_code": category_code,
                    "remedies": _remedies("budget_no_envelope", ref_type=ref_type, ref_id=ref_id,
                                          budget=None)},
        )

    decision = await check_and_commit(session, tenant, budget, amount=amount_value,
                                      ref_type=ref_type, ref_id=ref_id, currency=currency,
                                      actor_type=actor_type, actor_id=actor_id, reason=reason)
    if decision["allowed"]:
        return decision

    state_now = decision["state"]
    detail = {
        "mode": state["mode"], "source": state["source"], "document": document,
        "budget_id": budget.id, "budget_code": budget.code, "currency": state_now["currency"],
        "cap": state_now["amount"], "committed": state_now["committed"],
        "consumed": state_now["consumed"], "available": state_now["available"],
        "requested": decision["requested"], "shortfall": decision["shortfall"],
        "remedies": _remedies("budget_exceeded", ref_type=ref_type, ref_id=ref_id, budget=budget),
    }
    raise BudgetRefused(
        f"{document} needs {decision['requested']} {state_now['currency']} but budget {budget.code} "
        f"has {state_now['available']} available (short {decision['shortfall']}). Grant an override "
        "with a reason, or raise the cap.",
        code="budget_exceeded",
        detail=detail,
    )


async def require_committed(session: AsyncSession, tenant: Tenant, *, ref_type: str,
                            ref_id: str) -> dict:
    """Whether this document already holds a commitment, and the state behind it.

    Used by the routes that advance a document (RFQ creation above all): they ask whether the money
    was decided, not whether the document merely looks ready. `clarification_resolved` is a statement
    about questions, never about budget.
    """
    entry = (await session.execute(
        select(BudgetLedgerEntry).where(BudgetLedgerEntry.tenant_id == tenant.id,
                                        BudgetLedgerEntry.kind == COMMIT,
                                        BudgetLedgerEntry.ref_type == ref_type,
                                        BudgetLedgerEntry.ref_id == ref_id)
    )).scalars().first()
    if entry is None:
        return {"committed": False}
    return {"committed": True, "entry_id": entry.id, "budget_id": entry.budget_id,
            "amount": str(entry.amount_base), "currency": entry.currency}
