"""Approval-chain service internals and authentication hardening (FR-CMP-3..5, NFR-SEC-*).

These are the two places where a mistake is expensive: an approval that advances too early
lets an unauthorised award through, and a weak session lets anyone claim to be an approver.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select
from tenant_db import bound_session

from app.core.errors import Forbidden, Unauthorized, ValidationFailed
from app.db.models.entities import (
    RFQ,
    Approval,
    ApprovalChain,
    ApprovalLimit,
    Offer,
    PurchaseOrder,
    Tenant,
    User,
)
from app.core.config import settings
from app.services import approval as approval_service
from app.services import auth

DEMO_PASSWORD = "Demo!Pilot2026"


async def _tenant(session) -> Tenant:
    return (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()


async def _user(session, email: str) -> User:
    return (await session.execute(select(User).where(User.email == email))).scalar_one()


#: The demo tenant's approver for each role the seeded chains name. Used where a test has to decide
#: a step as the role that owns it.
APPROVER_EMAILS = {
    "procurement_manager": "manager@nile.example.com",
    "finance_approver": "finance@nile.example.com",
    "controller": "controller@nile.example.com",
    "auditor": "auditor@nile.example.com",
}


def _approver_email(role_code: str) -> str:
    return APPROVER_EMAILS.get(role_code, "manager@nile.example.com")


async def _fresh_rfq(session, tenant, manager) -> tuple[RFQ, Offer]:
    """An RFQ whose offers are still open, so awarding it is observable.

    "Still open" is a fact about the rows, not about the order the seed happened to write them in.
    The demo tenant's earliest RFQ is a closed, awarded one with a purchase order and an approved
    chain behind it; forcing *its* status back to `replied` left those rows in place and the chain
    behaved accordingly. The fixture therefore picks an RFQ that has offers and no order at all.
    """
    awarded = set((await session.execute(
        select(PurchaseOrder.rfq_id).where(PurchaseOrder.tenant_id == tenant.id)
    )).scalars().all())
    offers_by_rfq: dict[str, list[Offer]] = {}
    for row in (await session.execute(select(Offer).where(Offer.tenant_id == tenant.id))).scalars().all():
        offers_by_rfq.setdefault(row.rfq_id, []).append(row)
    # And it has to be awardable by the people these tests decide as: segregation of duties refuses
    # an approval from the buyer who raised the request, so an RFQ bought by the manager cannot be
    # approved by the manager (the seeded lubricants RFQ is exactly that case).
    manager = await _user(session, "manager@nile.example.com")
    rfq = next(row for row in (await session.execute(
        select(RFQ).where(RFQ.tenant_id == tenant.id).order_by(RFQ.created_at)
    )).scalars().all()
        if row.id not in awarded and len(offers_by_rfq.get(row.id, [])) >= 2
        and row.buyer_id != manager.id)
    offer = min(offers_by_rfq[rfq.id], key=lambda row: Decimal(str(row.total_base or 0)))
    # `replied` is the status the product writes once suppliers have answered, and one of the four
    # the database's own open-RFQ predicate names. "open" is not a status anything writes; the
    # approval endpoint refuses a chain on a status it cannot award in, so the fixture says replied.
    rfq.status = "replied"
    rfq.stage_history = [*(rfq.stage_history or []), {"stage": "replied", "actor": "pytest"}]
    for other in (await session.execute(select(Offer).where(Offer.rfq_id == rfq.id))).scalars().all():
        other.status = "verified"
    await session.flush()
    return rfq, offer


# ------------------------------------------------------------------ approvals

async def _clear_open_approvals(session, tenant, rfq) -> None:
    """Leave the RFQ with no approval open, so a test measures the chain it raises itself.

    The demo tenant carries an open chain on the RFQ this fixture picks; without this the tests read
    the seeded steps and call them their own.
    """
    rows = list((await session.execute(
        select(Approval).where(Approval.tenant_id == tenant.id, Approval.rfq_id == rfq.id,
                               Approval.status.in_(["pending", "queued", "awaiting_next",
                                                    "revision_requested"]))
    )).scalars().all())
    for row in rows:
        row.status = "cancelled"
    await session.flush()


async def _chain_steps(session, tenant, rfq) -> list[Approval]:
    """Every step of the chain open on the RFQ, in order."""
    return list((await session.execute(
        select(Approval).where(Approval.tenant_id == tenant.id, Approval.rfq_id == rfq.id,
                               Approval.status.in_(["pending", "queued"]))
        .order_by(Approval.step_no)
    )).scalars().all())

async def test_chain_falls_back_to_approval_limits_when_no_chain_matches(manager):
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        rfq, _offer = await _fresh_rfq(session, tenant, manager)
        from decimal import Decimal
        for row in (await session.execute(
            select(ApprovalChain).where(ApprovalChain.tenant_id == tenant.id))).scalars().all():
            row.is_active = False
        await session.flush()

        limits = list((await session.execute(
            select(ApprovalLimit).where(ApprovalLimit.tenant_id == tenant.id)
        )).scalars().all())
        assert limits, "the demo tenant must have approval limits configured"
        ceiling = max(Decimal(str(limit.max_amount or 0)) for limit in limits)

        in_band, steps = await approval_service.resolve_chain(session, tenant, rfq, ceiling)
        assert in_band is None, "the fallback deliberately returns no chain row"
        assert len(steps) == 1
        assert steps[0].role_code in {limit.role_code for limit in limits}

        above, above_steps = await approval_service.resolve_chain(
            session, tenant, rfq, ceiling + Decimal("1"))
        assert above is None
        assert above_steps[0].role_code == "finance_approver", \
            "an amount above every limit escalates to finance"
        await session.rollback()


async def test_request_approval_is_idempotent_while_a_request_is_open(manager):
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        rfq, offer = await _fresh_rfq(session, tenant, manager)
        await _clear_open_approvals(session, tenant, rfq)
        first = await approval_service.request_approval(
            session, tenant, rfq, offer_ids=[offer.id], amount=offer.total_base or 0)
        second = await approval_service.request_approval(
            session, tenant, rfq, offer_ids=[offer.id], amount=offer.total_base or 0)
        assert len(first) >= 2, "the first request raises the whole chain"
        assert len(second) == 1, "only the actionable step is returned on a repeat request"
        assert second[0].id == first[0].id, "the repeat did not raise a second approval"
        assert second[0].step_no == 1
        assert second[0].status == "pending"
        assert first[0].due_at, "the waiting step carries its service level"
        # And the steps behind it wait their turn instead of sitting actionable in another inbox.
        steps = await _chain_steps(session, tenant, rfq)
        assert [row.status for row in steps] == ["pending", "queued"], [row.status for row in steps]
        await session.rollback()


async def test_chain_advances_step_by_step_then_awards_and_issues_a_purchase_order(manager):
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        rfq, offer = await _fresh_rfq(session, tenant, manager)
        await _clear_open_approvals(session, tenant, rfq)
        waiting = await approval_service.request_approval(
            session, tenant, rfq, offer_ids=[offer.id], amount=offer.total_base or 0)
        assert waiting and waiting[0].step_no == 1, "the first step is the one that is waiting"
        rows = await _chain_steps(session, tenant, rfq)
        assert len(rows) >= 2, "the demo tenant's chain has multiple levels"

        manager = await _user(session, "manager@nile.example.com")
        finance = await _user(session, "finance@nile.example.com")
        auditor = await _user(session, "auditor@nile.example.com")
        # The manager sourced this award, so segregation of duties bars him from approving it: the
        # administrator sits above the layers and decides the step he cannot.
        admin = await _user(session, settings.bootstrap_admin_email)

        first = await approval_service.decide(session, tenant, rows[0], decision="approve",
                                             comment="Within budget",
                                             user=admin if rows[0].approver_role == "procurement_manager"
                                             else manager)
        assert first["ok"] is True
        assert first["status"] == "approved"
        assert first["next_step"] == rows[1].step_no
        assert rows[1].status == "pending"
        assert not first.get("purchase_orders"), "no PO before the final level"

        # Above the high-value band the auditor joins the chain: every step is decided in order.
        approvers = {"procurement_manager": admin, "finance_approver": finance, "auditor": auditor}
        for row in rows[1:-1]:
            row.status = "pending"
            step = await approval_service.decide(session, tenant, row, decision="approve",
                                                 comment="Checked", user=approvers[row.approver_role])
            assert step["ok"] is True and not step.get("purchase_orders")
        rows[-1].status = "pending"
        last = await approval_service.decide(session, tenant, rows[-1], decision="approve",
                                             comment="Cash confirmed", user=approvers[rows[-1].approver_role])
        assert last["ok"] is True
        assert last["next_step"] is None
        assert last["purchase_orders"], "final approval must issue the purchase order"
        po = (await session.execute(select(PurchaseOrder).where(PurchaseOrder.id == last["purchase_orders"][0]))).scalar_one()
        assert po.rfq_id == rfq.id
        assert rfq.status == "closed"
        await session.rollback()


async def test_a_split_award_issues_one_purchase_order_per_supplier(manager):
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        rfq, offer = await _fresh_rfq(session, tenant, manager)
        await _clear_open_approvals(session, tenant, rfq)
        offers = list((await session.execute(select(Offer).where(Offer.rfq_id == rfq.id))).scalars().all())
        # The shares must add up to at most the whole request: 0.6 + 0.6 would award 120% of it.
        split = [{"offer_id": offers[0].id, "share": 0.4}, {"offer_id": offers[1].id, "share": 0.6}]
        await approval_service.request_approval(
            session, tenant, rfq, offer_ids=[row.id for row in offers[:2]],
            amount=sum((row.total_base or 0) for row in offers[:2]), split=split)
        rows = await _chain_steps(session, tenant, rfq)
        for row in rows[:-1]:
            actor = (await _user(session, settings.bootstrap_admin_email)
                     if row.approver_role == "procurement_manager"
                     else await _user(session, _approver_email(row.approver_role)))
            await approval_service.decide(session, tenant, row, decision="approve", comment="ok",
                                          user=actor)
        # The last step is the one that commits spend, so it must be decided by the role the chain
        # names (and by someone whose own limit covers the award).
        final_actor = (await _user(session, settings.bootstrap_admin_email)
                       if rows[-1].approver_role == "procurement_manager"
                       else await _user(session, _approver_email(rows[-1].approver_role)))
        final = await approval_service.decide(
            session, tenant, rows[-1], decision="approve", comment="split approved",
            user=final_actor)
        assert len(final["purchase_orders"]) == 2
        assert all(row.status == "selected" for row in offers[:2])
        await session.rollback()


async def test_deciding_an_already_decided_approval_is_refused(manager):
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        rfq, offer = await _fresh_rfq(session, tenant, manager)
        rows = await approval_service.request_approval(
            session, tenant, rfq, offer_ids=[offer.id], amount=offer.total_base or 0)
        manager = await _user(session, "manager@nile.example.com")
        await approval_service.decide(session, tenant, rows[0], decision="approve", comment="ok", user=manager)
        again = await approval_service.decide(session, tenant, rows[0], decision="approve",
                                              comment="twice", user=manager)
        assert again["ok"] is False
        assert "not pending" in again["error"]
        await session.rollback()


async def test_overdue_approvals_are_escalated_once_and_rescheduled(manager):
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        rfq, offer = await _fresh_rfq(session, tenant, manager)
        rows = await approval_service.request_approval(
            session, tenant, rfq, offer_ids=[offer.id], amount=offer.total_base or 0)
        rows[0].due_at = datetime.now(UTC) - timedelta(hours=2)
        await session.flush()

        assert await approval_service.escalate_overdue(session, tenant) >= 1
        assert rows[0].due_at > datetime.now(UTC)
        assert await approval_service.escalate_overdue(session, tenant) == 0
        await session.rollback()


async def test_delegation_is_recorded_in_the_approval_trail(manager):
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        rfq, offer = await _fresh_rfq(session, tenant, manager)
        rows = await approval_service.request_approval(
            session, tenant, rfq, offer_ids=[offer.id], amount=offer.total_base or 0)
        manager = await _user(session, "manager@nile.example.com")
        # Delegation transfers authority, so the delegate must already be allowed to approve.
        delegate_to = await _user(session, "finance@nile.example.com")
        result = await approval_service.delegate(session, tenant, rows[0], delegate_to.id, manager,
                                                 comment="away")
        assert result["ok"] is True
        assert rows[0].delegated_to == delegate_to.id
        assert "delegated by" in rows[0].comment

        # A user who cannot approve at all cannot be made an approver by delegation.
        buyer = await _user(session, "buyer@nile.example.com")
        refused = await approval_service.delegate(session, tenant, rows[0], buyer.id, manager)
        assert refused["ok"] is False
        assert approval_service.DELEGATE_NOT_ELIGIBLE in refused["codes"]
        assert rows[0].delegated_to == delegate_to.id, "a refused delegation must not overwrite the first"
        await session.rollback()


# ------------------------------------------------------------------ authentication
async def test_repeated_failures_lock_the_account_and_lockout_is_enforced():
    async with bound_session(slug="nile") as session:
        await _tenant(session)
        user = await _user(session, "requester@nile.example.com")
        user.failed_logins = 0
        user.locked_until = None
        await session.flush()

        for _attempt in range(auth.MAX_FAILED_LOGINS):
            with pytest.raises(Unauthorized):
                await auth.login(session, email=user.email, password="wrong-password")
        assert user.failed_logins >= auth.MAX_FAILED_LOGINS
        assert user.locked_until is not None

        with pytest.raises(Forbidden):
            await auth.login(session, email=user.email, password=DEMO_PASSWORD)
        await session.rollback()


async def test_unknown_email_and_disabled_account_are_rejected():
    async with bound_session(slug="nile") as session:
        with pytest.raises(Unauthorized):
            await auth.login(session, email="ghost@nile.example.com", password="whatever")
        user = await _user(session, "buyer@nile.example.com")
        user.is_active = False
        await session.flush()
        with pytest.raises(Forbidden):
            await auth.login(session, email=user.email, password=DEMO_PASSWORD)
        await session.rollback()


async def test_refresh_tokens_rotate_and_cannot_be_replayed():
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        user = await _user(session, "buyer@nile.example.com")
        tokens = await auth.issue_tokens(session, user, tenant, user_agent="pytest", ip="127.0.0.1")
        rotated = await auth.refresh(session, tokens["refresh_token"], user_agent="pytest")
        assert rotated["access_token"] and rotated["refresh_token"]
        assert rotated["refresh_token"] != tokens["refresh_token"]
        with pytest.raises(Unauthorized):
            await auth.refresh(session, tokens["refresh_token"])

        await auth.logout(session, rotated["refresh_token"])
        with pytest.raises(Unauthorized):
            await auth.refresh(session, rotated["refresh_token"])
        await session.rollback()


async def test_sessions_can_be_listed_and_revoked():
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        user = await _user(session, "buyer@nile.example.com")
        await auth.issue_tokens(session, user, tenant, user_agent="pytest", ip="10.0.0.9")
        sessions = await auth.list_sessions(session, user)
        assert sessions
        assert any(row["user_agent"] == "pytest" for row in sessions)

        await auth.revoke_session(session, user, sessions[-1]["id"])
        remaining = await auth.list_sessions(session, user)
        assert sessions[-1]["id"] not in {row["id"] for row in remaining}
        await session.rollback()


async def test_password_change_requires_the_current_password_and_policy_compliance():
    async with bound_session(slug="nile") as session:
        user = await _user(session, "buyer@nile.example.com")
        original = user.hashed_password
        with pytest.raises(Unauthorized):
            await auth.change_password(session, user, current="nope", new="Str0ng!Passphrase2026")
        with pytest.raises(ValidationFailed):
            await auth.change_password(session, user, current=DEMO_PASSWORD, new="short")
        assert user.hashed_password == original

        await auth.change_password(session, user, current=DEMO_PASSWORD, new="Str0ng!Passphrase2026")
        assert user.must_change_password is False
        assert user.hashed_password != original
        await session.rollback()


async def test_password_reset_does_not_leak_account_existence():
    async with bound_session(slug="nile") as session:
        assert await auth.request_password_reset(session, "nobody@nowhere.invalid") == {"sent": True}

        tenant = await _tenant(session)
        user = await _user(session, "requester@nile.example.com")
        assert await auth.request_password_reset(session, user.email) == {"sent": True}
        token = (tenant.settings or {}).get("password_resets", {}).get(user.id, {}).get("token")
        assert token, "a reset token must be stored, never e-mailed in plaintext elsewhere"

        result = await auth.confirm_password_reset(session, token, "An0ther!Passphrase2026")
        assert result["ok"] is True
        assert result["email"] == user.email
        with pytest.raises(ValidationFailed):
            await auth.confirm_password_reset(session, token, "An0ther!Passphrase2026")
        await session.rollback()


async def test_expired_reset_token_is_rejected():
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        user = await _user(session, "requester@nile.example.com")
        await auth.request_password_reset(session, user.email)
        resets = dict((tenant.settings or {}).get("password_resets", {}))
        entry = dict(resets.get(user.id) or {})
        entry["expires_at"] = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
        resets[user.id] = entry
        tenant.settings = {**(tenant.settings or {}), "password_resets": resets}
        await session.flush()
        with pytest.raises(ValidationFailed):
            await auth.confirm_password_reset(session, entry["token"], "An0ther!Passphrase2026")
        await session.rollback()


def test_generated_passwords_satisfy_the_policy():
    from app.core.security import password_policy_errors

    for _ in range(5):
        candidate = auth.generate_password()
        assert password_policy_errors(candidate, "user@example.com") == []


# ------------------------------------------------------------------ the approved number
# The approval is the ceiling for what gets ordered. These pin the two halves of that: a request for
# less than the award commits is refused, and an award that would commit more than the approval says
# is refused at the decision, not discovered afterwards in the ledger.
async def test_requesting_approval_for_less_than_the_offer_commits_is_refused(manager):
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        rfq, offer = await _fresh_rfq(session, tenant, manager)
        commitment = Decimal(str(offer.total_base or 0))
        assert commitment > 0
        with pytest.raises(ValidationFailed) as refusal:
            await approval_service.request_approval(
                session, tenant, rfq, offer_ids=[offer.id], amount=commitment / 2)
        assert "exceeds" in str(refusal.value).lower() or "less than" in str(refusal.value).lower()
        await session.rollback()


async def test_requesting_approval_for_an_offer_on_another_rfq_is_refused(manager):
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        rfq, _offer = await _fresh_rfq(session, tenant, manager)
        foreign = (await session.execute(
            select(Offer).where(Offer.tenant_id == tenant.id, Offer.rfq_id != rfq.id)
        )).scalars().first()
        assert foreign is not None, "the demo data must carry an offer on another RFQ"
        with pytest.raises(ValidationFailed):
            await approval_service.request_approval(
                session, tenant, rfq, offer_ids=[foreign.id],
                amount=Decimal(str(foreign.total_base or 0)))
        await session.rollback()


async def test_a_split_that_awards_more_than_the_whole_request_is_refused(manager):
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        rfq, _offer = await _fresh_rfq(session, tenant, manager)
        offers = list((await session.execute(
            select(Offer).where(Offer.rfq_id == rfq.id).order_by(Offer.total_base))).scalars().all())
        assert len(offers) >= 2
        problems = await approval_service.split_problems(
            session, tenant, rfq,
            [{"offer_id": offers[0].id, "share": 0.6}, {"offer_id": offers[1].id, "share": 0.6}])
        assert [code for code, _reason in problems] == [approval_service.SPLIT_SHARE_INVALID]
        await session.rollback()


async def test_a_negative_or_zero_share_is_refused(manager):
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        rfq, offer = await _fresh_rfq(session, tenant, manager)
        for share in (-0.5, 0, 5):
            problems = await approval_service.split_problems(
                session, tenant, rfq, [{"offer_id": offer.id, "share": share}])
            assert [code for code, _reason in problems] == [approval_service.SPLIT_SHARE_INVALID], share
        await session.rollback()


async def test_an_award_that_commits_more_than_was_approved_is_refused(manager):
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        rfq, offer = await _fresh_rfq(session, tenant, manager)
        finance = await _user(session, "finance@nile.example.com")
        approval = Approval(
            tenant_id=tenant.id, rfq_id=rfq.id, approver_role="finance_approver", status="pending",
            step_no=1, amount=Decimal("1000"), currency=rfq.currency, offer_id=offer.id,
        )
        session.add(approval)
        await session.flush()
        before = len((await session.execute(
            select(PurchaseOrder).where(PurchaseOrder.rfq_id == rfq.id))).scalars().all())
        result = await approval_service.decide(session, tenant, approval, decision="approve",
                                               comment="", user=finance)
        assert result["ok"] is False
        assert result["codes"] == [approval_service.AWARD_EXCEEDS_APPROVED]
        assert approval.status == "pending"
        after = len((await session.execute(
            select(PurchaseOrder).where(PurchaseOrder.rfq_id == rfq.id))).scalars().all())
        assert after == before, "a refused award must not issue a purchase order"
        await session.rollback()
