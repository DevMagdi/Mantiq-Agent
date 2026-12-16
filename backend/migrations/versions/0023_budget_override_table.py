"""budget override grant table, as its own revision

Revision ID: 0023_budget_override_table
Revises: 0022_budget_control
Create Date: 2026-12-16 00:00:00

0022 was amended in place to add `budget_override` instead of shipping it as a new revision. A fresh
install therefore got the table while any database already stamped at 0022 did not, and
`grant_override` failed there with "relation budget_override does not exist" — an upgrade outage, not
a cosmetic slip. This revision creates the table for those databases.

It is deliberately idempotent: a database that ran the amended 0022 already has the table, and one
that ran the original 0022 does not. Both must reach the same state, so the table is only created
when it is missing.
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0023_budget_override_table"
down_revision: str | None = "0022_budget_control"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    if "budget_override" in sa.inspect(bind).get_table_names():
        return  # this database already ran the amended 0022
    op.create_table(
        "budget_override",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("budget_id", sa.String(36), nullable=False),
        sa.Column("ref_type", sa.String(24), nullable=False),
        sa.Column("ref_id", sa.String(36), nullable=False),
        sa.Column("amount", sa.Numeric(18, 4), nullable=False, server_default="0"),
        sa.Column("currency", sa.String(3), nullable=False, server_default="EGP"),
        sa.Column("reason", sa.String(400), nullable=False, server_default=""),
        sa.Column("granted_by", sa.String(36), nullable=False),
        sa.Column("granted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.Column("revoked_by", sa.String(36)),
        sa.Column("revoke_reason", sa.String(400), nullable=False, server_default=""),
        sa.Column("status", sa.String(16), nullable=False, server_default="active"),
    )
    op.create_index("ix_budget_override_tenant_id", "budget_override", ["tenant_id"])
    op.create_index("ix_budget_override_budget_id", "budget_override", ["budget_id"])
    op.create_index("ix_budget_override_ref", "budget_override", ["ref_type", "ref_id"])


def downgrade() -> None:
    # The table belongs to 0022's schema; dropping it here would undo the amended 0022 as well, so
    # the downgrade leaves it in place. Rolling back past 0022 drops it with 0022 itself.
    return
