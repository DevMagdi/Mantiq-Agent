"""the outbox remembers why a delivery failed

Revision ID: 0029_outbox_last_error
Revises: 0028_purchase_order_sending
Create Date: 2026-12-16 00:00:00
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0029_outbox_last_error"
down_revision: str | None = "0028_purchase_order_sending"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("outbox_event", sa.Column("last_error", sa.String(400), nullable=False,
                                            server_default=""))


def downgrade() -> None:
    op.drop_column("outbox_event", "last_error")
