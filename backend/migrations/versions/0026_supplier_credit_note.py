"""supplier credit notes

Revision ID: 0026_supplier_credit_note
Revises: 0025_supplier_city_ar
Create Date: 2026-12-16 00:00:00

A credit note is its own document linked to the invoice it credits, not a negative invoice: the ledger
carries a distinct movement kind whose reference points at the credit note, and the credit note points
at the invoice.
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0026_supplier_credit_note"
down_revision: str | None = "0025_supplier_city_ar"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "supplier_credit_note",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("invoice_id", sa.String(36), nullable=False),
        sa.Column("number", sa.String(60), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False, server_default="EGP"),
        sa.Column("amount", sa.Numeric(18, 4), nullable=False, server_default="0"),
        sa.Column("reason", sa.String(400), nullable=False, server_default=""),
        sa.Column("status", sa.String(16), nullable=False, server_default="issued"),
        sa.Column("created_by", sa.String(36)),
        sa.Column("deleted_at", sa.DateTime(timezone=True)),
        sa.Column("version", sa.Integer, nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_supplier_credit_note_tenant_id", "supplier_credit_note", ["tenant_id"])
    op.create_index("ix_supplier_credit_note_invoice_id", "supplier_credit_note", ["invoice_id"])


def downgrade() -> None:
    op.drop_index("ix_supplier_credit_note_invoice_id", table_name="supplier_credit_note")
    op.drop_index("ix_supplier_credit_note_tenant_id", table_name="supplier_credit_note")
    op.drop_table("supplier_credit_note")
