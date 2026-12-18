"""budget enforcement becomes a tenant's own decision, and an API key can find its tenant

Revision ID: 0045_budget_and_api_key_gate
Revises: 0044_honest_delivery_backfill
Create Date: 2026-12-18 00:00:00

Two controls that existed and did nothing, given the storage each one needs to work.

**Budget enforcement.** `BUDGET_ENFORCEMENT_ENABLED` was a deployment-wide boolean read straight
from settings, so every tenant shared one answer, an operator could not see which tenant refused
anything, and a tenant that had it off looked exactly like a tenant that enforced the cap until
someone read the flag in the environment. The choice is now recorded per tenant in
`tenant.budget_enforcement`:

* `''` (the server default) means the tenant has not decided, and the deployment setting is the
  default it inherits - which is how an install that predates this column keeps behaving exactly as
  it did (enforcement off);
* `'off'` and `'enforce'` are the tenant's own decision, and they are what the API reports as the
  resolved state together with which layer decided it (`source: tenant` or
  `source: deployment_default`).

The CHECK constraint is added in PostgreSQL only: SQLite stores a value without enforcing the domain
and the application refuses an unknown mode before it is written (`budget.set_enforcement`), so a
missing constraint there cannot let a third value through a supported path.

**API keys.** `api_key` is tenant-scoped with FORCE ROW LEVEL SECURITY, and an API key arrives
*before* any tenant is known - the key is what names the tenant. Resolving it cannot be an ordinary
SELECT on the request session: with no `app.tenant_id` bound the policy matches no row, so every key
would be refused as unknown. Migration 0036 solved the identical shape for the public portal tokens
and migration 0033 for the WhatsApp webhook; this follows them rather than inventing a third:

* `SECURITY DEFINER`, owned by the role that runs migrations, so nothing is elevated beyond what the
  migration role already has;
* `SET search_path = pg_catalog, public` pinned, so the body cannot be redirected at a
  caller-controlled schema;
* EXECUTE granted to `procureai_app` and revoked from PUBLIC;
* it answers with a tenant id and nothing else - no key id, no name, no scopes, no hash - and only
  for a key that exists and has not been revoked. The row itself is then read on the request session
  after the tenant is bound, where the policy applies as usual.

The lookup takes the SHA-256 of the presented key, never the key: the stored `hashed_key` is the only
form either side holds.

The same caveat migration 0036 documents applies here and is repeated because it fails silently: the
function only resolves anything while the role running this migration is a superuser or has
BYPASSRLS. FORCE row-level security applies to a plain owner too, so a plain owner reads no rows
directly and none through its own SECURITY DEFINER function either - every key would be refused as
unknown. Compose and CI both migrate as the superuser; a deployment that migrates as a plain owner
refuses every key until it re-runs this migration as one. Refusing is the safe direction, but it is
silent, which is why it is written down.
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0045_budget_and_api_key_gate"
down_revision: str | None = "0044_honest_delivery_backfill"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FUNCTION = "api_key_tenant_for_hash"


def upgrade() -> None:
    # Server default '' is "not decided": every existing row inherits the deployment setting, which
    # is the behaviour it had before this column existed.
    op.add_column("tenant", sa.Column("budget_enforcement", sa.String(16), nullable=False,
                                      server_default=""))
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    op.execute(
        "ALTER TABLE tenant ADD CONSTRAINT ck_tenant_budget_enforcement "
        "CHECK (budget_enforcement IN ('', 'off', 'enforce'))"
    )
    op.execute(
        f"""
        CREATE OR REPLACE FUNCTION {FUNCTION}(hashed text) RETURNS text
        LANGUAGE sql
        STABLE
        SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
            SELECT k.tenant_id::text
            FROM public.api_key k
            WHERE k.hashed_key = $1 AND k.revoked_at IS NULL
            LIMIT 1
        $$
        """
    )
    op.execute(f"REVOKE ALL ON FUNCTION {FUNCTION}(text) FROM PUBLIC")
    op.execute(
        "DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'procureai_app') THEN "
        f"GRANT EXECUTE ON FUNCTION {FUNCTION}(text) TO procureai_app; END IF; END $$"
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute(f"DROP FUNCTION IF EXISTS {FUNCTION}(text)")
        op.execute("ALTER TABLE tenant DROP CONSTRAINT IF EXISTS ck_tenant_budget_enforcement")
    op.drop_column("tenant", "budget_enforcement")
