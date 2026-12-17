"""widen app_user.totp_secret so the encrypted secret fits

Revision ID: 0032_widen_totp_secret
Revises: 0031_rls_remaining_tenant_tables
Create Date: 2026-12-17 00:00:00

`totp_secret` was declared varchar(64) when the value it holds was the bare Base32 secret (32
characters). It now holds `encrypt_secret_raw(...)`, which is a 12-byte nonce followed by an AES-GCM
ciphertext (32-byte secret + 16-byte tag) base64url-encoded: 80 characters, every time. SQLite stores
80 characters in a varchar(64) column without complaint, so the whole MFA setup/enable/disable cycle
passed there; PostgreSQL raises `value too long for type character varying(64)`, and the enrolment
endpoint answered 500 on the first call.

This is the one of the four overflows that cannot be fixed in a request schema: the value is
generated server-side, so there is no client input to bound. The column is widened to the size the
stored form actually needs, with headroom, and the model is changed with it so `alembic check` stays
quiet. The other three (tenant.name, api_key.name) are bounded in their pydantic schemas instead,
because a caller does supply those and the honest answer there is 422, not a bigger column.

Nothing is dropped. Widening a varchar is a metadata-only change on PostgreSQL.
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0032_widen_totp_secret"
down_revision: str | None = "0031_rls_remaining_tenant_tables"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: 80 characters today (12-byte nonce + 32-byte secret + 16-byte tag, base64url). 128 leaves room
#: for a longer secret or a different wrapping without another migration.
NEW_LENGTH = 128
OLD_LENGTH = 64


def upgrade() -> None:
    # Batch mode on purpose. PostgreSQL takes a plain ALTER; SQLite cannot change a column type at all
    # and would need the table rebuilt, which is what batch mode does. Returning early on SQLite (the
    # first shape of this migration) left its schema on varchar(64) while the model said 128, so
    # `alembic check` reported drift in CI's SQLite job and was right to.
    with op.batch_alter_table("app_user") as batch:
        batch.alter_column("totp_secret", existing_type=sa.String(OLD_LENGTH),
                           type_=sa.String(NEW_LENGTH), existing_nullable=False)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        # A downgrade with an enrolled user in the table would fail: 80 characters do not fit in 64.
        # Emptying the column first would silently disable that user's second factor, so the downgrade
        # refuses instead of guessing which is worse. SQLite stores the length without enforcing it,
        # so it has no such row to check and the rebuild below is safe there.
        op.execute("DO $$ BEGIN IF EXISTS (SELECT 1 FROM app_user WHERE length(totp_secret) > 64) THEN "
                   "RAISE EXCEPTION 'cannot narrow app_user.totp_secret: enrolled secrets are longer than 64 "
                   "characters; disable MFA for those users first'; END IF; END $$")
    with op.batch_alter_table("app_user") as batch:
        batch.alter_column("totp_secret", existing_type=sa.String(NEW_LENGTH),
                           type_=sa.String(OLD_LENGTH), existing_nullable=False)
