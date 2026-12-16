"""supplier city in Arabic

Revision ID: 0025_supplier_city_ar
Revises: 0024_budget_row_level_security
Create Date: 2026-12-16 00:00:00

Documents written in Arabic print the city in Arabic. It is display-only data, so the column is
nullable with an empty default and no index: the documents fall back to the Latin city when it is empty.
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0025_supplier_city_ar"
down_revision: str | None = "0024_budget_row_level_security"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("supplier", sa.Column("city_ar", sa.String(120), nullable=True,
                                        server_default=""))


def downgrade() -> None:
    op.drop_column("supplier", "city_ar")
