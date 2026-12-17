"""supplier performance measured from deliveries, and the periodic review record

Revision ID: 0041_supplier_performance
Revises: 0038_audit_chain_unique
Create Date: 2026-12-17 00:00:00

Revision number: the landing order was fixed by the demo, not by who was ready first. The pre-demo
fixes took 0039, the contracts design took 0040, and this revision is 0041 behind them. It now hangs
off `0040_contracts`, the revision id main reports, so there is a single head.
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy import Text
from sqlalchemy.dialects import postgresql

revision: str = "0041_supplier_performance"
down_revision: str | None = "0040_contracts"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSON_COLUMN = sa.JSON().with_variant(postgresql.JSONB(astext_type=Text()), "postgresql")
GUC = "NULLIF(current_setting('app.tenant_id', true), '')"


def upgrade() -> None:
    op.add_column("purchase_order", sa.Column("promised_at", sa.DateTime(timezone=True)))
    op.add_column("purchase_order", sa.Column("promised_source", sa.String(24), nullable=False,
                                               server_default=""))
    op.add_column("supplier_invoice", sa.Column("first_match_status", sa.String(24), nullable=False,
                                                 server_default=""))
    op.add_column("supplier", sa.Column("rating_quality_derived", sa.Numeric(5, 2)))
    op.add_column("supplier", sa.Column("rating_quality_override", sa.Numeric(5, 2)))
    op.add_column("supplier", sa.Column("rating_quality_override_by", sa.String(36)))
    op.add_column("supplier", sa.Column("rating_quality_override_reason", sa.Text(), nullable=False,
                                         server_default=""))
    op.add_column("supplier", sa.Column("rating_quality_override_at", sa.DateTime(timezone=True)))
    op.add_column("supplier", sa.Column("rating_quality_before_override", sa.Numeric(5, 2)))
    op.add_column("supplier", sa.Column("performance_updated_at", sa.DateTime(timezone=True)))

    op.create_table(
        "supplier_performance_review",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("supplier_id", sa.String(36), nullable=False, index=True),
        sa.Column("period_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("period_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decision", sa.String(24), nullable=False, server_default="no_change"),
        sa.Column("score", sa.Numeric(5, 2)),
        sa.Column("metrics", JSON_COLUMN, nullable=False, server_default=sa.text("'{}'")),
        sa.Column("reviewer_id", sa.String(36)),
        sa.Column("reviewer_label", sa.String(160), nullable=False, server_default=""),
        sa.Column("notes", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.String(36)),
        sa.Column("deleted_at", sa.DateTime(timezone=True)),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.UniqueConstraint("tenant_id", "supplier_id", "period_start", "period_end",
                            name="uq_supplier_performance_review_period"),
    )

    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return  # row-level security is PostgreSQL-only; dev and the default test run are SQLite

    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON supplier_performance_review TO procureai_app")
    op.execute("ALTER TABLE supplier_performance_review ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE supplier_performance_review FORCE ROW LEVEL SECURITY")
    op.execute("DROP POLICY IF EXISTS tenant_isolation_supplier_performance_review "
               "ON supplier_performance_review")
    op.execute(
        "CREATE POLICY tenant_isolation_supplier_performance_review ON supplier_performance_review "
        f"USING (tenant_id = {GUC}) WITH CHECK (tenant_id = {GUC})"
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("DROP POLICY IF EXISTS tenant_isolation_supplier_performance_review "
                   "ON supplier_performance_review")
    op.drop_table("supplier_performance_review")
    op.drop_column("supplier", "performance_updated_at")
    op.drop_column("supplier", "rating_quality_before_override")
    op.drop_column("supplier", "rating_quality_override_at")
    op.drop_column("supplier", "rating_quality_override_reason")
    op.drop_column("supplier", "rating_quality_override_by")
    op.drop_column("supplier", "rating_quality_override")
    op.drop_column("supplier", "rating_quality_derived")
    op.drop_column("supplier_invoice", "first_match_status")
    op.drop_column("purchase_order", "promised_source")
    op.drop_column("purchase_order", "promised_at")
