"""row-level security in the shipped deployment

Revision ID: 0019_rls_enforced
Revises: 0018_audit_hash_chain
Create Date: 2026-12-16 00:00:00

Migration 0010 created the policies and the `procureai_app` role, but nothing used that role: the
compose stack connected as the cluster superuser, which bypasses row-level security entirely, and the
sign-in path could not have worked under the policies anyway. This migration closes the gaps that are
the database's side of the job:

* **`tenant` had no policy at all.** Any tenant session could read every tenant row, and
  `tenant.settings` holds the wrapped per-tenant data key. A session bound to a tenant now sees its own
  row; a session with no tenant context (bootstrap, CLI, an inbound webhook resolving a tenant) still
  sees all of them, which is the existing behaviour and is required for those paths.
* **Platform-level audit rows** (`tenant_id IS NULL`, e.g. a failed sign-in for an unknown email) are
  writable from a session with no tenant context. They stay unreadable to tenant sessions.
* **Privileges for tables created after 0010** (0011-0018) are granted to `procureai_app`, and default
  privileges are set so future migrations do not silently leave the application role unable to read a
  new table.

The application side of the fix lives in `app/api/deps.py` (bind the tenant from the signed token
before reading the user) and `app/services/auth.py` (the sign-in lookup runs on `AUTH_DATABASE_URL`
when a deployment configures a role allowed to look across tenants). `deploy/initdb/10-app-role.sh`
creates those roles; `deploy/docker-compose.yml` runs the API and workers as the least-privilege role
and migrations as the owner.
"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0019_rls_enforced"
down_revision: str | None = "0018_audit_hash_chain"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

GUC = "NULLIF(current_setting('app.tenant_id', true), '')"


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return  # row-level security is PostgreSQL-only; dev/test runs on SQLite

    # The tenant table: own row when a tenant is bound, everything when nothing is bound.
    op.execute("ALTER TABLE tenant ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE tenant FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation_tenant ON tenant "
        f"USING ({GUC} IS NULL OR id = {GUC}) "
        f"WITH CHECK ({GUC} IS NULL OR id = {GUC})"
    )

    # Platform-level audit rows (no tenant) are insertable from an unauthenticated session, and stay
    # unreadable to tenant sessions because the tenant policy still governs SELECT.
    op.execute("CREATE POLICY audit_platform_insert ON audit_log FOR INSERT WITH CHECK (tenant_id IS NULL)")

    # Privileges: tables created after 0010 never reached the application role.
    op.execute("GRANT USAGE ON SCHEMA public TO procureai_app")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO procureai_app")
    op.execute("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO procureai_app")
    # The blanket grant above must not undo the append-only ledgers (0010, 0015, 0016).
    op.execute(
        "REVOKE UPDATE, DELETE ON audit_log, journal_line, cost_allocation, p2p_stage_event, "
        "channel_event, voice_call_turn, assistant_turn FROM procureai_app"
    )
    # The sign-in lookup role (created by deploy/initdb) may read exactly two tables.
    op.execute(
        "DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'procureai_auth') THEN "
        "GRANT USAGE ON SCHEMA public TO procureai_auth; "
        "GRANT SELECT ON app_user, tenant TO procureai_auth; END IF; END $$"
    )
    op.execute(
        "DO $$ BEGIN "
        "EXECUTE format('ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA public "
        "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO procureai_app', current_user); "
        "EXECUTE format('ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA public "
        "GRANT USAGE, SELECT ON SEQUENCES TO procureai_app', current_user); "
        "END $$"
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    op.execute("DROP POLICY IF EXISTS audit_platform_insert ON audit_log")
    op.execute("DROP POLICY IF EXISTS tenant_isolation_tenant ON tenant")
    op.execute("ALTER TABLE tenant NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE tenant DISABLE ROW LEVEL SECURITY")
