"""Which approval authorised a purchase order, and how an unlinked order is repaired.

The cancelling authority is the approval that committed the award, and the order records it in
`purchase_order.award_approval_id`. Orders created since migration 0035 carry the link because
`create_po_for_offer` writes it. Orders that predate the column have no link, so the fact has to be
recovered from what the database does record - once at migration time, and again whenever an operator
runs the repair command, for the rows that were ambiguous then.

The rule lives here and only here: the migration and `app.cli link-award-approvals` both call
`resolve`, so a backfill decided in one release and a repair run a year later cannot disagree about
who committed an award.
"""
from __future__ import annotations

import logging
from datetime import datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.entities import Approval, PurchaseOrder, Tenant

log = logging.getLogger("procureai.award_link")


def resolve(*, amount: Decimal | None, issued_at: datetime | None,
            approvals: list[dict]) -> dict | None:
    """The committing step that produced this order, or None when the record cannot say.

    Each chain on the RFQ contributes its own committing step (its highest approved step number). A
    step decided after the order was issued is not the one that issued it, so those are dropped. If
    more than one chain is left, the committing step whose amount is exactly the order's amount is
    the award that produced it; failing that, a single latest decision is the answer. Anything still
    tied is ambiguous: two chains decided at the same moment are two possible authorities, and
    picking one is the guess that hands the money to the wrong person.
    """
    if not approvals:
        return None
    chains: dict[str, dict] = {}
    for row in approvals:
        key = row["chain_id"] or f"standalone:{row['id']}"
        current = chains.get(key)
        if current is None or (row["step_no"] or 0) > (current["step_no"] or 0):
            chains[key] = row
    candidates = list(chains.values())
    if issued_at is not None:
        before = [row for row in candidates
                  if row["decided_at"] is not None and row["decided_at"] <= issued_at]
        candidates = before or candidates
    if len(candidates) > 1 and amount is not None:
        same_amount = [row for row in candidates
                       if row["amount"] is not None
                       and Decimal(str(row["amount"])) == Decimal(str(amount))]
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


async def approved_steps(session: AsyncSession, rfq_id: str) -> list[dict]:
    rows = (await session.execute(
        select(Approval.id, Approval.chain_id, Approval.step_no, Approval.amount, Approval.decided_at)
        .where(Approval.rfq_id == rfq_id, Approval.status == "approved")
    )).mappings().all()
    return [dict(row) for row in rows]


async def link_unlinked_orders(session: AsyncSession, *, tenant: Tenant | None = None,
                               dry_run: bool = False) -> dict:
    """Link every order that has no award approval yet, and report the ones that cannot be linked.

    Returns the order ids it linked and the order ids it could not, because "0 ambiguous" is only
    useful if the number is checkable and the leftovers are nameable. With ``dry_run`` nothing is
    written: an operator can see what the rule would do before it does it.
    """
    query = select(PurchaseOrder).where(PurchaseOrder.award_approval_id.is_(None))
    if tenant is not None:
        query = query.where(PurchaseOrder.tenant_id == tenant.id)
    orders = list((await session.execute(query)).scalars().all())

    linked: list[dict] = []
    ambiguous: list[dict] = []
    awardless: list[dict] = []
    for order in orders:
        steps = await approved_steps(session, order.rfq_id) if order.rfq_id else []
        if not steps:
            awardless.append({"order_id": order.id, "code": order.code, "rfq_id": order.rfq_id})
            continue
        chosen = resolve(amount=order.amount, issued_at=order.issued_at, approvals=steps)
        if chosen is None:
            ambiguous.append({"order_id": order.id, "code": order.code, "rfq_id": order.rfq_id,
                              "candidate_approval_ids": [row["id"] for row in steps]})
            continue
        order.award_approval_id = chosen["id"]
        linked.append({"order_id": order.id, "code": order.code, "approval_id": chosen["id"],
                       "approver_role": chosen.get("approver_role") if "approver_role" in chosen
                       else None})
    if not dry_run:
        await session.flush()
    log.info("award link: %d linked, %d ambiguous, %d with no approved award%s",
             len(linked), len(ambiguous), len(awardless), " (dry run)" if dry_run else "")
    return {"linked": linked, "ambiguous": ambiguous, "awardless": awardless,
            "dry_run": dry_run}
