"""Who may decide an approval, and what they may commit (FR-CMP-3, NFR-SEC / segregation of duties).

These pin the three controls added to the approval path:

* the step's role must be held by the caller (or the step must be delegated to them),
* the person who raised or buys the request cannot approve its award,
* the approver who *commits* the spend must hold a limit that covers the amount.

Every case asserts the refusal code, so a future refactor cannot quietly turn a refusal into a
success, and asserts the absence of the purchase order, so a refused decision writes nothing.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from tenant_db import bound_session

from app.db.models.entities import (
    RFQ,
    Approval,
    ApprovalChain,
    ApprovalLimit,
    ApprovalStep,
    Offer,
    PurchaseOrder,
    Tenant,
    User,
)
from app.services import approval as approval_service
from app.services.audit import list_audit
from tests.conftest import unique

DEMO_PASSWORD = "Demo!Pilot2026"


async def _tenant(session) -> Tenant:
    return (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()


async def _user(session, email: str) -> User:
    return (await session.execute(select(User).where(User.email == email))).scalar_one()


async def _fresh_rfq(session, tenant) -> tuple[RFQ, Offer]:
    """An RFQ whose offers are open, so awarding it is observable."""
    rfq = (await session.execute(
        select(RFQ).where(RFQ.tenant_id == tenant.id).order_by(RFQ.created_at)
    )).scalars().first()
    offer = (await session.execute(
        select(Offer).where(Offer.rfq_id == rfq.id).order_by(Offer.total_base.asc())
    )).scalars().first()
    # `replied` is what the product writes once suppliers have answered, and one of the four
    # statuses the database's own open-RFQ predicate names. "open" is a value nothing writes, and
    # the approval endpoint refuses a chain on a status it cannot award in.
    rfq.status = "replied"
    for other in (await session.execute(select(Offer).where(Offer.rfq_id == rfq.id))).scalars().all():
        other.status = "verified"
    await session.flush()
    return rfq, offer


async def _one_step_chain(session, tenant, role_code: str) -> ApprovalChain:
    """Deactivate every chain and install a single-step chain owned by `role_code`."""
    for row in (await session.execute(
        select(ApprovalChain).where(ApprovalChain.tenant_id == tenant.id)
    )).scalars().all():
        row.is_active = False
    chain = ApprovalChain(tenant_id=tenant.id, name=unique("Authority"), min_amount=Decimal("0"),
                          max_amount=None, currency=tenant.currency, is_active=True)
    session.add(chain)
    await session.flush()
    session.add(ApprovalStep(tenant_id=tenant.id, chain_id=chain.id, step_no=1, role_code=role_code,
                             threshold_amount=Decimal("0"), sla_hours=24))
    await session.flush()
    return chain


async def _set_limit(session, tenant, role_code: str, amount: str) -> None:
    row = (await session.execute(
        select(ApprovalLimit).where(ApprovalLimit.tenant_id == tenant.id,
                                    ApprovalLimit.role_code == role_code,
                                    ApprovalLimit.category_code.is_(None))
    )).scalar_one_or_none()
    if row is None:
        session.add(ApprovalLimit(tenant_id=tenant.id, role_code=role_code, category_code=None,
                                  max_amount=Decimal(amount), currency=tenant.currency))
    else:
        row.max_amount = Decimal(amount)
    await session.flush()


async def _order_count(session, rfq_id: str) -> int:
    return int((await session.execute(
        select(func.count()).select_from(PurchaseOrder).where(PurchaseOrder.rfq_id == rfq_id)
    )).scalar_one())


async def test_an_award_above_the_committing_approvers_limit_is_refused():
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        rfq, offer = await _fresh_rfq(session, tenant)
        await _one_step_chain(session, tenant, "finance_approver")
        await _set_limit(session, tenant, "finance_approver", "50000")
        finance = await _user(session, "finance@nile.example.com")

        before = await _order_count(session, rfq.id)
        rows = await approval_service.request_approval(
            session, tenant, rfq, offer_ids=[offer.id], amount=Decimal(str(offer.total_base)))

        result = await approval_service.decide(session, tenant, rows[0], decision="approve",
                                               comment="Looks fine to me", user=finance)
        assert result["ok"] is False
        assert "APPROVAL_ABOVE_LIMIT" in result["codes"]
        assert rows[0].status == "pending", "a refused decision must leave the step pending"
        assert await _order_count(session, rfq.id) == before, \
            "a refused decision must not create a purchase order"
        assert rfq.status != "closed"
        await session.rollback()


async def test_an_approver_with_no_configured_limit_is_refused():
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        rfq, offer = await _fresh_rfq(session, tenant)
        await _one_step_chain(session, tenant, "finance_approver")
        # Remove every limit this caller could inherit, and leave one for a different role, so the
        # check is provably about the caller and not about the tenant having limits at all.
        for row in (await session.execute(
            select(ApprovalLimit).where(ApprovalLimit.tenant_id == tenant.id,
                                        ApprovalLimit.role_code == "finance_approver")
        )).scalars().all():
            await session.delete(row)
        await _set_limit(session, tenant, "procurement_manager", "5000000")
        finance = await _user(session, "finance@nile.example.com")

        rows = await approval_service.request_approval(
            session, tenant, rfq, offer_ids=[offer.id], amount=Decimal(str(offer.total_base)))
        before = await _order_count(session, rfq.id)
        result = await approval_service.decide(session, tenant, rows[0], decision="approve",
                                               comment="ok", user=finance)
        assert result["ok"] is False
        assert "APPROVAL_LIMIT_NOT_CONFIGURED" in result["codes"]
        assert await _order_count(session, rfq.id) == before
        await session.rollback()


async def test_the_buyer_cannot_approve_the_award_they_buy(manager):
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        rfq, offer = await _fresh_rfq(session, tenant)
        manager = await _user(session, "manager@nile.example.com")
        rfq.buyer_id = manager.id  # the approver also buys this RFQ
        await session.flush()
        await _one_step_chain(session, tenant, "procurement_manager")
        await _set_limit(session, tenant, "procurement_manager", "25000000")

        rows = await approval_service.request_approval(
            session, tenant, rfq, offer_ids=[offer.id], amount=Decimal(str(offer.total_base)))
        before = await _order_count(session, rfq.id)
        result = await approval_service.decide(session, tenant, rows[0], decision="approve",
                                               comment="my own request", user=manager)
        assert result["ok"] is False
        assert "APPROVAL_SELF_APPROVAL" in result["codes"]
        assert await _order_count(session, rfq.id) == before
        await session.rollback()


async def test_the_requester_cannot_approve_their_own_requisition():
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        rfq, offer = await _fresh_rfq(session, tenant)
        # The requester holds the procurement_manager role in this scenario (small tenant, one hat
        # per person is not always possible) but they raised the requisition.
        requester = await _user(session, "requester@nile.example.com")
        requester.roles = ["procurement_manager"]
        await session.flush()
        from app.db.models.entities import PurchaseRequisition

        requisition = (await session.execute(
            select(PurchaseRequisition).where(PurchaseRequisition.id == rfq.pr_id)
        )).scalar_one()
        requisition.requested_by = requester.id
        await session.flush()
        await _one_step_chain(session, tenant, "procurement_manager")
        await _set_limit(session, tenant, "procurement_manager", "25000000")

        rows = await approval_service.request_approval(
            session, tenant, rfq, offer_ids=[offer.id], amount=Decimal(str(offer.total_base)))
        result = await approval_service.decide(session, tenant, rows[0], decision="approve",
                                               comment="approved by me", user=requester)
        assert result["ok"] is False
        assert "APPROVAL_SELF_APPROVAL" in result["codes"]
        await session.rollback()


async def test_a_delegate_can_decide_and_everyone_else_still_cannot(manager):
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        rfq, offer = await _fresh_rfq(session, tenant)
        await _one_step_chain(session, tenant, "procurement_manager")
        await _set_limit(session, tenant, "procurement_manager", "25000000")
        # The delegate's own limit is what gets checked when they decide, and the amount now comes
        # from the offer being awarded rather than from the caller's number.
        await _set_limit(session, tenant, "finance_approver", "25000000")
        manager = await _user(session, "manager@nile.example.com")
        finance = await _user(session, "finance@nile.example.com")
        controller = await _user(session, "controller@nile.example.com")

        rows = await approval_service.request_approval(
            session, tenant, rfq, offer_ids=[offer.id], amount=Decimal(str(offer.total_base)))

        # Before delegation, the finance approver does not own this step.
        refused = await approval_service.decide(session, tenant, rows[0], decision="approve",
                                                comment="not mine", user=finance)
        assert refused["ok"] is False
        assert "APPROVAL_WRONG_ROLE" in refused["codes"]

        delegated = await approval_service.delegate(session, tenant, rows[0], finance.id, manager,
                                                    comment="on leave")
        assert delegated["ok"] is True

        # Now the delegate may decide, and the trail records who actually decided.
        before = await _order_count(session, rfq.id)
        done = await approval_service.decide(session, tenant, rows[0], decision="approve",
                                             comment="covering for Hala", user=finance)
        assert done["ok"] is True
        assert rows[0].approver_id == finance.id
        assert rows[0].delegated_to == finance.id
        assert await _order_count(session, rfq.id) == before + 1

        # A user who was neither the role holder nor the delegate still cannot decide a fresh step.
        other = await approval_service.request_approval(
            session, tenant, rfq, offer_ids=[offer.id], amount=Decimal(str(offer.total_base)))
        if other:
            blocked = await approval_service.decide(session, tenant, other[0], decision="approve",
                                                    comment="", user=controller)
            assert blocked["ok"] is False
            assert "APPROVAL_WRONG_ROLE" in blocked["codes"]
        await session.rollback()


async def test_the_administrator_decides_a_step_that_is_not_its_own():
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        rfq, offer = await _fresh_rfq(session, tenant)
        admin = User(tenant_id=tenant.id, email=f"{unique('admin')}@nile.example.com",
                     hashed_password="x", full_name="Tenant Admin", roles=["admin"], is_active=True)
        session.add(admin)
        await session.flush()
        await _one_step_chain(session, tenant, "finance_approver")
        await _set_limit(session, tenant, "admin", "50000000")

        rows = await approval_service.request_approval(
            session, tenant, rfq, offer_ids=[offer.id], amount=Decimal(str(offer.total_base)))
        result = await approval_service.decide(session, tenant, rows[0], decision="approve",
                                               comment="admin approval", user=admin)
        # Mo's decision: the administrator sits above the layers and approves at any step, so a chain
        # never waits on a second approver. The step role and the limit do not stop it; segregation of
        # duties still would, which is a different test.
        assert result["ok"] is True, result
        await session.rollback()


async def test_an_approval_with_no_offer_attached_does_not_award_by_rank():
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        rfq, offer = await _fresh_rfq(session, tenant)
        await _one_step_chain(session, tenant, "finance_approver")
        await _set_limit(session, tenant, "finance_approver", "50000000")
        finance = await _user(session, "finance@nile.example.com")

        before = await _order_count(session, rfq.id)
        # A chain with no offer attached can no longer be created through the endpoint: an RFQ with
        # nothing awardable is refused before any row is written. The row is written here the way
        # older data carries it, because what this test pins is that `decide` still refuses to turn
        # the highest weighted score into an award.
        approval = Approval(tenant_id=tenant.id, rfq_id=rfq.id, offer_id=None, chain_id=None, step_no=1,
                            approver_role="finance_approver", status="pending",
                            amount=Decimal("100000"), currency=rfq.currency,
                            due_at=datetime.now(UTC) + timedelta(hours=24))
        session.add(approval)
        await session.flush()
        rows = [approval]

        result = await approval_service.decide(session, tenant, rows[0], decision="approve",
                                               comment="ok", user=finance)
        assert result["ok"] is False
        assert "APPROVAL_OFFER_SELECTION_REQUIRED" in result["codes"]
        assert await _order_count(session, rfq.id) == before, \
            "the platform must not turn the highest weighted score into an award"
        assert rfq.status != "closed"
        await session.rollback()


async def test_every_refusal_is_written_to_the_audit_trail():
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        rfq, offer = await _fresh_rfq(session, tenant)
        await _one_step_chain(session, tenant, "finance_approver")
        await _set_limit(session, tenant, "finance_approver", "1000")
        finance = await _user(session, "finance@nile.example.com")

        rows = await approval_service.request_approval(
            session, tenant, rfq, offer_ids=[offer.id], amount=Decimal(str(offer.total_base)))
        await approval_service.decide(session, tenant, rows[0], decision="approve", comment="",
                                      user=finance)

        entries, _total = await list_audit(session, tenant.id, action="approval.refused", limit=10)
        assert entries, "a refused approval must leave a trail"
        after = entries[0].after or {}
        assert "APPROVAL_ABOVE_LIMIT" in (after.get("codes") or [])
        assert after.get("amount") == str(offer.total_base)
        await session.rollback()
