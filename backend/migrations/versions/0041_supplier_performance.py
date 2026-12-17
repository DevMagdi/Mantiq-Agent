"""supplier performance measured from deliveries, and the periodic review record

Revision ID: 0041_supplier_performance
Revises: 0038_audit_chain_unique
Create Date: 2026-12-17 00:00:00

Revision number: the landing order is fixed by the demo, not by who is ready first. The pre-demo
fixes take 0039, the contracts design takes 0040, and this revision takes 0041 behind them. Until both
of those are on main this file hangs off 0038, which leaves more than one head; **at landing it must be
re-parented onto the contracts 0040 revision id** (`down_revision = "<contracts 0040 id>"`), which is
the one moment the id is knowable, because the contracts branch is not on main yet. Naming an id that
does not exist in this tree would make `alembic upgrade head` fail here, so the parent stays 0038 until
then. Taking a duplicate revision id instead would be worse: a duplicate id on main breaks every later
migration rather than just failing the merge loudly.

A supplier's quality rating was only ever set by hand, so a delivery the requester rejected at
inspection left the score untouched: the receipts, the promised dates and the three-way match results
were all stored, and nothing joined them up. This revision adds the storage that closes the loop.

* `purchase_order.promised_at` / `promised_source` — the date the supplier promised delivery (the
  offer's lead time at issue, or the ETA recorded when the goods shipped). On-time-in-full is measured
  against it; an order with no promise is reported as unmeasured rather than assumed on time.
* `supplier.rating_quality_derived` — quality computed from accepted against delivered quantities.
* `supplier.rating_quality_override*` — a manual judgement kept beside the measured one, with its
  actor, reason and timestamp, so a screen can say which number is in force and who put it there
  instead of showing a field nobody can explain. The audit chain carries the same facts.
* `supplier_invoice.first_match_status` — the outcome of the first three-way match, kept because the
  approval flow re-runs the match and the latest run is not the evidence invoice accuracy is about.
* `supplier_performance_review` — one row per period reviewed, with the metric snapshot the reviewer
  saw, so performance is judged over a period rather than as a lifetime average.

The new table is tenant-scoped, so it gets the same forced row-level-security policy as every other
tenant table (0010, 0019, 0031).
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy import Text
from sqlalchemy.dialects import postgresql

revision: str = "0041_supplier_performance"
down_revision: str | None = "0038_audit_chain_unique"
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
