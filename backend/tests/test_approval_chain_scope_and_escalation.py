"""Two guards in approval.py that lost their only tests in a merge.

* ``pending_steps`` scopes "remaining" to the approval's own chain. Two chains can be open on one RFQ (a
  re-award after a rejection, a second approval at a different amount); counting the other chain's steps
  as remaining leaves a step waiting for a chain that has nothing to do with it, and the completion gate
  never opens.
* ``escalate_overdue`` escalates to the role that owes the decision. A fixed role sends the notice to
  someone who cannot act on it.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from tenant_db import bound_session

from app.db.models.entities import RFQ, Approval, Notification, Tenant, User
from app.services import approval as approval_service
from tests.conftest import unique


async def _tenant(session) -> Tenant:
    return (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()


async def _rfq(session, tenant) -> RFQ:
    return (await session.execute(
        select(RFQ).where(RFQ.tenant_id == tenant.id).order_by(RFQ.created_at))).scalars().first()


async def test_pending_steps_counts_only_its_own_chain():
    """Two chains on one RFQ: only the step's own chain counts as remaining."""
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        rfq = await _rfq(session, tenant)

        mine = Approval(tenant_id=tenant.id, rfq_id=rfq.id, chain_id=unique("chain-a"), step_no=1,
                        approver_role="procurement_manager", status="pending", amount=Decimal("1000"),
                        currency=rfq.currency)
        mine_next = Approval(tenant_id=tenant.id, rfq_id=rfq.id, chain_id=mine.chain_id, step_no=2,
                             approver_role="finance_approver", status="queued",
                             amount=Decimal("1000"), currency=rfq.currency)
        other = Approval(tenant_id=tenant.id, rfq_id=rfq.id, chain_id=unique("chain-b"), step_no=1,
                         approver_role="procurement_manager", status="pending",
                         amount=Decimal("2000"), currency=rfq.currency)
        session.add_all([mine, mine_next, other])
        await session.flush()

        remaining = await approval_service.pending_steps(session, tenant, mine)

        assert [row.id for row in remaining] == [mine_next.id], (
            "a step of another chain on the same RFQ must not count as remaining")

        # And the other chain's own step sees exactly its own remaining set (empty here).
        assert await approval_service.pending_steps(session, tenant, other) == []
        await session.rollback()


async def test_a_standalone_step_is_matched_with_standalone_steps_only():
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        rfq = await _rfq(session, tenant)
        standalone = Approval(tenant_id=tenant.id, rfq_id=rfq.id, chain_id=None, step_no=1,
                              approver_role="finance_approver", status="pending",
                              amount=Decimal("500"), currency=rfq.currency)
        chained = Approval(tenant_id=tenant.id, rfq_id=rfq.id, chain_id=unique("chain-c"), step_no=1,
                           approver_role="finance_approver", status="pending",
                           amount=Decimal("500"), currency=rfq.currency)
        session.add_all([standalone, chained])
        await session.flush()
        assert await approval_service.pending_steps(session, tenant, standalone) == []
        await session.rollback()


async def test_an_escalation_is_addressed_to_the_role_that_owes_the_decision():
    """The notice goes to the step's own role, not to a fixed one."""
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        rfq = await _rfq(session, tenant)
        overdue = Approval(tenant_id=tenant.id, rfq_id=rfq.id, chain_id=None, step_no=1,
                           approver_role="finance_approver", status="pending",
                           amount=Decimal("750"), currency=rfq.currency,
                           due_at=datetime.now(UTC) - timedelta(hours=2))
        session.add(overdue)
        await session.flush()

        await approval_service.escalate_overdue(session, tenant)
        await session.flush()

        recipients = list((await session.execute(
            select(User).where(User.tenant_id == tenant.id,
                               User.email.like("finance%@nile.example.com")))).scalars().all())
        assert recipients, "the fixture tenant needs a finance approver"
        notices = list((await session.execute(
            select(Notification).where(Notification.tenant_id == tenant.id,
                                       Notification.kind == "approval_escalation",
                                       Notification.user_id.in_([u.id for u in recipients])))).scalars().all())
        assert notices, "the escalation must reach the role that owes the decision"
        assert any("step 1" in (n.title or "") for n in notices)
        await session.rollback()
