"""record the approval that authorised each purchase order

Revision ID: 0033_po_award_approval
Revises: 0032_po_cancellation
Create Date: 2026-12-17 00:00:00

The cancelling authority is the approval that committed the award, and until now that approval was
looked up by searching the RFQ's approved rows for the highest step number. An RFQ can carry more
than one approval chain (a re-award, a chain for another amount), so that search could return a
different award's step: the people who committed this spend were refused, and whoever held the other
chain's role could cancel the order. This revision records the fact on the order instead, so the
lookup has one answer.

Orders created from now on carry the link from `create_po_for_offer`. The rows that already exist
have no link, so they are backfilled here from what the database does record, and only where that
reading is unambiguous:

* each chain on the RFQ contributes its own committing step (its highest approved step number);
* a step decided after the order was issued is not the one that issued it, so those are dropped;
* if more than one chain remains, the committing step whose amount is exactly the order's amount is
  the award that produced this order;
* if a single chain is decided latest, that is the award.

Anything still ambiguous - two chains decided at the same moment, nothing to separate them - is left
unlinked and counted. A backfill that guesses on a permission field is the same bug one release
later: an unlinked order is refused for cancellation with the missing fact named, which is a safe
failure, where a wrong link hands the money to the wrong person. The counts are printed below.
"""
from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal

import sqlalchemy as sa
from alembic import op

revision: str = "0033_po_award_approval"
down_revision: str | None = "0032_po_cancellation"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ORDER = sa.table(
    "purchase_order",
    sa.column("id", sa.String),
    sa.column("rfq_id", sa.String),
    sa.column("amount", sa.Numeric),
    sa.column("issued_at", sa.DateTime(timezone=True)),
    sa.column("award_approval_id", sa.String),
)
APPROVAL = sa.table(
    "approval",
    sa.column("id", sa.String),
    sa.column("rfq_id", sa.String),
    sa.column("chain_id", sa.String),
    sa.column("step_no", sa.Integer),
    sa.column("amount", sa.Numeric),
    sa.column("decided_at", sa.DateTime(timezone=True)),
    sa.column("status", sa.String),
)

#: Row-level security is forced on both tables (migration 0010), which binds the owner too: without
#: lifting it for the length of this backfill the SELECTs would see nothing and every order would
#: look awardless. It is restored in the same transaction.
FORCED_TABLES = ("purchase_order", "approval")


def _set_force(bind: sa.engine.Connection, *, on: bool) -> None:
    if bind.dialect.name != "postgresql":
        return
    for table in FORCED_TABLES:
        bind.execute(sa.text(
            f"ALTER TABLE {table} {'FORCE' if on else 'NO FORCE'} ROW LEVEL SECURITY"))


def _resolve(order: dict, approvals: list[dict]) -> dict | None:
    """The committing step that produced this order, or None when the record cannot say."""
    if not approvals:
        return None
    # Each chain's committing step: its highest approved step number. A standalone step is a chain
    # of its own.
    chains: dict[str, dict] = {}
    for row in approvals:
        key = row["chain_id"] or f"standalone:{row['id']}"
        current = chains.get(key)
        if current is None or (row["step_no"] or 0) > (current["step_no"] or 0):
            chains[key] = row
    candidates = list(chains.values())
    if order["issued_at"] is not None:
        before = [row for row in candidates
                  if row["decided_at"] is not None and row["decided_at"] <= order["issued_at"]]
        candidates = before or candidates
    if len(candidates) > 1 and order["amount"] is not None:
        same_amount = [row for row in candidates
                       if row["amount"] is not None
                       and Decimal(str(row["amount"])) == Decimal(str(order["amount"]))]
        candidates = same_amount or candidates
    if len(candidates) == 1:
        return candidates[0]
    decided = [row for row in candidates if row["decided_at"] is not None]
    if decided:
        latest = max(row["decided_at"] for row in decided)
        winners = [row for row in decided if row["decided_at"] == latest]
        if len(winners) == 1:
            return winners[0]
    return None


def upgrade() -> None:
    op.add_column("purchase_order", sa.Column("award_approval_id", sa.String(36)))
    op.create_index("ix_purchase_order_award_approval_id", "purchase_order",
                    ["award_approval_id"])

    bind = op.get_bind()
    _set_force(bind, on=False)
    try:
        orders = bind.execute(
            sa.select(ORDER.c.id, ORDER.c.rfq_id, ORDER.c.amount, ORDER.c.issued_at)
            .where(ORDER.c.award_approval_id.is_(None))
        ).mappings().all()
        linked = ambiguous = awardless = 0
        for order in orders:
            approvals = bind.execute(
                sa.select(APPROVAL.c.id, APPROVAL.c.chain_id, APPROVAL.c.step_no,
                          APPROVAL.c.amount, APPROVAL.c.decided_at)
                .where(APPROVAL.c.rfq_id == order["rfq_id"], APPROVAL.c.status == "approved")
            ).mappings().all()
            if not approvals:
                awardless += 1
                continue
            chosen = _resolve(dict(order), [dict(row) for row in approvals])
            if chosen is None:
                ambiguous += 1
                continue
            bind.execute(sa.update(ORDER).where(ORDER.c.id == order["id"])
                         .values(award_approval_id=chosen["id"]))
            linked += 1
    finally:
        _set_force(bind, on=True)

    print(f"award approval backfill: {linked} order(s) linked to the approval that authorised them, "
          f"{ambiguous} ambiguous and left unlinked (refused for cancellation until an administrator "
          f"records the approval), {awardless} with no approved award on their RFQ (still governed "
          f"by the approval limit)")


def downgrade() -> None:
    op.drop_index("ix_purchase_order_award_approval_id", table_name="purchase_order")
    op.drop_column("purchase_order", "award_approval_id")
