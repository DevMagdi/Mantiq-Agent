"""unique document codes per tenant and unique payment references

Revision ID: 0020_unique_codes_payref
Revises: 0019_rls_enforced
Create Date: 2026-12-16 00:00:00

The five-tenant trial showed two concurrent buyers each creating an RFQ with the same code, and the same
payment reference being recorded twice. The application now serializes code allocation and replays a
repeated payment reference; these indexes are the database-level backstop.

An existing install may already hold duplicates from before the fix. A unique index cannot be built over
them, and a migration that fails halfway through a customer upgrade is worse than a missing backstop, so
each index is created only when its table is clean. The skipped ones are reported in the migration log
and are created by re-running `alembic upgrade head` after the duplicates are resolved.
"""
from __future__ import annotations

import logging
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0020_unique_codes_payref"
down_revision: str | None = "0019_rls_enforced"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

log = logging.getLogger("alembic.runtime.migration")

INDEXES = (
    ("uq_rfq_tenant_code", "rfq", "tenant_id, code", None),
    ("uq_purchase_requisition_tenant_code", "purchase_requisition", "tenant_id, code", None),
    ("uq_purchase_order_tenant_code", "purchase_order", "tenant_id, code", None),
    ("uq_payment_reference", "supplier_ledger_entry", "tenant_id, reference", "kind = 'payment' AND reference <> ''"),
)


def upgrade() -> None:
    bind = op.get_bind()
    for name, table, columns, where in INDEXES:
        predicate = f" WHERE {where}" if where else ""
        dup = bind.execute(sa.text(
            f"SELECT 1 FROM {table}{predicate} GROUP BY {columns} HAVING count(*) > 1 LIMIT 1"
        )).first()
        if dup:
            log.warning("skipping %s: %s holds duplicates; resolve them and re-run the upgrade", name, table)
            continue
        op.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS {name} ON {table} ({columns}){predicate}")


def downgrade() -> None:
    for name, *_ in INDEXES:
        op.execute(f"DROP INDEX IF EXISTS {name}")
