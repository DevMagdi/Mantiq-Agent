"""Prove the budget row lock under two real concurrent transactions (PostgreSQL).

Two sessions, one budget of 1000, both try to commit 800 at the same instant. Exactly one must win:
the loser waits on the row lock, then reads the committed total and is refused. Run against a real
PostgreSQL (`DATABASE_URL=postgresql+asyncpg://...`), not SQLite — SQLite serialises writes and would
pass this test without the lock.

    python scripts/budget_concurrency_check.py
"""
from __future__ import annotations

import asyncio
import os
import sys
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import func, select

from app.db.models.entities import Budget, BudgetLedgerEntry, Tenant
from app.db.session import SessionLocal
from app.services import budget as budget_service


async def _tenant(session) -> Tenant:  # noqa: ANN001
    return (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()


async def main() -> int:
    url = os.environ.get("DATABASE_URL", "")
    if not url.startswith("postgresql"):
        print(f"REFUSING: this check needs PostgreSQL, got {url.split(':')[0] or 'nothing'}")
        return 2

    async with SessionLocal() as session:
        tenant = await _tenant(session)
        budget = await budget_service.create_budget(
            session, tenant, code="B-CONC", name="Concurrency", name_ar="تزامن",
            period_start=datetime(2026, 1, 1, tzinfo=UTC), period_end=datetime(2026, 12, 31, tzinfo=UTC),
            cost_center_id=None, category_code="CONCURRENCY-CHECK", amount=Decimal("1000"),
            currency="EGP", actor_id=None,
        )
        await session.commit()
        budget_id = budget.id

    results: list[str] = []

    async def attempt(label: str) -> None:
        async with SessionLocal() as session:
            tenant_row = await _tenant(session)
            row = (await session.execute(select(Budget).where(Budget.id == budget_id))).scalar_one()
            try:
                await budget_service.commit(session, tenant_row, row, amount=Decimal("800"),
                                            ref_type="requisition", ref_id=f"pr-{label}")
                await session.commit()
                results.append(f"{label}: committed")
            except budget_service.BudgetExceeded:
                await session.rollback()
                results.append(f"{label}: refused")

    await asyncio.gather(attempt("a"), attempt("b"))

    async with SessionLocal() as session:
        state = await budget_service.budget_state(session, (await _tenant(session)).id, budget_id)
        entries = (await session.execute(
            select(func.count()).select_from(BudgetLedgerEntry)
            .where(BudgetLedgerEntry.budget_id == budget_id))).scalar_one()

    print("results:", ", ".join(sorted(results)))
    print("state:", {key: str(value) for key, value in state.items() if key != "budget_id"})
    print("ledger entries:", entries)

    ok = sorted(results) == ["a: refused", "b: committed"] or sorted(results) == ["a: committed", "b: refused"]
    ok = ok and entries == 1 and state["committed"] == Decimal("800.0000")
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
