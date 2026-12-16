"""record when a purchase order was sent to its supplier

Revision ID: 0028_purchase_order_sending
Revises: 0027_tenant_email_config
Create Date: 2026-12-16 00:00:00

The audit trail remains the record of every send; these columns are a projection of the latest one so a
screen can show "sent on, to whom" without reading the trail. `sent_to` is the most recent recipient;
earlier recipients live in the audit entries.
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0028_purchase_order_sending"
down_revision: str | None = "0027_tenant_email_config"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("purchase_order", sa.Column("sent_at", sa.DateTime(timezone=True)))
    op.add_column("purchase_order", sa.Column("sent_to", sa.String(255), nullable=False,
                                               server_default=""))
    op.add_column("purchase_order", sa.Column("send_count", sa.Integer, nullable=False,
                                               server_default="0"))
    op.add_column("purchase_order", sa.Column("last_send_error", sa.String(400), nullable=False,
                                               server_default=""))


def downgrade() -> None:
    for column in ("last_send_error", "send_count", "sent_to", "sent_at"):
        op.drop_column("purchase_order", column)
