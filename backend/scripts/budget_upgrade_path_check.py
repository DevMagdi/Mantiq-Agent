"""Prove the budget override table reaches a database that is already stamped at 0022.

0022 was amended in place to add `budget_override`. A fresh install got the table; a database that had
already run the original 0022 did not, and `grant_override` crashed there with "relation
budget_override does not exist". This check walks that exact upgrade path:

  1. migrate a scratch database to head (a fresh install),
  2. put it back into the state a database at the old 0022 is in: drop the table, stamp 0022,
  3. show the failure that state produces (grant_override raises),
  4. upgrade to head again,
  5. show the table exists and grant_override works.

    DATABASE_URL='postgresql+asyncpg://postgres@/upg?host=/tmp/pgdata' python scripts/budget_upgrade_path_check.py
"""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from datetime import UTC, datetime
from decimal import Decimal

BASE = os.environ.get("DATABASE_URL", "")
if not BASE.startswith("postgresql"):
    print(f"REFUSING: this check needs PostgreSQL, got {BASE.split(':')[0] or 'nothing'}")
    raise SystemExit(2)
os.environ["DATABASE_URL"] = BASE
os.environ.setdefault("SECRET_KEY", "upgrade-check-secret-0123456789abcdef0123456789")

from sqlalchemy import select  # noqa: E402

from app.db.models.entities import Budget, BudgetOverride, Tenant  # noqa: E402
from app.db.session import SessionLocal  # noqa: E402
from app.services import budget as budget_service  # noqa: E402

ALEMBIC = [sys.executable, "-m", "alembic"]


def alembic(*args: str) -> None:
    env = {**os.environ, "MIGRATION_ALLOW_MISSING_EXTENSIONS": "1"}
    result = subprocess.run([*ALEMBIC, *args], capture_output=True, text=True, env=env)
    if result.returncode != 0:
        raise SystemExit(f"alembic {' '.join(args)} failed:\n{result.stdout}\n{result.stderr}")


async def seed() -> str:
    async with SessionLocal() as session:
        tenant = (await session.execute(select(Tenant).where(Tenant.slug == "upgrade"))).scalar_one_or_none()
        if tenant is None:
            tenant = Tenant(slug="upgrade", name="Upgrade Check", kind="customer",
                            plan_code="pilot", status="active", locale="en", timezone="Africa/Cairo",
                            currency="EGP", data_region="eg")
            session.add(tenant)
            await session.flush()
        budget = await budget_service.create_budget(
            session, tenant, code="B-UPG", name="Upgrade", name_ar="ترقية",
            period_start=datetime(2026, 1, 1, tzinfo=UTC), period_end=datetime(2026, 12, 31, tzinfo=UTC),
            cost_center_id=None, category_code="UPGRADE-CHECK", amount=Decimal("1000"),
            currency="EGP", actor_id=None)
        await session.commit()
        return budget.id


async def grant(budget_id: str, ref: str) -> dict:
    async with SessionLocal() as session:
        row = (await session.execute(select(Budget).where(Budget.id == budget_id))).scalar_one()
        tenant = (await session.execute(select(Tenant).where(Tenant.id == row.tenant_id))).scalar_one()
        result = await budget_service.grant_override(
            session, tenant, row, ref_type="requisition", ref_id=ref, amount=Decimal("500"),
            reason="upgrade path check", granted_by="checker")
        await session.commit()
        return result


def run_sql(sql: str) -> str:
    psql = "/tmp/venv311/lib/python3.11/site-packages/pgserver/pginstall/bin/psql"
    result = subprocess.run([psql, "-h", "/tmp/pgdata", "-U", "postgres", "-d", "upg", "-tAc", sql],
                            capture_output=True, text=True)
    if result.returncode != 0:
        raise SystemExit(f"psql failed: {result.stderr}")
    return result.stdout.strip()


async def main() -> int:
    print("1. migrate the scratch database to head")
    alembic("upgrade", "head")
    print("   head:", run_sql("select version_num from alembic_version"))

    print("2. put it in the state a database at the OLD 0022 is in")
    run_sql("drop table if exists budget_override")
    run_sql("update alembic_version set version_num = '0022_budget_control'")
    print("   stamped:", run_sql("select version_num from alembic_version"),
          "| budget_override present:",
          run_sql("select to_regclass('public.budget_override') is not null"))

    budget_id = await seed()

    print("3. the failure that state produces (this is the reported defect)")
    try:
        await grant(budget_id, "pr-upgrade-1")
        print("   BEFORE: grant_override succeeded — the defect did not reproduce")
        return 1
    except Exception as exc:  # noqa: BLE001 - the point is to show the failure
        text = str(exc).splitlines()[0]
        print(f"   BEFORE: grant_override failed as reported: {type(exc).__name__}: {text}")
        if not ("budget_override" in text and ("does not exist" in text or "UndefinedTable" in text)):
            print("FAIL — the old-0022 state did not reproduce the reported failure")
            return 1

    print("4. upgrade to head")
    alembic("upgrade", "head")
    print("   head:", run_sql("select version_num from alembic_version"),
          "| budget_override present:",
          run_sql("select to_regclass('public.budget_override') is not null"))

    print("5. grant_override on the upgraded database")
    result = await grant(budget_id, "pr-upgrade-2")
    print("   AFTER: grant written:", {key: str(value) for key, value in result.items()
                                        if key in {"grant_id", "amount", "status", "reason"}})
    async with SessionLocal() as session:
        count = len((await session.execute(select(BudgetOverride))).scalars().all())
    print("   rows in budget_override:", count)
    ok = bool(result) and count >= 1
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
