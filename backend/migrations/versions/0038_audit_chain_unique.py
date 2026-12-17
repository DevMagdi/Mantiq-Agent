"""one row per chain position: a fork fails instead of landing

Revision ID: 0038_audit_chain_unique
Revises: 0037_operator_audit_read
Create Date: 2026-12-17 00:00:00

`verify_chain` can only notice a fork after the fact, and only for a reader who can see both rows.
Two appends that both claim the same predecessor - which is what a stale snapshot produces, not what
the advisory lock produces - write two rows with the same `prev_hash`, and every later row chains onto
whichever one it read. The trail is then unverifiable for good.

A unique constraint on (tenant_id, prev_hash) makes that impossible to store: the second writer fails
at insert instead of quietly forking. `NULLS NOT DISTINCT` is the point of the constraint - the
platform chain's `tenant_id` is NULL, and the default NULL handling would let every platform row share
a predecessor without ever colliding. SQLite has no such modifier and treats NULLs as distinct; there
the constraint still catches a fork on a tenant chain, and the platform chain's serialisation is what
holds, which is why the code does not rely on this constraint alone.

A deployment that already holds a fork cannot take the constraint: the duplicate is in the table. The
forks are counted first and the upgrade stops with the query that lists them, because a trail with a
fork needs a person to decide which row of each pair is real, and a migration that skips the
constraint silently would leave the table with no protection and no record of why.
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0038_audit_chain_unique"
down_revision: str | None = "0037_operator_audit_read"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CONSTRAINT = "audit_log_chain_unique"


def _count_forks() -> int:
    bind = op.get_bind()
    return int(
        bind.execute(
            sa.text(
                "SELECT count(*) FROM ("
                "  SELECT tenant_id, prev_hash FROM audit_log"
                "  GROUP BY tenant_id, prev_hash HAVING count(*) > 1"
                ") AS forked"
            )
        ).scalar_one()
    )


def upgrade() -> None:
    forked = _count_forks()
    if forked:
        raise RuntimeError(
            f"audit_log holds {forked} forked chain position(s); {CONSTRAINT} cannot be created. "
            "List them with SELECT tenant_id, prev_hash, count(*) FROM audit_log "
            "GROUP BY 1, 2 HAVING count(*) > 1, decide which row of each pair is real, and re-run 0038."
        )
    with op.batch_alter_table("audit_log") as batch:
        batch.create_unique_constraint(
            CONSTRAINT,
            ["tenant_id", "prev_hash"],
            # Ignored by dialects without the modifier; on PostgreSQL this is the whole point of the
            # constraint, because the platform chain's tenant_id is NULL.
            postgresql_nulls_not_distinct=True,
        )


def downgrade() -> None:
    with op.batch_alter_table("audit_log") as batch:
        batch.drop_constraint(CONSTRAINT, type_="unique")
