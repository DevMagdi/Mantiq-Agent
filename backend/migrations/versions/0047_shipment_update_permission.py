"""a shipment status is its own permission, not the right to edit the order

Revision ID: 0047_shipment_update_permission
Revises: 0046_ledger_base_currency
Create Date: 2026-12-20 00:00:00

Marking a shipment as shipped was gated behind `po:update`, which is much wider than the act: it also
covers closing the order and editing the order itself. The warehouse holds neither, so the storekeeper
- the person who actually knows the lorry left - could not record it, and the delivery sat at "issued"
until a buyer noticed.

`shipment:update` covers the shipment status and nothing else. It is granted to the warehouse, to the
procurement manager (who could already ship through `po:update`) and to the administrator and the
platform superadmin (who hold every permission).

The roles are materialised in `role_permission`, so an existing deployment needs the rows, not just
the code change. `bootstrap` re-syncs the same table, and this migration makes that unnecessary for an
upgrade that never runs bootstrap again.
"""
from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision: str = "0047_shipment_update_permission"
down_revision: str | None = "0046_ledger_base_currency"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PERMISSION = "shipment:update"
ROLES = ("superadmin", "admin", "procurement_manager", "warehouse")

role_permission = sa.table(
    "role_permission",
    sa.column("id", sa.String),
    sa.column("role_code", sa.String),
    sa.column("permission", sa.String),
    sa.column("created_at", sa.DateTime(timezone=True)),
    sa.column("updated_at", sa.DateTime(timezone=True)),
)


def upgrade() -> None:
    bind = op.get_bind()
    now = datetime.now(UTC)
    existing = {
        row[0]
        for row in bind.execute(
            sa.select(role_permission.c.role_code).where(role_permission.c.permission == PERMISSION)
        )
    }
    rows = [
        {"id": str(uuid.uuid4()), "role_code": role, "permission": PERMISSION,
         "created_at": now, "updated_at": now}
        for role in ROLES
        if role not in existing
    ]
    if rows:
        op.bulk_insert(role_permission, rows)


def downgrade() -> None:
    op.execute(
        sa.delete(role_permission).where(role_permission.c.permission == PERMISSION)
    )
