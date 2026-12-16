"""row-level security on the budget tables

Revision ID: 0024_budget_row_level_security
Revises: 0023_budget_override_table
Create Date: 2026-12-16 00:00:00

`budget`, `budget_ledger_entry` and `budget_override` shipped without row-level security while every
other tenant table is FORCE RLS. Tenant isolation on the money tables was application-side only: a bug
in one query, or any code path that runs without the tenant filter, would read or write another
tenant's budget. This revision closes that with the same policy the rest of the schema uses, and grants
the application role exactly what it needs on the new tables.
"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0024_budget_row_level_security"
down_revision: str | None = "0023_budget_override_table"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TENANT_TABLES = ("budget", "budget_ledger_entry", "budget_override")
GUC = "NULLIF(current_setting('app.tenant_id', true), '')"


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return  # row-level security is PostgreSQL-only; dev/test runs on SQLite

    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON budget, budget_ledger_entry, budget_override "
               "TO procureai_app")
    # The ledger is evidence: the application role may append to it, never rewrite it.
    op.execute("REVOKE UPDATE, DELETE ON budget_ledger_entry FROM procureai_app")
    for table in TENANT_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation_{table} ON {table}")
        op.execute(f"CREATE POLICY tenant_isolation_{table} ON {table} "
                   f"USING (tenant_id = {GUC}) WITH CHECK (tenant_id = {GUC})")


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    for table in TENANT_TABLES:
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation_{table} ON {table}")
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
