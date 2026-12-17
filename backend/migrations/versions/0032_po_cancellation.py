"""make a purchase order cancellable after it is issued

Revision ID: 0032_po_cancellation
Revises: 0031_rls_remaining_tenant_tables
Create Date: 2026-12-17 00:00:00

An issued order used to be final: a wrong award was corrected with money (a credit note plus a second
order) and the first one stood for ever. These columns make the order itself cancellable. The
`po.cancelled` audit row remains the record of who cancelled it, when and why; these are a projection
of it, plus the route and the obligations as they stood at that moment.

`cancelled_from_status` is kept because cancellation is a second terminal outcome rather than a step
on the delivery axis: an order cancelled after a partial receipt is a different fact from one
cancelled the minute it was issued, and the screen has to be able to say which happened.

The revision also grants `po:cancel` to the roles that already exist, so a database upgraded without
re-running bootstrap still has a working RBAC.
"""
from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy import Text
from sqlalchemy.dialects import postgresql

revision: str = "0032_po_cancellation"
down_revision: str | None = "0031_rls_remaining_tenant_tables"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSON_COLUMN = sa.JSON().with_variant(postgresql.JSONB(astext_type=Text()), "postgresql")

#: The permission this revision introduces, per role. Mirrors `app/core/rbac.py`: the roles that can
#: commit an award are the roles that can give one back. `admin`/`superadmin` hold every permission.
NEW_PERMISSIONS: dict[str, tuple[str, ...]] = {
    "procurement_manager": ("po:cancel",),
    "finance_approver": ("po:cancel",),
    "auditor": ("po:cancel",),
    "admin": ("po:cancel",),
    "superadmin": ("po:cancel",),
}


def upgrade() -> None:
    op.add_column("purchase_order", sa.Column("cancelled_at", sa.DateTime(timezone=True)))
    op.add_column("purchase_order", sa.Column("cancelled_by", sa.String(36)))
    op.add_column("purchase_order", sa.Column("cancel_reason", sa.Text(), nullable=False,
                                               server_default=""))
    op.add_column("purchase_order", sa.Column("cancelled_from_status", sa.String(20),
                                               nullable=False, server_default=""))
    # A raw SQL default, not the Python string "'{}'": SQLAlchemy quotes a string server_default as
    # a SQL literal, so the earlier spelling rendered `DEFAULT '''{}'''`, which PostgreSQL rejects as
    # invalid JSON (the migration stopped there) and SQLite silently accepted as the wrong value.
    op.add_column("purchase_order", sa.Column("cancellation", JSON_COLUMN, nullable=False,
                                               server_default=sa.text("'{}'")))

    bind = op.get_bind()
    now = datetime.now(UTC)
    perm_rows: list[dict[str, Any]] = []
    for role_code, permissions in NEW_PERMISSIONS.items():
        role_exists = bind.execute(sa.text("SELECT count(*) FROM role WHERE code = :c"),
                                   {"c": role_code}).scalar_one()
        if not role_exists:
            continue
        for permission in permissions:
            exists = bind.execute(sa.text(
                "SELECT count(*) FROM role_permission WHERE role_code = :r AND permission = :p"
            ), {"r": role_code, "p": permission}).scalar_one()
            if exists:
                continue
            perm_rows.append({"id": str(uuid.uuid4()), "role_code": role_code,
                              "permission": permission, "created_at": now, "updated_at": now})
    if perm_rows:
        op.bulk_insert(sa.table(
            "role_permission", sa.column("id", sa.String), sa.column("role_code", sa.String),
            sa.column("permission", sa.String),
            sa.column("created_at", sa.DateTime(timezone=True)),
            sa.column("updated_at", sa.DateTime(timezone=True)),
        ), perm_rows)


def downgrade() -> None:
    bind = op.get_bind()
    bind.execute(sa.text("DELETE FROM role_permission WHERE permission = 'po:cancel'"))
    for column in ("cancellation", "cancelled_from_status", "cancel_reason", "cancelled_by",
                   "cancelled_at"):
        op.drop_column("purchase_order", column)
