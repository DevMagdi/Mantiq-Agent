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
a predecessor without ever colliding.

A deployment that already holds a fork cannot take the constraint: the duplicate is in the table. This
migration counts the forks first and, when it finds one, says so and leaves the constraint off rather
than failing blind in the middle of an upgrade.
"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0038_audit_chain_unique"
down_revision: str | None = "0037_operator_audit_read"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CONSTRAINT = "audit_log_chain_unique"


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    op.execute(
        f"""
        DO $$
        DECLARE forked integer;
        BEGIN
            SELECT count(*) INTO forked FROM (
                SELECT tenant_id, prev_hash FROM audit_log
                GROUP BY tenant_id, prev_hash HAVING count(*) > 1
            ) AS duplicates;
            IF forked > 0 THEN
                RAISE WARNING 'audit_log holds % forked chain position(s); {CONSTRAINT} was not '
                    'created. Find them with SELECT tenant_id, prev_hash, count(*) FROM audit_log '
                    'GROUP BY 1, 2 HAVING count(*) > 1 and decide which row of each pair is real.',
                    forked;
            ELSE
                ALTER TABLE audit_log
                    ADD CONSTRAINT {CONSTRAINT} UNIQUE NULLS NOT DISTINCT (tenant_id, prev_hash);
            END IF;
        END
        $$;
        """
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    op.execute(f"ALTER TABLE audit_log DROP CONSTRAINT IF EXISTS {CONSTRAINT}")
