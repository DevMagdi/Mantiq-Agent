"""one open RFQ per requisition, and the supersedes link

Revision ID: 0021_rfq_one_open_per_pr
Revises: 0020_unique_codes_payref
Create Date: 2026-12-16 00:00:00

The service now refuses a second live RFQ on a requisition (or supersedes the first one on request). This adds
the `supersedes_id` column and a partial unique index as the database-level backstop. As in 0020, the index is
created only when the data is clean: an install that already has two live RFQs on one requisition keeps working
and gets the index after the duplicates are cancelled and the upgrade is re-run.
"""
from __future__ import annotations

import logging
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0021_rfq_one_open_per_pr"
down_revision: str | None = "0020_unique_codes_payref"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

log = logging.getLogger("alembic.runtime.migration")
OPEN = "status IN ('draft', 'sent', 'replied', 'negotiating') AND pr_id IS NOT NULL"


def upgrade() -> None:
    op.add_column("rfq", sa.Column("supersedes_id", sa.String(36), nullable=True))
    bind = op.get_bind()
    dup = bind.execute(sa.text(
        f"SELECT 1 FROM rfq WHERE {OPEN} GROUP BY tenant_id, pr_id HAVING count(*) > 1 LIMIT 1"
    )).first()
    if dup:
        log.warning("skipping uq_rfq_one_open_per_pr: some requisitions have two live RFQs; cancel one and re-run")
        return
    op.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS uq_rfq_one_open_per_pr ON rfq (tenant_id, pr_id) WHERE {OPEN}")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS uq_rfq_one_open_per_pr")
    op.drop_column("rfq", "supersedes_id")
