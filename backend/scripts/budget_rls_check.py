"""Prove tenant isolation on the budget tables is enforced by the database, not by the application.

The check bypasses the application entirely: it switches to the least-privilege application role, binds
one tenant through the same GUC the app uses, and then tries to read and write another tenant's budget,
ledger and override rows with raw SQL. If the database lets it through, the tables are isolated only by
application code and one missing filter would leak another tenant's money.

It runs both phases itself, so the failure is visible rather than asserted:

  phase 1  database at 0023 (before the row-level security revision): expect a leak -> FAIL
  phase 2  database at head: expect isolation -> PASS

    DATABASE_URL='postgresql+asyncpg://postgres@/rls?host=/tmp/pgdata' python scripts/budget_rls_check.py
"""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import uuid
from datetime import UTC, datetime

BASE = os.environ.get("DATABASE_URL", "")
if not BASE.startswith("postgresql"):
    print(f"REFUSING: this check needs PostgreSQL, got {BASE.split(':')[0] or 'nothing'}")
    raise SystemExit(2)
os.environ["DATABASE_URL"] = BASE

from sqlalchemy import text  # noqa: E402
from sqlalchemy.ext.asyncio import create_async_engine  # noqa: E402

TABLES = ("budget", "budget_ledger_entry", "budget_override")


def alembic(*args: str) -> None:
    env = {**os.environ, "MIGRATION_ALLOW_MISSING_EXTENSIONS": "1"}
    result = subprocess.run([sys.executable, "-m", "alembic", *args], capture_output=True, text=True,
                            env=env)
    if result.returncode != 0:
        raise SystemExit(f"alembic {' '.join(args)} failed:\n{result.stdout}\n{result.stderr}")


async def seed(engine) -> tuple[str, str]:
    """Two tenants, each with one budget, one ledger entry and one override, written as the owner."""
    async with engine.begin() as conn:
        await conn.execute(text("DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE "
                                "rolname = 'procureai_app') THEN CREATE ROLE procureai_app NOLOGIN; "
                                "END IF; END $$"))
        ids = []
        for label in ("a", "b"):
            tenant_id = str(uuid.uuid4())
            budget_id = str(uuid.uuid4())
            ids.append((tenant_id, budget_id))
            await conn.execute(text(
                "INSERT INTO tenant (id, name, slug, kind, plan_code, status, locale, timezone, currency, "
                "data_region, settings, created_at, updated_at) VALUES "
                "(:id, :name, :slug, 'customer', 'pilot', 'active', 'en', 'Africa/Cairo', 'EGP', 'eg', "
                "'{}'::jsonb, now(), now())"), {"id": tenant_id, "name": f"RLS {label}",
                                                   "slug": f"rls-{label}"})
            await conn.execute(text(
                "INSERT INTO budget (id, tenant_id, code, name, name_ar, period_start, period_end, amount, "
                "currency, status, notes, version, created_at, updated_at) VALUES "
                "(:id, :tenant, :code, :name, '', :start, :end, 1000, 'EGP', 'active', '', 1, now(), now())"),
                {"id": budget_id, "tenant": tenant_id, "code": f"B-RLS-{label.upper()}",
                 "name": f"RLS {label}", "start": datetime(2026, 1, 1, tzinfo=UTC),
                 "end": datetime(2026, 12, 31, tzinfo=UTC)})
            await conn.execute(text(
                "INSERT INTO budget_ledger_entry (id, tenant_id, budget_id, kind, amount, currency, "
                "rate_to_base, amount_base, ref_type, ref_id, actor_type, reason, created_at) VALUES "
                "(:id, :tenant, :budget, 'commit', 100, 'EGP', 1, 100, 'requisition', "
                "'pr-rls', 'system', '', now())"),
                {"id": str(uuid.uuid4()), "tenant": tenant_id, "budget": budget_id})
            await conn.execute(text(
                "INSERT INTO budget_override (id, tenant_id, budget_id, ref_type, ref_id, amount, currency, "
                "reason, granted_by, granted_at, status) VALUES (:id, :tenant, :budget, 'requisition', "
                "'pr-rls', 100, 'EGP', 'rls check', 'checker', now(), 'active')"),
                {"id": str(uuid.uuid4()), "tenant": tenant_id, "budget": budget_id})
        # The role needs the privileges the application has, so the only variable is the policy.
        await conn.execute(text("GRANT SELECT, INSERT, UPDATE, DELETE ON " + ", ".join(TABLES)
                                + " TO procureai_app"))
    return ids[0][0], ids[1][0]


async def probe(engine, tenant_a: str, tenant_b: str) -> dict:
    """Everything below runs as procureai_app with tenant A bound: B's rows must be invisible."""
    out: dict = {"reads": {}, "insert_blocked": None}
    async with engine.begin() as conn:
        await conn.execute(text("SET ROLE procureai_app"))
        await conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": tenant_a})
        for table in TABLES:
            count = (await conn.execute(text(f"SELECT count(*) FROM {table} WHERE tenant_id = :b"),
                                        {"b": tenant_b})).scalar_one()
            out["reads"][table] = count
        own = (await conn.execute(text("SELECT count(*) FROM budget WHERE tenant_id = :a"),
                                  {"a": tenant_a})).scalar_one()
        out["own_visible"] = own
        try:
            await conn.execute(text(
                "INSERT INTO budget (id, tenant_id, code, name, name_ar, period_start, period_end, amount, "
                "currency, status, notes, version, created_at, updated_at) VALUES "
                "(:id, :b, 'B-RLS-WRITE', 'write probe', '', now(), now(), 10, 'EGP', 'active', '', 1, "
                "now(), now())"), {"id": str(uuid.uuid4()), "b": tenant_b})
            out["insert_blocked"] = False
        except Exception as exc:  # noqa: BLE001 - a refusal is the expected outcome
            out["insert_blocked"] = "row-level security" in str(exc) or "policy" in str(exc)
        await conn.rollback()
    return out


async def main() -> int:
    engine = create_async_engine(BASE)
    print("phase 1: database at 0023, before the row-level security revision")
    alembic("upgrade", "0023_budget_override_table")
    tenant_a, tenant_b = await seed(engine)
    before = await probe(engine, tenant_a, tenant_b)
    print("   cross-tenant reads:", before["reads"], "| own rows visible:", before["own_visible"],
          "| cross-tenant insert blocked:", before["insert_blocked"])
    leaked = any(count > 0 for count in before["reads"].values()) or before["insert_blocked"] is False
    print("   BEFORE:", "LEAK — isolation is application-side only" if leaked else "already isolated")

    print("phase 2: database at head")
    alembic("upgrade", "head")
    after = await probe(engine, tenant_a, tenant_b)
    print("   cross-tenant reads:", after["reads"], "| own rows visible:", after["own_visible"],
          "| cross-tenant insert blocked:", after["insert_blocked"])

    ok = (leaked
          and all(count == 0 for count in after["reads"].values())
          and after["insert_blocked"] is True
          and after["own_visible"] >= 1)
    print("   AFTER:", "isolated by the database" if ok else "NOT isolated")
    print("PASS" if ok else "FAIL")
    await engine.dispose()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
