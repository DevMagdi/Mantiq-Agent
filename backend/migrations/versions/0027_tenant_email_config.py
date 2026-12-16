"""per-tenant email sender

Revision ID: 0027_tenant_email_config
Revises: 0026_supplier_credit_note
Create Date: 2026-12-16 00:00:00

Each tenant sends from its own mailbox on its own domain, so the sender is configuration per tenant and
the credential is stored encrypted (ciphertext plus key id) rather than in plain text.
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0027_tenant_email_config"
down_revision: str | None = "0026_supplier_credit_note"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "tenant_email_config",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("host", sa.String(255), nullable=False, server_default=""),
        sa.Column("port", sa.Integer, nullable=False, server_default="587"),
        sa.Column("use_tls", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("from_address", sa.String(255), nullable=False, server_default=""),
        sa.Column("from_name", sa.String(160), nullable=False, server_default=""),
        sa.Column("reply_to", sa.String(255), nullable=False, server_default=""),
        sa.Column("username", sa.String(255), nullable=False, server_default=""),
        sa.Column("auth_type", sa.String(16), nullable=False, server_default="password"),
        sa.Column("secret_ciphertext", sa.Text, nullable=False, server_default=""),
        sa.Column("secret_key_id", sa.String(64), nullable=False, server_default=""),
        sa.Column("oauth_tenant_id", sa.String(120), nullable=False, server_default=""),
        sa.Column("oauth_client_id", sa.String(120), nullable=False, server_default=""),
        sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("last_test_at", sa.DateTime(timezone=True)),
        sa.Column("last_test_result", sa.String(400), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_tenant_email_config_tenant_id", "tenant_email_config", ["tenant_id"],
                    unique=True)


def downgrade() -> None:
    op.drop_index("ix_tenant_email_config_tenant_id", table_name="tenant_email_config")
    op.drop_table("tenant_email_config")
