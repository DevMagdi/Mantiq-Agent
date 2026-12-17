"""Budget control: commitment, consumption, release, and the arithmetic that must never drift.

The ledger is append-only, so every number here is derived from entries rather than stored on the
budget row: committed + consumed + available always reconciles against the cap, and a release can
never release more than was committed.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select
from tenant_db import bound_session

from app.db.models.entities import BudgetLedgerEntry, Tenant
from app.services import budget as budget_service


async def _tenant(session) -> Tenant:
    return (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()


async def _new_budget(session, tenant, *, amount="100000", currency="EGP", category="STEEL"):
    return await budget_service.create_budget(
        session, tenant, code=f"B-{category}-{amount}", name="Steel Q3", name_ar="صلب الربع الثالث",
        period_start=datetime(2026, 7, 1, tzinfo=UTC), period_end=datetime(2026, 9, 30, tzinfo=UTC),
        cost_center_id=None, category_code=category, amount=Decimal(amount), currency=currency,
        actor_id=None,
    )


async def test_a_new_budget_has_nothing_committed_or_consumed():
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        budget = await _new_budget(session, tenant)
        state = await budget_service.budget_state(session, tenant.id, budget.id)
        assert state["amount"] == Decimal("100000")
        assert state["committed"] == Decimal("0")
        assert state["consumed"] == Decimal("0")
        assert state["available"] == Decimal("100000")


async def test_a_commit_reduces_available_and_keeps_the_ledger():
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        budget = await _new_budget(session, tenant)
        await budget_service.commit(session, tenant, budget, amount=Decimal("30000"),
                                    ref_type="requisition", ref_id="pr-1", reason="award")
        state = await budget_service.budget_state(session, tenant.id, budget.id)
        assert state["committed"] == Decimal("30000")
        assert state["available"] == Decimal("70000")
        entries = list((await session.execute(
            select(BudgetLedgerEntry).where(BudgetLedgerEntry.budget_id == budget.id))).scalars().all())
        assert [entry.kind for entry in entries] == ["commit"]
        assert entries[0].amount == Decimal("30000")
        assert entries[0].ref_type == "requisition"


async def test_a_commit_above_available_is_refused_and_writes_nothing():
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        budget = await _new_budget(session, tenant, amount="1000")
        with pytest.raises(budget_service.BudgetExceeded):
            await budget_service.commit(session, tenant, budget, amount=Decimal("1000.01"),
                                        ref_type="requisition", ref_id="pr-2")
        state = await budget_service.budget_state(session, tenant.id, budget.id)
        assert state["committed"] == Decimal("0")
        entries = list((await session.execute(
            select(BudgetLedgerEntry).where(BudgetLedgerEntry.budget_id == budget.id))).scalars().all())
        assert entries == []


async def test_consuming_converts_a_commitment_into_actual_without_changing_available():
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        budget = await _new_budget(session, tenant)
        await budget_service.commit(session, tenant, budget, amount=Decimal("40000"),
                                    ref_type="purchase_order", ref_id="po-1")
        await budget_service.consume(session, tenant, budget, amount=Decimal("40000"),
                                     ref_type="invoice", ref_id="inv-1")
        state = await budget_service.budget_state(session, tenant.id, budget.id)
        assert state["committed"] == Decimal("0"), "an invoiced commitment is no longer a commitment"
        assert state["consumed"] == Decimal("40000")
        assert state["available"] == Decimal("60000")


async def test_a_release_returns_the_commitment_to_available():
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        budget = await _new_budget(session, tenant)
        await budget_service.commit(session, tenant, budget, amount=Decimal("25000"),
                                    ref_type="requisition", ref_id="pr-3")
        await budget_service.release(session, tenant, budget, amount=Decimal("25000"),
                                     ref_type="requisition", ref_id="pr-3", reason="rejected")
        state = await budget_service.budget_state(session, tenant.id, budget.id)
        assert state["committed"] == Decimal("0")
        assert state["available"] == Decimal("100000")


async def test_a_release_cannot_exceed_what_was_committed():
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        budget = await _new_budget(session, tenant)
        await budget_service.commit(session, tenant, budget, amount=Decimal("5000"),
                                    ref_type="requisition", ref_id="pr-4")
        with pytest.raises(budget_service.BudgetError):
            await budget_service.release(session, tenant, budget, amount=Decimal("6000"),
                                         ref_type="requisition", ref_id="pr-4")


async def test_a_foreign_currency_commitment_stores_the_rate_it_was_made_at():
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        budget = await _new_budget(session, tenant, amount="100000", currency="EGP")
        entry = await budget_service.commit(session, tenant, budget, amount=Decimal("1000"),
                                            currency="USD", ref_type="award", ref_id="of-1")
        assert entry.currency == "USD"
        assert entry.rate_to_base > 0
        assert entry.amount_base == (entry.amount * entry.rate_to_base).quantize(Decimal("0.0001"))
        # The cap is compared in the budget's own currency.
        state = await budget_service.budget_state(session, tenant.id, budget.id)
        assert state["committed"] == entry.amount_base


async def test_enforcement_is_off_by_default_so_existing_installs_keep_working(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "budget_enforcement_enabled", False, raising=False)
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        budget = await _new_budget(session, tenant, amount="100")
        # Over budget, but enforcement is off: the commitment is recorded, nothing is refused.
        decision = await budget_service.check_and_commit(
            session, tenant, budget, amount=Decimal("500"), ref_type="requisition", ref_id="pr-5")
        assert decision["enforced"] is False
        assert decision["allowed"] is True
        assert decision["state"]["committed"] == "500.0000"


async def test_with_enforcement_on_an_over_budget_requisition_is_refused(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "budget_enforcement_enabled", True, raising=False)
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        budget = await _new_budget(session, tenant, amount="100")
        decision = await budget_service.check_and_commit(
            session, tenant, budget, amount=Decimal("500"), ref_type="requisition", ref_id="pr-6")
        assert decision["enforced"] is True
        assert decision["allowed"] is False
        assert decision["state"]["committed"] == "0.0000"


async def test_the_same_reference_is_not_committed_twice():
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        budget = await _new_budget(session, tenant)
        first = await budget_service.commit(session, tenant, budget, amount=Decimal("1000"),
                                            ref_type="award", ref_id="of-9")
        again = await budget_service.commit(session, tenant, budget, amount=Decimal("1000"),
                                            ref_type="award", ref_id="of-9")
        assert again.id == first.id, "a repeated commit for the same reference is a no-op"
        state = await budget_service.budget_state(session, tenant.id, budget.id)
        assert state["committed"] == Decimal("1000")


async def test_period_overlap_on_the_same_scope_is_refused():
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        budget = await _new_budget(session, tenant, category="OVERLAP")
        with pytest.raises(budget_service.BudgetError):
            await budget_service.create_budget(
                session, tenant, code="B-OVERLAP-2", name="Steel again", name_ar="",
                period_start=budget.period_start + timedelta(days=1), period_end=budget.period_end,
                cost_center_id=None, category_code="OVERLAP", amount=Decimal("5000"),
                currency="EGP", actor_id=None,
            )
