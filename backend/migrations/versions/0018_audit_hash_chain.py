"""audit log hash chain

Revision ID: 0018_audit_hash_chain
Revises: 0017_tenant_integrations
Create Date: 2026-12-16 00:00:00

The audit trail was append-only by trigger but not tamper-evident: `ARCHITECTURE.md` called it
"hash-chained" and nothing in the schema supported that. Two columns and a backfill make the claim
true for existing rows as well as new ones.

`row_hash = sha256(prev_hash + canonical payload)`; `prev_hash` is the previous row's `row_hash` in
the same chain. The chain key is the tenant id, and platform rows (tenant_id IS NULL) form their own
chain.

The backfill has to rewrite rows, which the append-only trigger and FORCE ROW LEVEL SECURITY would
both refuse, so the migration disables them for the duration of this transaction and re-enables them
before it commits. That window is deliberate and is the only place in the codebase that mutates
`audit_log`; it is why the migration is a trusted operation and why the runbook says to review
migrations that touch this table.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0018_audit_hash_chain"
down_revision: str | None = "0017_tenant_integrations"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

GENESIS = ""


def _payload(row) -> dict:  # noqa: ANN001 - a DB row
    created = row.created_at
    return {
        "tenant_id": row.tenant_id,
        "created_at": created.isoformat() if hasattr(created, "isoformat") else str(created),
        "actor_type": row.actor_type,
        "actor_id": row.actor_id,
        "actor_label": row.actor_label,
        "action": row.action,
        "entity_type": row.entity_type,
        "entity_id": row.entity_id,
        "before": row.before,
        "after": row.after,
        "ip": row.ip,
        "request_id": row.request_id,
    }


def _digest(prev: str, payload: dict) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256((prev + canonical).encode()).hexdigest()


def upgrade() -> None:
    op.add_column("audit_log", sa.Column("prev_hash", sa.String(64), nullable=False, server_default=""))
    op.add_column("audit_log", sa.Column("row_hash", sa.String(64), nullable=False, server_default=""))

    bind = op.get_bind()
    is_postgres = bind.dialect.name == "postgresql"
    if is_postgres:
        # The backfill rewrites history once, inside this transaction, with the guards lifted.
        op.execute("ALTER TABLE audit_log DISABLE TRIGGER audit_log_no_update")
        op.execute("ALTER TABLE audit_log NO FORCE ROW LEVEL SECURITY")
        op.execute("ALTER TABLE audit_log DISABLE ROW LEVEL SECURITY")

    rows = bind.execute(sa.text(
        "SELECT id, tenant_id, created_at, actor_type, actor_id, actor_label, action, entity_type, "
        "entity_id, before, after, ip, request_id FROM audit_log "
        "ORDER BY tenant_id NULLS FIRST, created_at, id"
    )).fetchall()

    heads: dict[str | None, str] = {}
    for row in rows:
        prev = heads.get(row.tenant_id, GENESIS)
        payload = _payload(row)
        if isinstance(payload["before"], str):
            payload["before"] = json.loads(payload["before"]) if payload["before"] else None
        if isinstance(payload["after"], str):
            payload["after"] = json.loads(payload["after"]) if payload["after"] else None
        row_hash = _digest(prev, payload)
        bind.execute(
            sa.text("UPDATE audit_log SET prev_hash = :prev, row_hash = :row WHERE id = :id"),
            {"prev": prev, "row": row_hash, "id": row.id},
        )
        heads[row.tenant_id] = row_hash

    if is_postgres:
        op.execute("ALTER TABLE audit_log ENABLE ROW LEVEL SECURITY")
        op.execute("ALTER TABLE audit_log FORCE ROW LEVEL SECURITY")
        op.execute("ALTER TABLE audit_log ENABLE TRIGGER audit_log_no_update")

    op.create_index("ix_audit_log_chain", "audit_log", ["tenant_id", "created_at", "id"])


def downgrade() -> None:
    op.drop_index("ix_audit_log_chain", table_name="audit_log")
    op.drop_column("audit_log", "row_hash")
    op.drop_column("audit_log", "prev_hash")
