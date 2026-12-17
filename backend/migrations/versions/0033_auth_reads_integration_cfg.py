"""let the pre-tenant directory read the WhatsApp number map

Revision ID: 0033_auth_reads_integration_cfg
Revises: 0032_widen_totp_secret
Create Date: 2026-12-17 00:00:00

The inbound WhatsApp webhook has no signed token to read a tenant from: Meta sends a business number
id, and the tenant that registered that number is the tenant the message belongs to. That lookup
(`whatsapp_channel.tenant_for_phone_number_id`) has to run before any tenant is bound, so it cannot run
as `procureai_login` - the policy on `integration_config` matches no row without a bound tenant, which
is exactly what makes the table safe. The route therefore runs it on `procureai_auth`, the role that
exists for lookups which happen before a tenant is known (sign-in uses it for the same reason).

Migration 0019 granted that role SELECT on `app_user` and `tenant` and nothing else, so the lookup
failed with `permission denied for table integration_config` and every WhatsApp webhook answered 500
even after the tenant was bound correctly. This migration adds the one table the directory needs.

Why this is still least privilege: the role stays BYPASSRLS but read-only, and this is the only write
path it does not touch - it gains SELECT on one table, not DML on any. `secrets_enc` is ciphertext
wrapped with a per-tenant data key the role cannot unwrap, and the row it returns is used for its
`tenant_id` alone.

The alternative - a SECURITY DEFINER function returning just the tenant id - would narrow the grant
further, and is worth doing when the directory grows past this one table. It is not what this
migration does, because a function is a new privilege surface of its own and the plain grant matches
what the role already has on `tenant`.
"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0033_auth_reads_integration_cfg"
down_revision: str | None = "0032_widen_totp_secret"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    # The role is created by deploy/initdb/10-app-role.sh, not by a migration, so a database that has
    # not run that script (a developer's own cluster) simply has nothing to grant to.
    op.execute(
        "DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'procureai_auth') THEN "
        "GRANT SELECT ON integration_config TO procureai_auth; END IF; END $$"
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    op.execute(
        "DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'procureai_auth') THEN "
        "REVOKE SELECT ON integration_config FROM procureai_auth; END IF; END $$"
    )
