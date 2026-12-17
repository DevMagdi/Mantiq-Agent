"""the commercial register number and its issuing office on a supplier

Revision ID: 0042_supplier_registry_identity
Revises: 0041_supplier_performance
Create Date: 2026-12-17 23:30:00

An Egyptian supplier is identified by three things a buyer reads off the quote's letterhead: the
name, the tax registration number (nine digits, also the VAT number - `supplier.vat_id` already holds
it) and the commercial register number with the governorate office that issued it. The register
number is unique only within its office, so the pair is the identifier; a number alone cannot tell
one Cairo trader from another.

All three columns are nullable: a supplier recorded before this migration, or a foreign supplier that
has no Egyptian register at all, keeps working.
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0042_supplier_registry_identity"
down_revision: str | None = "0041_supplier_performance"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("supplier", sa.Column("commercial_registry_no", sa.String(20)))
    op.add_column("supplier", sa.Column("commercial_registry_office", sa.String(80)))
    op.add_column("supplier", sa.Column("commercial_registry_office_ar", sa.String(80)))


def downgrade() -> None:
    op.drop_column("supplier", "commercial_registry_office_ar")
    op.drop_column("supplier", "commercial_registry_office")
    op.drop_column("supplier", "commercial_registry_no")
