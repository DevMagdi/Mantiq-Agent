"""answer "which tenant owns this portal token" without letting the pre-tenant role read the table

Revision ID: 0036_portal_token_tenant_lookup
Revises: 0035_po_award_approval
Create Date: 2026-12-17 00:00:00

The public (no-login) surfaces - the web quote form and the supplier profile portal - have no signed
session to read a tenant from. The token in the URL is the whole authorisation, and the tenant that
issued it is the tenant the request belongs to. Resolving it (`portal._tenant_for_token`) has to run
before any tenant is bound, so it cannot run as `procureai_login`: the policies on `web_form_token`
and `supplier_portal_token` match no row without a bound tenant, which is exactly what makes them
safe. Every public route therefore answered 404 for a perfectly valid token - 161 form tokens and 21
portal tokens on the production-shape database, none of them reachable.

Migration 0033 answered the same question for the inbound WhatsApp webhook and its reasoning applies
unchanged here, so this follows it rather than inventing a second shape:

* `SECURITY DEFINER`, owned by the role that runs migrations (the owner), the only role that can read
  the table unbound. Nothing is elevated beyond what the migration role already has.
* `SET search_path = pg_catalog, public` is pinned, so the body cannot be redirected at a
  caller-controlled schema and cannot resolve `web_form_token` to someone else's table.
* EXECUTE is granted to `procureai_app` (which `procureai_login` inherits - the role a deployment
  connects as) and revoked from PUBLIC, because PostgreSQL grants EXECUTE on a new function to
  PUBLIC by default.
* It returns a tenant id, never a row: no `token`, no `rfq_id`, no `supplier_id`, no `used_at`, and
  nothing from any other table can leave the function whatever the caller asks for.

**Why one function and not two.** The application asks one question - "which tenant owns this
token" - and the answer is the same kind of value whichever surface asked. `kind` is matched against
two literals inside the body; it is never interpolated, so it cannot widen the question. A caller
holding a form token can only learn the tenant that issued that form token, which is the tenant
whose RFQ the form already renders.

The read is by exact token only. There is no prefix or pattern argument, so the function cannot be
used to enumerate tokens or to walk a tenant's token list.

`tests/test_portal_public_routes_bind_their_tenant.py` asserts both halves: the function answers the
right tenant for a live token, and `procureai_login` still cannot select from either token table
without a tenant bound.
The function only resolves anything while the role running this migration is a superuser or has
BYPASSRLS: FORCE row-level security applies to a plain owner too, so a plain owner reads no rows
directly and none through its own SECURITY DEFINER function either. Compose and CI both migrate as the
superuser; a deployment that migrates as a plain owner would silently 404 every public link again.
Migration 0033 already depends on the same property.
"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0036_portal_token_tenant_lookup"
down_revision: str | None = "0035_po_award_approval"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FUNCTION = "portal_tenant_for_token"


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    # `kind` is compared, never concatenated: the two branches are literal SQL and the token is a
    # bound parameter, so a token containing quotes is just a token that matches nothing.
    op.execute(
        f"""
        CREATE OR REPLACE FUNCTION {FUNCTION}(kind text, token text) RETURNS text
        LANGUAGE sql
        STABLE
        SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
            SELECT w.tenant_id::text
            FROM public.web_form_token w
            WHERE $1 = 'form' AND w.token = $2
            UNION ALL
            SELECT s.tenant_id::text
            FROM public.supplier_portal_token s
            WHERE $1 = 'supplier' AND s.token = $2
            LIMIT 1
        $$
        """
    )
    # The roles are created by deploy/initdb/10-app-role.sh, not by a migration, so a database that
    # has not run that script (a developer's own cluster) simply has nothing to grant to.
    op.execute(f"REVOKE ALL ON FUNCTION {FUNCTION}(text, text) FROM PUBLIC")
    op.execute(
        "DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'procureai_app') THEN "
        f"GRANT EXECUTE ON FUNCTION {FUNCTION}(text, text) TO procureai_app; END IF; END $$"
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    op.execute(f"DROP FUNCTION IF EXISTS {FUNCTION}(text, text)")
