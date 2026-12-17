"""suppliers that were never screened stop claiming they were cleared

Revision ID: 0039_sanctions_not_configured
Revises: 0038_audit_chain_unique
Create Date: 2026-12-17 00:00:00

Until now screening matched a name against three hardcoded entries and answered `clear` for every
other company, so every supplier row in every deployment says `clear` and none of those answers came
from a list. The column now defaults to `not_configured`, and this migration rewrites the rows that
were written under the old default: their status becomes `not_configured` and the "checked at"
timestamp is cleared, because no check happened at that time.

Nothing is lost that a reader could use. `clear` was the old default rather than an observation, and
`sanctions_checked_at` recorded when the supplier row was created, not when a list was consulted.
A deployment that has since loaded a real list re-screens its suppliers on the next import or edit;
until then the screen and the policy engine report "not screened" instead of a pass.
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0039_sanctions_not_configured"
down_revision: str | None = "0038_audit_chain_unique"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        sa.text(
            "UPDATE supplier SET sanctions_status = 'not_configured', sanctions_checked_at = NULL "
            "WHERE sanctions_status = 'clear'"
        )
    )


def downgrade() -> None:
    # The previous code would have written `clear` on these rows, so a downgrade restores that value
    # to leave the schema and the data agreeing with the code it returns to. The screening it implies
    # still never happened; that is the defect 0039 fixes, not something this step can undo.
    op.execute(
        sa.text(
            "UPDATE supplier SET sanctions_status = 'clear' "
            "WHERE sanctions_status = 'not_configured'"
        )
    )
