"""row level security for the five tenant tables that never got a policy

Revision ID: 0031_rls_remaining_tenant_tables
Revises: 0030_schema_model_parity
Create Date: 2026-12-17 00:00:00

Migration 0010 put a policy on every tenant-scoped table that existed at the time, and 0019 closed
the gaps it had left. The five tables here were created by later migrations and were never added, so
each one carried a `tenant_id` and no database backstop at all: an application filter that forgot its
tenant condition would return another tenant's invoices, receipts, credit notes, ledger entries or
mailbox settings, and nothing in the database would stop it.

The policy is the same one 0010 and 0019 use, verbatim: the row belongs to the tenant bound on the
connection, and an unbound connection sees nothing.

The grants mirror 0019. `supplier_ledger_entry` is a ledger, so whether it should also be append-only
(UPDATE and DELETE revoked, the way `journal_line` and `audit_log` are) is a product decision for
whoever owns the accounting module, not a side effect of this migration.
"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0031_rls_remaining_tenant_tables"
down_revision: str | None = "0030_schema_model_parity"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

GUC = "NULLIF(current_setting('app.tenant_id', true), '')"

#: Every tenant-scoped table created after 0010/0019 that never got a policy.
TABLES: tuple[str, ...] = (
    "goods_receipt",
    "supplier_credit_note",
    "supplier_invoice",
    "supplier_ledger_entry",
    "tenant_email_config",
)


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return  # row-level security is PostgreSQL-only; dev and the default test run are SQLite

    for table in TABLES:
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO procureai_app")
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation_{table} ON {table}")
        op.execute(
            f"CREATE POLICY tenant_isolation_{table} ON {table} "
            f"USING (tenant_id = {GUC}) WITH CHECK (tenant_id = {GUC})"
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    for table in TABLES:
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation_{table} ON {table}")
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
