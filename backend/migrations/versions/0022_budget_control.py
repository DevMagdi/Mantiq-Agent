"""budget and budget ledger

Revision ID: 0022_budget_control
Revises: 0021_rfq_one_open_per_pr
Create Date: 2026-12-16 00:00:00

Commitment control, additive and off by default: two new tables, no change to any existing one, so an
install that never turns the feature on behaves exactly as before. `budget` holds the cap per cost
centre, category and period; `budget_ledger_entry` is append-only and is the only source of what has
been committed, consumed or released.
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0022_budget_control"
down_revision: str | None = "0021_rfq_one_open_per_pr"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # The requisition is where a need is declared, so it is where the budget scope is recorded.
    op.add_column("purchase_requisition", sa.Column("cost_center_id", sa.String(36), nullable=True))
    op.add_column("purchase_requisition", sa.Column("category_code", sa.String(60), nullable=True))
    op.create_index("ix_purchase_requisition_cost_center_id", "purchase_requisition", ["cost_center_id"])
    op.create_index("ix_purchase_requisition_category_code", "purchase_requisition", ["category_code"])

    op.create_table(
        "budget",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("code", sa.String(24), nullable=False),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("name_ar", sa.String(160), nullable=False, server_default=""),
        sa.Column("period_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("period_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("cost_center_id", sa.String(36)),
        sa.Column("category_code", sa.String(60)),
        sa.Column("amount", sa.Numeric(18, 4), nullable=False, server_default="0"),
        sa.Column("currency", sa.String(3), nullable=False, server_default="EGP"),
        sa.Column("status", sa.String(16), nullable=False, server_default="active"),
        sa.Column("notes", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_by", sa.String(36)),
        sa.Column("deleted_at", sa.DateTime(timezone=True)),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("tenant_id", "cost_center_id", "category_code", "period_start",
                            name="uq_budget_scope"),
    )
    op.create_index("ix_budget_tenant_id", "budget", ["tenant_id"])
    op.create_index("ix_budget_code", "budget", ["code"])
    op.create_index("ix_budget_cost_center_id", "budget", ["cost_center_id"])
    op.create_index("ix_budget_category_code", "budget", ["category_code"])

    op.create_table(
        "budget_ledger_entry",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("budget_id", sa.String(36), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("amount", sa.Numeric(18, 4), nullable=False, server_default="0"),
        sa.Column("currency", sa.String(3), nullable=False, server_default="EGP"),
        sa.Column("rate_to_base", sa.Numeric(24, 10), nullable=False, server_default="1"),
        sa.Column("amount_base", sa.Numeric(18, 4), nullable=False, server_default="0"),
        sa.Column("ref_type", sa.String(24), nullable=False, server_default=""),
        sa.Column("ref_id", sa.String(36), nullable=False, server_default=""),
        sa.Column("actor_type", sa.String(16), nullable=False, server_default="system"),
        sa.Column("actor_id", sa.String(36)),
        sa.Column("reason", sa.String(400), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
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
    op.create_index("ix_budget_ledger_tenant_id", "budget_ledger_entry", ["tenant_id"])
    op.create_index("ix_budget_ledger_budget_id", "budget_ledger_entry", ["budget_id"])
    op.create_index("ix_budget_ledger_ref_id", "budget_ledger_entry", ["ref_id"])
    op.create_index("ix_budget_ledger_budget_created", "budget_ledger_entry", ["budget_id", "created_at"])
    op.create_index("ix_budget_ledger_ref", "budget_ledger_entry", ["ref_type", "ref_id"])


def downgrade() -> None:
    op.drop_table("budget_override")
    op.drop_table("budget_ledger_entry")
    op.drop_table("budget")
    op.drop_index("ix_purchase_requisition_category_code", table_name="purchase_requisition")
    op.drop_index("ix_purchase_requisition_cost_center_id", table_name="purchase_requisition")
    op.drop_column("purchase_requisition", "category_code")
    op.drop_column("purchase_requisition", "cost_center_id")
