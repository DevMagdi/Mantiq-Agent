"""Multi-level approval workflow, split award and PO hand-off (FR-CMP-3..5)."""
from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import Conflict, ValidationFailed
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
from app.services.audit import audit as audit_event
from app.services.common import get_fx_rate, lock_for_update, notify, notify_role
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
SPLIT_OFFER_NOT_ON_RFQ = "APPROVAL_SPLIT_OFFER_NOT_ON_RFQ"
SPLIT_SHARE_INVALID = "APPROVAL_SPLIT_SHARE_INVALID"
AWARD_EXCEEDS_APPROVED = "APPROVAL_AWARD_EXCEEDS_APPROVED_AMOUNT"
RFQ_NOT_OPEN = "APPROVAL_RFQ_NOT_OPEN"
RFQ_HAS_NO_AWARDABLE_OFFER = "APPROVAL_RFQ_HAS_NO_AWARDABLE_OFFER"
OFFER_REJECTED = "APPROVAL_OFFER_REJECTED"
OFFER_COMMITS_NOTHING = "APPROVAL_OFFER_COMMITS_NOTHING"

#: The statuses an RFQ can still be awarded in. `services/rfq.py:OPEN_RFQ_STATUSES` is the same list
#: and `tests/test_api_request_approval_awardable.py` asserts the two agree, because they answer the
#: same question: this one guards the endpoint, that one drives the board. It is an allowlist on
#: purpose - a denylist of the terminal statuses reads as awardable for any status added later, and
#: the sweep already writes one (`expired`) that the frontend type did not carry.
AWARDABLE_RFQ_STATUSES = frozenset({"draft", "sent", "replied", "negotiating"})

#: Rounding slack when an awarded total is compared with the approved amount: the approved amount is
#: stored to four places and each line total is rounded to four places before the sum, so a cent of
#: drift is arithmetic, not an overrun.
AMOUNT_TOLERANCE = Decimal("0.01")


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
       to them, or the caller is the administrator. The tenant administrator is the one role above
       the layers: Mo's decision is that it approves at any step so a chain never stalls waiting for
       a second person, and it is not bound by an approval limit either. Segregation of duties still
       applies to it (control 2): an administrator who raised the request or buys the RFQ cannot
       approve its award.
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
    administrator = bool(getattr(user, "is_superadmin", False)) or "admin" in roles

    if approval.approver_role not in roles and not delegated and not administrator:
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
    if committing and administrator:
        # The administrator is not limited: a missing or small limit on the admin role would put the
        # chain back behind a second approver, which is the stall this rule exists to prevent.
        limit = None
    elif committing:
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
            "delegated": delegated, "committing": committing, "administrator": administrator}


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


async def award_commitment(session: AsyncSession, tenant: Tenant, rfq: RFQ,
                           offers: list[Offer], shares: dict[str, Decimal] | None = None) -> Decimal:
    """What awarding these offers commits, in the RFQ's own currency.

    The purchase order is built from the offer's lines in the *offer's* currency
    (`services/po.py:create_po_for_offer`), so a comparison against the approved amount is only
    meaningful after the same conversion the comparison screen uses. Shares multiply the line
    quantities, so they multiply the commitment too.
    """
    shares = shares or {}
    total = Decimal("0")
    for offer in offers:
        share = Decimal(str(shares.get(offer.id, Decimal("1"))))
        rate = await get_fx_rate(session, offer.currency or rfq.currency, rfq.currency,
                                 tenant_id=tenant.id)
        total += Decimal(str(offer.subtotal or 0)) * Decimal(str(rate)) * share
    return numbers.money(total)


async def offers_for_award(session: AsyncSession, tenant: Tenant, rfq: RFQ,
                           offer_ids: list[str]) -> tuple[list[Offer], list[str]]:
    """The named offers that really belong to this RFQ and tenant, plus the ids that do not."""
    wanted = [offer_id for offer_id in dict.fromkeys(offer_ids) if offer_id]
    if not wanted:
        return [], []
    rows = list((await session.execute(
        select(Offer).where(Offer.id.in_(wanted), Offer.rfq_id == rfq.id,
                            Offer.tenant_id == tenant.id)
    )).scalars().all())
    found = {row.id for row in rows}
    return rows, [offer_id for offer_id in wanted if offer_id not in found]


async def split_problems(session: AsyncSession, tenant: Tenant, rfq: RFQ,
                         split: list[dict]) -> list[tuple[str, str]]:
    """Everything wrong with a split award, as (code, human reason) pairs.

    A share is the fraction of each quoted line that goes to that supplier. It is used to multiply
    quantities when the purchase orders are built, so an unchecked share is an unchecked order: a
    share of 5 orders five times the quoted quantity, and a negative share orders a negative one.
    """
    problems: list[tuple[str, str]] = []
    shares: dict[str, Decimal] = {}
    for entry in split:
        offer_id = str((entry or {}).get("offer_id") or "")
        if not offer_id:
            problems.append((SPLIT_SHARE_INVALID, "Every split line needs an offer_id."))
            continue
        share = numbers.parse_decimal(entry.get("share"))
        if share is None or share <= 0 or share > 1:
            problems.append((SPLIT_SHARE_INVALID,
                             f"Share for offer {offer_id} must be greater than 0 and at most 1 "
                             f"(got {entry.get('share')!r})."))
            continue
        if offer_id in shares:
            problems.append((SPLIT_SHARE_INVALID, f"Offer {offer_id} appears twice in the split."))
            continue
        shares[offer_id] = share
    total = sum(shares.values(), Decimal("0"))
    if shares and total > Decimal("1") + Decimal("0.000001"):
        problems.append((SPLIT_SHARE_INVALID,
                         f"The shares add up to {total}, which awards more than the whole request."))
    offers, foreign = await offers_for_award(session, tenant, rfq, list(shares))
    if foreign:
        problems.append((SPLIT_OFFER_NOT_ON_RFQ,
                         "These offers are not on this RFQ: " + ", ".join(foreign)))
    return problems


async def award_over_approval(session: AsyncSession, tenant: Tenant, rfq: RFQ, approval: Approval,
                             split_rows: list[dict]) -> str:
    """The refusal message when the award commits more than the chain approved, else ""."""
    if split_rows:
        shares = {str(entry.get("offer_id")): Decimal(str(entry.get("share") or 1))
                  for entry in split_rows if entry.get("offer_id")}
        offers, _ = await offers_for_award(session, tenant, rfq, list(shares))
    elif approval.offer_id:
        offers, _ = await offers_for_award(session, tenant, rfq, [approval.offer_id])
        shares = {}
    else:
        return ""
    if not offers:
        return ""
    committed = await award_commitment(session, tenant, rfq, offers, shares)
    approved = Decimal(str(approval.amount or 0))
    if committed > approved + AMOUNT_TOLERANCE:
        return (f"This award commits {numbers.fmt_amount(committed, approval.currency or rfq.currency, 'en')} "
                f"but only {numbers.fmt_amount(approved, approval.currency or rfq.currency, 'en')} was "
                "approved. Raise a new approval for the difference instead of awarding more than was "
                "signed for.")
    return ""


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


async def awardable_offers(session: AsyncSession, tenant: Tenant, rfq: RFQ) -> list[Offer]:
    """The offers on this RFQ that an award could be built from.

    A rejected quote is still a column on the comparison - the buyer is shown it, struck through, so
    the decision that excluded it stays visible - but it is not something to award, and a comparison
    with only rejected columns is a comparison with nothing in it.
    """
    rows = list((await session.execute(
        select(Offer).where(Offer.rfq_id == rfq.id, Offer.tenant_id == tenant.id,
                            Offer.status != "rejected")
    )).scalars().all())
    return rows


async def request_approval(session: AsyncSession, tenant: Tenant, rfq: RFQ, *, offer_ids: list[str],
                           amount: Decimal, requested_by: str | None = None,
                           split: list[dict] | None = None) -> list[Approval]:
    # Nothing below this line asks whether the request can be awarded at all, and without this the
    # endpoint would open a chain on a closed, cancelled or expired RFQ, and a zero-amount chain on an
    # RFQ nobody answered - a decision that cannot be carried out, offered to an approver who cannot
    # see why. The RFQ screen's "ready to award" action is not the guard; it is a label.
    if rfq.status not in AWARDABLE_RFQ_STATUSES:
        raise Conflict(
            f"{rfq.code} is {rfq.status}: there is nothing left to award, so no approval can be "
            "requested for it.",
            code=RFQ_NOT_OPEN.lower(),
            extra={"status": rfq.status, "awardable_statuses": sorted(AWARDABLE_RFQ_STATUSES)},
        )
    if not await awardable_offers(session, tenant, rfq):
        raise Conflict(
            f"No offer on {rfq.code} can be awarded: none came back, or every one was rejected.",
            code=RFQ_HAS_NO_AWARDABLE_OFFER.lower(),
            extra={"rfq_id": rfq.id},
        )
    # The amount a chain approves is the ceiling every award is checked against, so it is derived here
    # from the named offers and not taken on trust: a caller that asks for less than the award commits
    # is refused rather than quietly given a bigger number, because a silent adjustment would also
    # silently move the approval to a different band.
    offers, foreign = await offers_for_award(session, tenant, rfq, offer_ids)
    if foreign:
        raise ValidationFailed("These offers are not on this RFQ: " + ", ".join(foreign),
                               code=SPLIT_OFFER_NOT_ON_RFQ.lower())
    rejected = [offer.id for offer in offers if offer.status == "rejected"]
    if rejected:
        raise Conflict(
            "A rejected offer cannot be awarded: " + ", ".join(rejected)
            + ". The supplier was excluded on this request, so the chain would approve a decision "
            "that has already been taken the other way.",
            code=OFFER_REJECTED.lower(),
            extra={"offer_ids": rejected},
        )
    # A split award commits its shares, not the whole quotes: an award that divides the request
    # between two suppliers orders a fraction of each quote, and checking the request against the
    # undivided total refused every split the comparison screen could produce. The shares are
    # validated here first, because an unchecked share is an unchecked ceiling: a share of 1.5 would
    # authorise an award half again larger than anything that can be ordered.
    shares: dict[str, Decimal] = {}
    if split:
        problems = await split_problems(session, tenant, rfq, split)
        if problems:
            raise ValidationFailed("; ".join(reason for _, reason in problems),
                                   code=problems[0][0].lower())
        for entry in split:
            offer_id = str((entry or {}).get("offer_id") or "")
            share = numbers.parse_decimal((entry or {}).get("share"))
            if offer_id and share is not None:
                shares[offer_id] = share
    commitment = await award_commitment(session, tenant, rfq, offers, shares or None)
    if commitment <= 0:
        raise ValidationFailed(
            "These offers commit nothing, so there is no amount to approve.",
            code=OFFER_COMMITS_NOTHING.lower(),
            extra={"rfq_id": rfq.id},
        )
    if Decimal(str(amount or 0)) + AMOUNT_TOLERANCE < commitment:
        raise ValidationFailed(
            "The amount asked for "
            f"({numbers.fmt_amount(Decimal(str(amount or 0)), rfq.currency, 'en')}) is less than what "
            f"these offers commit ({numbers.fmt_amount(commitment, rfq.currency, 'en')}). Ask for the "
            "amount that will actually be ordered.",
            code=AWARD_EXCEEDS_APPROVED.lower(),
        )

    existing = list((await session.execute(
        select(Approval).where(Approval.tenant_id == tenant.id, Approval.rfq_id == rfq.id,
                               Approval.status.in_(["pending", "awaiting_next", "revision_requested"]))
    )).scalars().all())
    if existing:
        # A chain has one step waiting at a time. Returning the whole chain made a repeat request
        # look like a second approval to grant, and the steps behind the first were served as
        # actionable before their turn.
        actionable = [row for row in existing if row.status in {"pending", "revision_requested"}]
        current = min(actionable or existing, key=lambda row: row.step_no)
        # The award this request names, in a shape that can be compared with the open one: the split
        # with its shares, or the single offer with no share at all. Comparing only the offer ids
        # made a split request and a single-winner request look alike (both name offers), and
        # comparing only when *both* sides carried a split let a split request fall through to an
        # open single-winner approval. The screen then reported success for an award nobody asked
        # for, and the approval that decided it issued one order to one supplier at 100%.
        requested = {
            str(entry.get("offer_id")): str(numbers.parse_decimal(entry.get("share")))
            for entry in (split or []) if entry and entry.get("offer_id")
        }
        if not requested:
            requested = {str(offer_id): "" for offer_id in offer_ids if offer_id}
        open_award = {
            str(entry.get("offer_id")): str(numbers.parse_decimal(entry.get("share")))
            for entry in (current.split_award or []) if entry and entry.get("offer_id")
        }
        if not open_award and current.offer_id:
            open_award = {str(current.offer_id): ""}
        if requested != open_award:
            raise Conflict(
                f"An approval is already open on {rfq.code} for a different award: "
                + ", ".join(sorted(open_award))
                + ". Decide or withdraw it before raising another.",
                code="approval_already_open",
                extra={"open_approval_id": current.id, "offer_ids": sorted(open_award),
                       "requested_offer_ids": sorted(requested)},
            )
        return [current]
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

    # A split names offers and shares from the request body. Neither is trusted: the offers must
    # belong to this RFQ and tenant, and the shares must be real fractions that add up to at most one.
    if split_rows:
        problems = await split_problems(session, tenant, rfq, split_rows)
        if problems:
            await audit_event(session, tenant_id=tenant.id, action="approval.refused", actor_id=user.id,
                              actor_label=user.email, entity_type="approval", entity_id=approval.id,
                              after={"decision": decision, "codes": [code for code, _ in problems],
                                     "reasons": [reason for _, reason in problems],
                                     "split": split_rows})
            await session.flush()
            return {"ok": False, "codes": [code for code, _ in problems],
                    "error": "; ".join(reason for _, reason in problems)}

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

    # The number the chain approved is the ceiling for what the award may commit. Without this the
    # approval is a formality: the order is built from the offer's own lines, and nothing else compares
    # the two numbers.
    if completing:
        over = await award_over_approval(session, tenant, rfq, approval, split_rows)
        if over:
            await audit_event(session, tenant_id=tenant.id, action="approval.refused", actor_id=user.id,
                              actor_label=user.email, entity_type="approval", entity_id=approval.id,
                              after={"decision": decision, "codes": [AWARD_EXCEEDS_APPROVED],
                                     "reasons": [over], "amount": str(approval.amount)})
            await session.flush()
            return {"ok": False, "codes": [AWARD_EXCEEDS_APPROVED], "error": over}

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
        shares: dict[str, Decimal] = {}
        for entry in split:
            offer_id = str((entry or {}).get("offer_id") or "")
            if offer_id:
                shares[offer_id] = Decimal(str(entry.get("share") or 1))
        problems = await split_problems(session, tenant, rfq, split)
        if problems:
            # Nothing has been written yet: the caller's transaction rolls back and the approval stays
            # pending. A silent `continue` here used to drop part of an award without telling anyone.
            raise ValidationFailed("; ".join(reason for _, reason in problems),
                                   code=problems[0][0].lower())
        over = await award_over_approval(session, tenant, rfq, approval, split)
        if over:
            raise ValidationFailed(over, code=AWARD_EXCEEDS_APPROVED.lower())
        offers, _ = await offers_for_award(session, tenant, rfq, list(shares))
        for offer in offers:
            offer.status = "selected"
            orders.append(await create_po_for_offer(session, tenant, rfq, offer, created_by=user.id,
                                                   share=shares[offer.id],
                                                   award_approval=approval))
    elif approval.offer_id:
        over = await award_over_approval(session, tenant, rfq, approval, [])
        if over:
            raise ValidationFailed(over, code=AWARD_EXCEEDS_APPROVED.lower())
        offers, _ = await offers_for_award(session, tenant, rfq, [approval.offer_id])
        if not offers:
            raise ValidationFailed("The approved offer is not on this RFQ.",
                                   code=SPLIT_OFFER_NOT_ON_RFQ.lower())
        offer = offers[0]
        offer.status = "selected"
        orders.append(await create_po_for_offer(session, tenant, rfq, offer, created_by=user.id,
                                               award_approval=approval))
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
