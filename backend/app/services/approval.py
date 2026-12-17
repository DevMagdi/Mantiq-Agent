"""Multi-level approval workflow, split award and PO hand-off (FR-CMP-3..5)."""
from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import audit as audit_event
from app.core.rbac import has_permission
from app.db.models.entities import (
    RFQ,
    Approval,
    ApprovalChain,
    ApprovalLimit,
    ApprovalStep,
    Offer,
    PurchaseOrder,
    PurchaseRequisition,
    Tenant,
    User,
)
from app.services import numbers
from app.services.common import lock_for_update, notify, notify_role
from app.services.po import create_po_for_offer

log = logging.getLogger("procureai.approval")

#: Refusal codes the API returns to the caller. They are stable strings because the UI, the audit
#: trail and the tests all read them.
WRONG_ROLE = "APPROVAL_WRONG_ROLE"
SELF_APPROVAL = "APPROVAL_SELF_APPROVAL"
LIMIT_NOT_CONFIGURED = "APPROVAL_LIMIT_NOT_CONFIGURED"
ABOVE_LIMIT = "APPROVAL_ABOVE_LIMIT"
OFFER_SELECTION_REQUIRED = "APPROVAL_OFFER_SELECTION_REQUIRED"
DELEGATE_NOT_ELIGIBLE = "APPROVAL_DELEGATE_NOT_ELIGIBLE"
AMOUNT_MISMATCH = "APPROVAL_AMOUNT_MISMATCH"


class ApprovalError(ValueError):
    """A request that cannot be turned into an approval chain, with a stable code for the caller."""

    def __init__(self, message: str, *, code: str = AMOUNT_MISMATCH):
        super().__init__(message)
        self.code = code


async def effective_limit(session: AsyncSession, tenant: Tenant, user: User,
                          category_code: str | None = None) -> Decimal | None:
    """The largest approval limit the caller holds for this category, or None when unconfigured.

    A limit row with no category is the tenant-wide limit. A category-specific row only counts when
    the award's category matches it. `None` means "this person has no configured authority at all",
    which the caller must treat as a refusal (fail closed).
    """
    roles = [str(role) for role in (user.roles or [])]
    if not roles:
        return None
    rows = list((await session.execute(
        select(ApprovalLimit).where(ApprovalLimit.tenant_id == tenant.id,
                                    ApprovalLimit.role_code.in_(roles))
    )).scalars().all())
    best: Decimal | None = None
    for row in rows:
        if row.category_code and row.category_code != (category_code or ""):
            continue
        amount = Decimal(str(row.max_amount or 0))
        best = amount if best is None else max(best, amount)
    return best


async def _chain_category(session: AsyncSession, tenant: Tenant, approval: Approval) -> str | None:
    if not approval.chain_id:
        return None
    chain = (await session.execute(
        select(ApprovalChain).where(ApprovalChain.id == approval.chain_id,
                                    ApprovalChain.tenant_id == tenant.id)
    )).scalar_one_or_none()
    return chain.category_code if chain else None


async def _requisition(session: AsyncSession, tenant: Tenant, rfq: RFQ) -> PurchaseRequisition | None:
    if not getattr(rfq, "pr_id", None):
        return None
    return (await session.execute(
        select(PurchaseRequisition).where(PurchaseRequisition.id == rfq.pr_id,
                                          PurchaseRequisition.tenant_id == tenant.id)
    )).scalar_one_or_none()


async def authority(session: AsyncSession, tenant: Tenant, approval: Approval, rfq: RFQ,
                    user: User, *, committing: bool = True) -> dict:
    """Decide whether this user may decide this step, and record why not when they may not.

    Three controls, each of which a procurement audit tests on day one:

    1. **Role** — the step's role must be held by the caller, or the step must have been delegated
       to them. There is no administrator bypass: `admin` and the platform superadmin are bound by
       the same rule (the conservative reading; an administrator who must approve spend holds the
       approver role and a limit like anyone else).
    2. **Segregation of duties** — the person who raised the requisition or buys the RFQ cannot
       approve the award that follows from it.
    3. **Limit** — checked on the step that *commits* (the last step, which issues the purchase
       order), because that is the decision that obliges the company. Earlier steps are reviews and
       must hold the step role, but they do not bind spend on their own. A single-step chain is
       therefore always limit-checked. No configured limit on a committing step is a refusal, not a
       pass.
    """
    codes: list[str] = []
    reasons: list[str] = []
    roles = [str(role) for role in (user.roles or [])]
    delegated = bool(approval.delegated_to) and approval.delegated_to == user.id

    if approval.approver_role not in roles and not delegated:
        codes.append(WRONG_ROLE)
        reasons.append(f"This step requires the {approval.approver_role} role" +
                       (" or an explicit delegation." if approval.delegated_to else "."))

    requisition = await _requisition(session, tenant, rfq)
    involved = {value for value in (getattr(rfq, "buyer_id", None),
                                    getattr(requisition, "requested_by", None)) if value}
    if user.id in involved:
        codes.append(SELF_APPROVAL)
        reasons.append("Segregation of duties: the person who raised or buys this request cannot "
                       "approve its award.")

    limit = await effective_limit(session, tenant, user, await _chain_category(session, tenant, approval))
    amount = Decimal(str(approval.amount or 0))
    if committing:
        if limit is None:
            codes.append(LIMIT_NOT_CONFIGURED)
            reasons.append("No approval limit is configured for this user's roles, so the award cannot "
                           "be approved until an administrator sets one.")
        elif amount > limit:
            codes.append(ABOVE_LIMIT)
            reasons.append(f"The award is {numbers.fmt_amount(amount, approval.currency or tenant.currency, 'en')} "
                           f"and this approver's limit is "
                           f"{numbers.fmt_amount(limit, approval.currency or tenant.currency, 'en')}.")

    return {"ok": not codes, "codes": codes, "reasons": reasons, "limit": limit,
            "delegated": delegated, "committing": committing}


async def pending_steps(session: AsyncSession, tenant: Tenant, approval: Approval) -> list[Approval]:
    """The other steps of this chain still waiting, in order.

    Scoped to the chain, not to the requisition: two chains can be open on one RFQ (a re-award after a
    rejection, an approval raised again at a different amount), and counting another chain's steps as
    "remaining" left a decided step waiting for a chain that had nothing to do with it. A standalone
    step (no chain row) is matched with the other standalone steps only.
    """
    query = select(Approval).where(Approval.tenant_id == tenant.id, Approval.rfq_id == approval.rfq_id,
                                   Approval.id != approval.id,
                                   Approval.status.in_(["queued", "pending"]))
    if approval.chain_id:
        query = query.where(Approval.chain_id == approval.chain_id)
    else:
        query = query.where(Approval.chain_id.is_(None))
    return list((await session.execute(query.order_by(Approval.step_no))).scalars().all())


async def resolve_chain(session: AsyncSession, tenant: Tenant, rfq: RFQ, amount: Decimal,
                        category_code: str | None = None) -> tuple[ApprovalChain | None, list[ApprovalStep]]:
    chains = list((await session.execute(
        select(ApprovalChain).where(ApprovalChain.tenant_id == tenant.id, ApprovalChain.is_active.is_(True))
        .order_by(ApprovalChain.min_amount.desc())
    )).scalars().all())
    for chain in chains:
        in_range = Decimal(str(chain.min_amount or 0)) <= amount and (
            chain.max_amount is None or amount <= Decimal(str(chain.max_amount))
        )
        category_ok = not chain.category_code or chain.category_code == category_code
        if in_range and category_ok:
            steps = list((await session.execute(
                select(ApprovalStep).where(ApprovalStep.chain_id == chain.id).order_by(ApprovalStep.step_no)
            )).scalars().all())
            if steps:
                return chain, steps
    # Fallback: derive a two-step chain from approval limits.
    limits = list((await session.execute(
        select(ApprovalLimit).where(ApprovalLimit.tenant_id == tenant.id)
    )).scalars().all())
    approver = max(limits, key=lambda limit: float(limit.max_amount or 0), default=None)
    role = approver.role_code if approver and approver.max_amount and amount <= approver.max_amount else "finance_approver"
    step = ApprovalStep(tenant_id=tenant.id, chain_id="", step_no=1, role_code=role, threshold_amount=amount,
                        sla_hours=24)
    return None, [step]


async def award_amount(session: AsyncSession, tenant: Tenant, rfq: RFQ, offer_ids: list[str], *,
                        declared: Decimal | None = None) -> Decimal:
    """The number the award records, derived from the offers it names.

    ``Offer.total_base`` is what ``create_po_for_offer`` writes onto the purchase order, so it is the only
    amount an approval may authorise. The route used to pass the client's own number straight through:
    the chain and the approver's limit were then chosen by the requester, and ``amount: "1"`` on a
    2,000,000 EGP award collapsed the chain and passed the limit gate.

    A ``declared`` amount that disagrees is refused rather than ignored: silently substituting the derived
    number for the one the client computed hides a caller that is pricing something else.
    """
    if not offer_ids:
        # Nothing named to derive from. `decide` refuses this request later with OFFER_SELECTION_REQUIRED,
        # so the declared amount is the only figure there is; it still has to be a real one.
        if declared is None or numbers.money(declared) <= 0:
            raise ApprovalError("An approval request needs a positive amount.")
        return numbers.money(declared)
    rows = list((await session.execute(
        select(Offer).where(Offer.tenant_id == tenant.id, Offer.rfq_id == rfq.id,
                            Offer.id.in_(offer_ids))
    )).scalars().all())
    found = {row.id for row in rows}
    missing = [offer_id for offer_id in offer_ids if offer_id not in found]
    if missing:
        raise ApprovalError(f"Offer(s) not found on this RFQ: {', '.join(missing)}")
    amount = numbers.money(sum((Decimal(str(row.total_base or 0)) for row in rows), Decimal("0")))
    if amount <= 0:
        raise ApprovalError("The selected offers carry no value to approve.")
    if declared is not None and numbers.money(declared) != amount:
        raise ApprovalError(
            f"The requested amount {numbers.money(declared)} does not match the award "
            f"{amount} for these offers.", code=AMOUNT_MISMATCH,
        )
    return amount


async def request_approval(session: AsyncSession, tenant: Tenant, rfq: RFQ, *, offer_ids: list[str],
                           amount: Decimal | None = None, requested_by: str | None = None,
                           split: list[dict] | None = None) -> list[Approval]:
    amount = await award_amount(session, tenant, rfq, offer_ids, declared=amount)
    existing = list((await session.execute(
        select(Approval).where(Approval.tenant_id == tenant.id, Approval.rfq_id == rfq.id,
                               Approval.status.in_(["pending", "awaiting_next", "revision_requested"]))
    )).scalars().all())
    if existing:
        return existing
    category_code = None
    if offer_ids:
        from app.db.models.entities import OfferLine, RFQLine

        line = (await session.execute(
            select(OfferLine).where(OfferLine.offer_id == offer_ids[0]).limit(1)
        )).scalars().first()
        if line and line.rfq_line_id:
            rfq_line = (await session.execute(select(RFQLine).where(RFQLine.id == line.rfq_line_id))).scalar_one_or_none()
            category_code = rfq_line.specs.get("category_code") if rfq_line and rfq_line.specs else None
    chain, steps = await resolve_chain(session, tenant, rfq, amount, category_code)
    created: list[Approval] = []
    for index, step in enumerate(steps):
        approval = Approval(
            tenant_id=tenant.id, rfq_id=rfq.id, offer_id=offer_ids[0] if offer_ids else None,
            chain_id=chain.id if chain else None, step_no=step.step_no,
            approver_role=step.role_code, status="pending" if index == 0 else "queued",
            amount=numbers.money(amount), currency=rfq.currency,
            due_at=datetime.now(UTC) + timedelta(hours=step.sla_hours or 24),
            split_award=split or [],
        )
        session.add(approval)
        created.append(approval)
    await notify_role(session, tenant_id=tenant.id, role_code=steps[0].role_code, kind="approval_required",
                      title=f"Approval required: {rfq.code} ({numbers.fmt_amount(amount, rfq.currency, 'en')})",
                      title_ar=f"مطلوب اعتماد: {rfq.code} ({numbers.fmt_amount(amount, rfq.currency, 'ar')})",
                      body="An offer is ready for your decision.", link="/approvals", severity="warning")
    await session.flush()
    return created


async def decide(session: AsyncSession, tenant: Tenant, approval: Approval, *, decision: str,
                 comment: str, user: User, split: list[dict] | None = None) -> dict:
    """decision: approve | reject | request_revision | split_award.

    Authority (role, segregation of duties, limit) is checked here, not in the route, so every
    caller — API, graph, tests, future jobs — passes through the same gate.
    """
    locked = await lock_for_update(session, Approval, approval.id, tenant_id=tenant.id)
    if locked is not None:
        approval = locked
    if approval.status not in {"pending", "revision_requested"}:
        return {"ok": False, "error": f"Approval is '{approval.status}', not pending.",
                "codes": ["APPROVAL_NOT_PENDING"]}
    rfq = (await session.execute(select(RFQ).where(RFQ.id == approval.rfq_id))).scalar_one()

    remaining = await pending_steps(session, tenant, approval)
    split_rows = split or approval.split_award or []
    completing = decision in {"approve", "split_award"} and not remaining

    gate = await authority(session, tenant, approval, rfq, user, committing=completing)
    if not gate["ok"]:
        await audit_event(session, tenant_id=tenant.id, action="approval.refused", actor_id=user.id,
                          actor_label=user.email, entity_type="approval", entity_id=approval.id,
                          after={"decision": decision, "codes": gate["codes"],
                                 "reasons": gate["reasons"], "amount": str(approval.amount),
                                 "limit": str(gate["limit"]) if gate["limit"] is not None else None,
                                 "committing": completing, "delegated": gate["delegated"]})
        await session.flush()
        return {"ok": False, "error": "; ".join(gate["reasons"]), "codes": gate["codes"],
                "limit": str(gate["limit"]) if gate["limit"] is not None else None}

    if completing and not split_rows and not approval.offer_id:
        # Never award by ranking. The approver names the offer (or the split); the system does not
        # pick one for them because the highest weighted score is not the same thing as a decision.
        await audit_event(session, tenant_id=tenant.id, action="approval.refused", actor_id=user.id,
                          actor_label=user.email, entity_type="approval", entity_id=approval.id,
                          after={"decision": decision, "codes": [OFFER_SELECTION_REQUIRED]})
        await session.flush()
        return {"ok": False, "codes": [OFFER_SELECTION_REQUIRED],
                "error": "This approval has no offer attached. Attach the offer to award (or send a "
                         "split award) before approving; the platform will not choose an offer by rank."}

    approval.status = "approved" if decision == "approve" else (
        "rejected" if decision == "reject" else ("revision_requested" if decision == "request_revision" else "approved")
    )
    approval.decision = decision
    approval.comment = comment
    approval.approver_id = user.id
    approval.decided_at = datetime.now(UTC)
    if split:
        approval.split_award = split

    if decision == "reject":
        if approval.offer_id:
            offer = (await session.execute(select(Offer).where(Offer.id == approval.offer_id))).scalar_one_or_none()
            if offer:
                offer.status = "rejected"
        await notify(session, tenant_id=tenant.id, user_id=rfq.buyer_id, kind="approval_rejected",
                     title=f"{rfq.code} rejected by {user.full_name}",
                     title_ar=f"تم رفض {rfq.code} بواسطة {user.full_name}", body=comment[:300],
                     link=f"/rfqs/{rfq.id}", severity="destructive")
        await session.flush()
        return {"ok": True, "status": "rejected", "next_step": None}

    if decision == "request_revision":
        await notify(session, tenant_id=tenant.id, user_id=rfq.buyer_id, kind="approval_revision",
                     title=f"Revision requested on {rfq.code}",
                     title_ar=f"مطلوب تعديل على {rfq.code}", body=comment[:300], link=f"/rfqs/{rfq.id}")
        await session.flush()
        return {"ok": True, "status": "revision_requested", "next_step": None}

    # Advance the chain (or complete). `remaining` was computed before the decision was recorded,
    # so the final step is the one that has nothing after it.
    if remaining:
        next_approval = remaining[0]
        next_approval.status = "pending"
        await notify_role(session, tenant_id=tenant.id, role_code=next_approval.approver_role,
                          kind="approval_required",
                          title=f"Approval required (step {next_approval.step_no}): {rfq.code}",
                          title_ar=f"اعتماد مطلوب (خطوة {next_approval.step_no}): {rfq.code}",
                          body="Previous level approved.", link="/approvals", severity="warning")
        await session.flush()
        return {"ok": True, "status": "approved", "next_step": next_approval.step_no}

    # Final approval -> award and PO(s)
    purchase_orders = await finalize_award(session, tenant, rfq, approval, split_rows, user)
    await notify(session, tenant_id=tenant.id, user_id=rfq.buyer_id, kind="approval_completed",
                 title=f"{rfq.code} fully approved",
                 title_ar=f"تم اعتماد {rfq.code} بالكامل",
                 body=f"{len(purchase_orders)} purchase order(s) generated.", link=f"/rfqs/{rfq.id}")
    await session.flush()
    return {"ok": True, "status": "approved", "next_step": None, "purchase_orders": [po.id for po in purchase_orders]}


async def finalize_award(session: AsyncSession, tenant: Tenant, rfq: RFQ, approval: Approval,
                         split: list[dict], user: User) -> list[PurchaseOrder]:
    from app.services.rfq import close_rfq

    orders: list[PurchaseOrder] = []
    if split:
        for entry in split:
            offer_id = entry.get("offer_id")
            if not offer_id:
                continue
            offer = (await session.execute(select(Offer).where(Offer.id == offer_id))).scalar_one_or_none()
            if not offer:
                continue
            share = Decimal(str(entry.get("share") or 1))
            offer.status = "selected"
            orders.append(await create_po_for_offer(session, tenant, rfq, offer, created_by=user.id, share=share))
    elif approval.offer_id:
        offer = (await session.execute(select(Offer).where(Offer.id == approval.offer_id))).scalar_one()
        offer.status = "selected"
        orders.append(await create_po_for_offer(session, tenant, rfq, offer, created_by=user.id))
    else:
        # `decide` refuses this case before it gets here. The guard stays so no other caller can
        # turn "highest weighted score" into an award without a named decision.
        log.warning("finalize_award called without an offer on approval %s", approval.id)
        return orders
    await close_rfq(session, rfq, actor=user.id, reason="approved")
    await session.flush()
    return orders


async def escalate_overdue(session: AsyncSession, tenant: Tenant) -> int:
    overdue = list((await session.execute(
        select(Approval).where(Approval.tenant_id == tenant.id, Approval.status == "pending",
                               Approval.due_at < datetime.now(UTC))
    )).scalars().all())
    for approval in overdue:
        # The person who owes the decision, not a fixed role: an overdue finance step escalated to
        # procurement is a notice to someone who cannot act on it.
        await notify_role(session, tenant_id=tenant.id, role_code=approval.approver_role,
                          kind="approval_escalation",
                          title=f"Approval SLA breached (step {approval.step_no})",
                          title_ar=f"تجاوز مهلة الاعتماد (خطوة {approval.step_no})",
                          body=f"Approval {approval.id} is overdue.", link="/approvals",
                          severity="destructive")
        approval.due_at = datetime.now(UTC) + timedelta(hours=12)
    await session.flush()
    return len(overdue)


async def delegate(session: AsyncSession, tenant: Tenant, approval: Approval, to_user_id: str,
                   user: User, comment: str = "") -> dict:
    """Hand this step to another eligible approver. Delegation transfers authority, not just notice.

    The delegate must be an active user of the same tenant who already holds `approval:decide`,
    and their own limit is what gets checked when they decide. The delegator keeps their own
    authority and stays bound by their own limit.
    """
    target = (await session.execute(
        select(User).where(User.id == to_user_id, User.tenant_id == tenant.id)
    )).scalar_one_or_none()
    if target is None or not target.is_active:
        return {"ok": False, "codes": [DELEGATE_NOT_ELIGIBLE],
                "error": "The delegate must be an active user of this tenant."}
    if not has_permission(list(target.roles or []), "approval:decide", target.is_superadmin):
        return {"ok": False, "codes": [DELEGATE_NOT_ELIGIBLE],
                "error": "The delegate must hold the approval:decide permission."}
    if target.id == user.id:
        return {"ok": False, "codes": [DELEGATE_NOT_ELIGIBLE],
                "error": "You cannot delegate an approval to yourself."}
    approval.delegated_to = to_user_id
    approval.comment = f"{approval.comment}\n[delegated by {user.full_name}] {comment}".strip()
    await notify(session, tenant_id=tenant.id, user_id=to_user_id, kind="approval_delegated",
                 title="An approval was delegated to you", title_ar="تم تفويض اعتماد لك",
                 body=comment[:200], link="/approvals")
    await session.flush()
    return {"ok": True, "delegated_to": to_user_id}
