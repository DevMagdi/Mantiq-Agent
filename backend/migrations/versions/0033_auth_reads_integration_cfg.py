"""answer "which tenant owns this WhatsApp number" without letting the pre-tenant role read the table

Revision ID: 0033_auth_reads_integration_cfg
Revises: 0032_widen_totp_secret
Create Date: 2026-12-17 00:00:00

The inbound WhatsApp webhook has no signed token to read a tenant from: Meta sends a business number
id, and the tenant that registered that number is the tenant the message belongs to. The lookup
(`whatsapp_channel.tenant_for_phone_number_id`) has to run before any tenant is bound, so it cannot run
as `procureai_login` - the policy on `integration_config` matches no row without a bound tenant, which
is exactly what makes the table safe. It runs on `procureai_auth`, the role that exists for lookups
which happen before a tenant is known.

Migration 0019 granted that role SELECT on `app_user` and `tenant` and nothing else, so the lookup
failed with `permission denied for table integration_config` and every WhatsApp webhook answered 500
even once the tenant was bound correctly.

**Why a function rather than the obvious grant.** Granting SELECT on `integration_config` would work,
and it was the first shape this migration took. It is too wide: that table holds `secrets_enc` for
every tenant's integrations, so a single compromised code path running as `procureai_auth` would read
every tenant's credentials, permanently, to answer a question about one column of one row. The role
needs to be told "which tenant owns this number" and nothing else.

So the privilege is a function that can only answer that question:

* `SECURITY DEFINER`, owned by the role that runs migrations (the owner), which is the only role that
  can read the table unbound. Nothing here is elevated beyond what the migration role already has.
* `SET search_path = pg_catalog, public` is pinned on the function, so the body cannot be redirected
  at a caller-controlled schema and cannot resolve `integration_config` to someone else's table.
* EXECUTE is granted to `procureai_auth` alone, and revoked from PUBLIC (PostgreSQL grants EXECUTE on
  a new function to PUBLIC by default - leaving that in place would undo the point).
* It returns a tenant id, never a row: no `config`, no `secrets_enc`, no other column can leave the
  function whatever the caller asks for.

`tests/test_unauthenticated_paths_bind_their_tenant.py` asserts both halves: the function answers the
right tenant for a registered number, and `procureai_auth` still cannot select from
`integration_config` directly.
"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0033_auth_reads_integration_cfg"
down_revision: str | None = "0032_widen_totp_secret"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FUNCTION = "whatsapp_tenant_for_number"


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    # A disabled integration must not be able to receive traffic, which is why `enabled` is part of
    # the question rather than something the caller filters afterwards: the function is the whole
    # answer, and it must not hand back a tenant whose number was switched off.
    op.execute(
        f"""
        CREATE OR REPLACE FUNCTION {FUNCTION}(number_id text) RETURNS text
        LANGUAGE sql
        STABLE
        SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
            SELECT ic.tenant_id::text
            FROM public.integration_config ic
            WHERE ic.kind = 'whatsapp'
              AND ic.enabled IS TRUE
              AND ic.config ->> 'phone_number_id' = number_id
            LIMIT 1
        $$
        """
    )
    # The roles are created by deploy/initdb/10-app-role.sh, not by a migration, so a database that
    # has not run that script (a developer's own cluster) simply has nothing to grant to.
    op.execute(f"REVOKE ALL ON FUNCTION {FUNCTION}(text) FROM PUBLIC")
    op.execute(
        "DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'procureai_auth') THEN "
        f"GRANT EXECUTE ON FUNCTION {FUNCTION}(text) TO procureai_auth; END IF; END $$"
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    op.execute(f"DROP FUNCTION IF EXISTS {FUNCTION}(text)")
