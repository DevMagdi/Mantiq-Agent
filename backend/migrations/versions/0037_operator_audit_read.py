"""an operator reads the platform audit rows, and the append can still chain them

Revision ID: 0037_operator_audit_read
Revises: 0036_portal_token_tenant_lookup
Create Date: 2026-12-17 00:00:00

Two halves of the same gap in `audit_log`, which carries two kinds of row: a tenant row, which the
tenant policy shows to that tenant alone, and a platform row with `tenant_id IS NULL` (a webhook from
a number that matches no tenant, a sign-in that failed before anybody was known).

1. **Reading them.** Migration 0019 lets the application insert platform rows
   (`audit_platform_insert WITH CHECK (tenant_id IS NULL)`) and no policy has ever let anyone read one
   back, so the trail was write-only and only a superuser could see it. `procureai_operator` is the
   missing reader: NOLOGIN and owning nothing, the way 0010 creates `procureai_app`, with a SELECT
   policy scoped `TO procureai_operator USING (tenant_id IS NULL)`. Scoped on purpose: an unscoped
   policy would be OR'ed into every other role's SELECT and hand the application every tenant's
   platform trail. Because it is the only policy that applies to the operator, a tenant row stays
   invisible to it. SELECT is the whole privilege - `audit_log` is append-only (0010 and 0019 revoke
   UPDATE and DELETE, and a trigger refuses both).

2. **Chaining them.** `audit()` takes the previous hash of a chain from a SELECT on `audit_log`. For
   the platform chain that SELECT returns nothing on the application role, so every platform entry was
   written with `prev_hash = GENESIS`: the first one verified and the second failed `verify_chain`
   with `prev_hash_mismatch` for whoever could read the chain. A trail that reports itself tampered is
   worse than no chain at all. `audit_platform_last_hash()` answers the append with the head hash and
   nothing else - one hex string, no row, no column, no count. SECURITY DEFINER because the caller
   cannot read the table, `search_path` pinned so the body cannot be redirected, and EXECUTE to the
   application role alone with PUBLIC revoked (PostgreSQL grants EXECUTE to PUBLIC by default, which
   would undo the point).
"""
from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from alembic import op

revision: str = "0037_operator_audit_read"

#: The portal branch owns 0036_portal_token_tenant_lookup and lands in the same rollup as this
#: migration, so on the merged tree this chains onto it and the rollup has one head. Until that file
#: is present - on this branch on its own - it chains onto 0035, so `alembic upgrade head` still
#: resolves here instead of dying with a missing revision. Delete the conditional once the portal
#: migration is on the same tree as this one; the constant is the real answer.
_PORTAL_MIGRATION = Path(__file__).with_name("0036_portal_token_tenant_lookup.py")
down_revision: str | None = (
    "0036_portal_token_tenant_lookup" if _PORTAL_MIGRATION.exists() else "0035_po_award_approval"
)
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OPERATOR_ROLE = "procureai_operator"
HEAD_FUNCTION = "audit_platform_last_hash"


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    # NOLOGIN and nothing else: a privilege container, not an account. A deployment grants it to the
    # login role an operator connects as.
    op.execute(
        f"""
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{OPERATOR_ROLE}') THEN
                CREATE ROLE {OPERATOR_ROLE} NOLOGIN;
            END IF;
        END
        $$;
        """
    )
    op.execute(
        f"CREATE POLICY audit_platform_read ON audit_log FOR SELECT TO {OPERATOR_ROLE} "
        "USING (tenant_id IS NULL)"
    )
    op.execute(f"GRANT USAGE ON SCHEMA public TO {OPERATOR_ROLE}")
    op.execute(f"GRANT SELECT ON audit_log TO {OPERATOR_ROLE}")
    # A deployment's operator login role is created before the migrations run (deploy/initdb), so it
    # cannot be granted a role that does not exist yet. Hand it the container here when it is there.
    op.execute(
        f"""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'procureai_ops') THEN
                EXECUTE 'GRANT {OPERATOR_ROLE} TO procureai_ops';
            END IF;
        END
        $$;
        """
    )

    op.execute(
        f"""
        CREATE OR REPLACE FUNCTION {HEAD_FUNCTION}() RETURNS text
        LANGUAGE sql
        STABLE
        SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
            SELECT row_hash FROM public.audit_log
            WHERE tenant_id IS NULL
            ORDER BY created_at DESC, id DESC
            LIMIT 1
        $$
        """
    )
    op.execute(f"REVOKE ALL ON FUNCTION {HEAD_FUNCTION}() FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {HEAD_FUNCTION}() TO procureai_app")


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    op.execute(f"REVOKE EXECUTE ON FUNCTION {HEAD_FUNCTION}() FROM procureai_app")
    op.execute(f"DROP FUNCTION IF EXISTS {HEAD_FUNCTION}()")
    op.execute("DROP POLICY IF EXISTS audit_platform_read ON audit_log")
    op.execute(f"REVOKE SELECT ON audit_log FROM {OPERATOR_ROLE}")
    op.execute(f"REVOKE USAGE ON SCHEMA public FROM {OPERATOR_ROLE}")
    # The role is left in place: other objects may already have been granted to it, and dropping a
    # role is not something a schema migration should do behind an operator's back.
