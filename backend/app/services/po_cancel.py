"""Cancelling an issued purchase order (FR-PO-5).

The order was not cancellable at all: a wrong award was corrected with money (a credit note plus a
second order) and the first one stood for ever, holding its budget commitment and its place in every
total. This module makes the order itself cancellable, without pretending that what already happened
did not happen.

Three rules shape it.

1. **Any circumstance, never a lie.** An order can be cancelled from any live status, and from
   ``closed`` too. What changes with the state is not *whether* it can be cancelled but what the
   cancellation leaves behind: nothing to unwind when the supplier has not delivered, a goods return
   when the warehouse has the goods, a supplier credit when an invoice was recorded. Goods cannot be
   un-received and an invoice cannot be un-issued, so the order is marked cancelled and the paper it
   produced is routed to a return or a credit, never erased.
2. **The money follows the goods.** The commitment the order still holds goes back to the budget
   (``release``). What a receipt already consumed stays consumed, because the goods did arrive and
   the money is spent; it only comes back when the goods go back or the supplier credits them. A
   cancellation that released the consumed part would report money as free that is already gone.
3. **The same authority that approved the award, and nobody below it.** The gate is
   ``approval.authority`` on the step that committed the award, so role, delegation, segregation of
   duties and the approver's own limit all apply exactly as they did when the order was issued.

The obligations are *derived* from the receipts and invoices every time they are read, never frozen
into the cancellation row: a credit note recorded later closes its obligation on the same screen
without anybody editing the cancellation.
"""
from __future__ import annotations

import logging
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.entities import (
    RFQ,
    Approval,
    BudgetOverride,
    GoodsReceipt,
    PurchaseOrder,
    PurchaseRequisition,
    SupplierCreditNote,
    SupplierInvoice,
    Tenant,
    User,
)
from app.services import approval as approval_service
from app.services import budget as budget_service
from app.services import numbers, p2p
from app.services.audit import audit
from app.services.common import lock_for_update, notify, notify_role

log = logging.getLogger("procureai.po_cancel")

CANCELLED = "cancelled"

#: The one status a cancellation cannot come from. Everything else is cancellable, and deliberately
#: not as an allow-list: a row carrying a status this build has never heard of (an older deployment's
#: value, an imported order) is still an order the company must be able to give back.
NOT_CANCELLABLE = "cancelled"

#: The order carries no link to the approval that authorised it, while its RFQ does carry approved
#: steps. The authority is knowable but was not recorded, and guessing between chains is how the
#: wrong person gets to give the money back, so this is a refusal with a way out.
AWARD_AUTHORITY_UNKNOWN = "AWARD_AUTHORITY_UNKNOWN"

#: What the cancellation leaves behind. The screen reads this to tell the truth about the state.
ROUTE_NOTHING = "nothing_to_unwind"
ROUTE_RETURN = "return_goods"
ROUTE_CREDIT = "credit_invoice"
ROUTE_RETURN_AND_CREDIT = "return_goods_and_credit_invoice"

#: Invoices that still owe the tenant something after the order was cancelled. A void invoice owes
#: nothing; a paid one owes a refund rather than a credit, which the screen says in words.
OPEN_INVOICE_STATUSES = ("received", "matched", "mismatched", "incomplete", "disputed",
                         "approved", "partially_paid", "paid")


async def award_approval(session: AsyncSession, tenant: Tenant, po: PurchaseOrder) -> Approval | None:
    """The approval step that authorised this order, looked up from the link the order carries.

    The committing step is the last one in its chain, which is why it is the highest ``step_no`` of
    that chain and not the first row: an earlier step reviewed the award, only the last one obliged
    the company. That is now a fact recorded when the order is created (``award_approval_id``) and
    looked up here, not a search: an RFQ can carry more than one chain (a re-award, a chain for
    another amount), and searching the RFQ's approvals for the highest step number returned a
    different award's step, which handed the cancelling authority to whoever held that chain's role
    and refused the people who had actually committed this spend.
    """
    if not po.award_approval_id:
        return None
    return (await session.execute(
        select(Approval).where(Approval.id == po.award_approval_id,
                               Approval.tenant_id == tenant.id)
    )).scalars().first()


async def _rfq_has_approved_award(session: AsyncSession, tenant: Tenant,
                                 po: PurchaseOrder) -> bool:
    """Whether the order's RFQ carries any approved step, i.e. an award exists to point at."""
    if not po.rfq_id:
        return False
    found = (await session.execute(
        select(Approval.id).where(Approval.tenant_id == tenant.id, Approval.rfq_id == po.rfq_id,
                                  Approval.status == "approved").limit(1)
    )).scalars().first()
    return found is not None


async def _requisition(session: AsyncSession, tenant: Tenant, po: PurchaseOrder):
    if not po.rfq_id:
        return None
    rfq = (await session.execute(
        select(RFQ).where(RFQ.id == po.rfq_id, RFQ.tenant_id == tenant.id))).scalar_one_or_none()
    if rfq is None or not rfq.pr_id:
        return None
    return (await session.execute(
        select(PurchaseRequisition).where(PurchaseRequisition.id == rfq.pr_id,
                                          PurchaseRequisition.tenant_id == tenant.id)
    )).scalar_one_or_none()


async def cancel_authority(session: AsyncSession, tenant: Tenant, po: PurchaseOrder,
                           user: User) -> dict:
    """Whether this user may cancel this order, and why not when they may not.

    The authority is the award's own: the committing step's role (or a delegation to this user), the
    segregation-of-duties rule, and the approver's limit against the order's amount. There is no
    administrator bypass, for the same reason there is none on the award itself.

    Two things keep that from stranding an order:

    * an order with no approval on record (seeded, imported, or raised before approvals existed) is
      held to the limit an award of its size would need today;
    * if the award's authority no longer exists — the step role is held by nobody whose limit still
      covers this order, which happens when a limit is lowered after the order was issued — the same
      limit test takes over, and the audit row records that this is the basis. An order the company
      cannot give back would be worse than the drift it came from.
    """
    approval = await award_approval(session, tenant, po)
    if approval is not None:
        rfq = (await session.execute(
            select(RFQ).where(RFQ.id == approval.rfq_id))).scalar_one_or_none()
        gate = await approval_service.authority(session, tenant, approval, rfq, user, committing=True)
        if gate["ok"]:
            return {**gate, "basis": "award_approval", "approval_id": approval.id,
                    "approver_role": approval.approver_role}
        holders = await qualified_holders(session, tenant, approval.approver_role,
                                         Decimal(str(po.amount or 0)), po.currency)
        if holders:
            return {**gate, "basis": "award_approval", "approval_id": approval.id,
                    "approver_role": approval.approver_role,
                    "reasons": gate["reasons"] + [
                        f"The order was committed by the {approval.approver_role} step; "
                        f"{len(holders)} user(s) still hold that authority for this amount."]}
        # Nobody holds the award's authority any more: fall through to the limit test rather than
        # leaving the order uncancellable.
        limit_gate = await _limit_gate(session, tenant, po, user)
        return {**limit_gate,
                "basis": "approval_limit_award_authority_gone",
                "approver_role": approval.approver_role,
                "reasons": limit_gate["reasons"]}

    # No link on the order. An order with no approving step at all (seeded, imported, or raised
    # before approvals existed) is held to the limit an award of its size would need today. An order
    # whose RFQ does carry approved steps is a different case: the authority is knowable but was not
    # recorded on this order, and choosing a chain for it would be the guess that hands the money to
    # the wrong person. Refused, with the missing fact named, until it is recorded.
    if await _rfq_has_approved_award(session, tenant, po):
        return {"ok": False, "codes": [AWARD_AUTHORITY_UNKNOWN], "limit": None, "delegated": False,
                "committing": True, "basis": "award_approval_unrecorded",
                "reasons": ["This order does not record which approval authorised it, so the "
                            "authority to cancel it cannot be established. An administrator has to "
                            "record that approval on the order first; guessing between approval "
                            "chains would let the wrong person give the money back."]}

    return {**(await _limit_gate(session, tenant, po, user)), "basis": "approval_limit"}


async def qualified_holders(session: AsyncSession, tenant: Tenant, role_code: str, amount: Decimal,
                            currency: str) -> list[str]:
    """Active users who hold a role and an approval limit that still covers this amount."""
    users = list((await session.execute(
        select(User).where(User.tenant_id == tenant.id, User.is_active.is_(True))
    )).scalars().all())
    holders: list[str] = []
    for candidate in users:
        if role_code not in [str(role) for role in (candidate.roles or [])]:
            continue
        limit = await approval_service.effective_limit(session, tenant, candidate, None)
        if limit is not None and limit >= amount:
            holders.append(candidate.id)
    return holders


async def _limit_gate(session: AsyncSession, tenant: Tenant, po: PurchaseOrder,
                      user: User) -> dict:
    """The limit an award of this size would need, applied to a cancellation."""
    roles = [str(role) for role in (user.roles or [])]
    # The same category the award gate would have used: a category-specific limit is the authority for
    # that category, and ignoring it made a category-only tenant uncancellable.
    pr = await _requisition(session, tenant, po)
    limit = await approval_service.effective_limit(
        session, tenant, user, (pr.category_code if pr is not None else None))
    reasons: list[str] = []
    codes: list[str] = []
    if not roles:
        codes.append("NO_ROLE")
        reasons.append("This user holds no role, so it cannot cancel an order.")
    if limit is None:
        codes.append(approval_service.LIMIT_NOT_CONFIGURED)
        reasons.append("No approval limit is configured for this user's roles, so this order cannot "
                       "be cancelled until an administrator sets one.")
    elif Decimal(str(po.amount or 0)) > limit:
        codes.append(approval_service.ABOVE_LIMIT)
        reasons.append(f"The order is {numbers.fmt_amount(po.amount, po.currency, 'en')} and this "
                       f"user's limit is {numbers.fmt_amount(limit, po.currency, 'en')}.")
    return {"ok": not codes, "codes": codes, "reasons": reasons, "limit": limit,
            "delegated": False, "committing": True}


def receipt_value(po: PurchaseOrder, receipt: GoodsReceipt) -> Decimal:
    """What the warehouse actually accepted on one receipt, at the order's own prices.

    The same arithmetic the budget consumption used when the goods arrived, so the return figure and
    the money it has to give back are the same number.
    """
    from app.services.receiving import po_lines

    prices = {row["line_no"]: numbers.parse_decimal(row.get("unit_price")) or Decimal("0")
              for row in po_lines(po)}
    return numbers.money(sum(
        ((numbers.parse_decimal(line.get("accepted_qty")) or Decimal("0"))
         * prices.get(int(line.get("line_no") or 0), Decimal("0"))
         for line in (receipt.lines or [])), Decimal("0")
    ))


async def obligations(session: AsyncSession, tenant: Tenant, po: PurchaseOrder, *,
                      receipts: list[GoodsReceipt] | None = None,
                      invoices: list[SupplierInvoice] | None = None) -> dict:
    """What the cancelled order still owes the world, read from the documents themselves.

    Two kinds, because two different things already happened and they are undone in two different
    ways: goods that arrived have to go back (a return), and paper that was issued has to be credited
    (a supplier credit note). Neither is ever cancelled out of existence.
    """
    if receipts is None:
        receipts = list((await session.execute(
            select(GoodsReceipt).where(GoodsReceipt.tenant_id == tenant.id,
                                       GoodsReceipt.po_id == po.id)
            .order_by(GoodsReceipt.created_at)
        )).scalars().all())
    if invoices is None:
        invoices = list((await session.execute(
            select(SupplierInvoice).where(SupplierInvoice.tenant_id == tenant.id,
                                          SupplierInvoice.po_id == po.id)
            .order_by(SupplierInvoice.created_at)
        )).scalars().all())

    returns: list[dict] = []
    returns_value = Decimal("0")
    for receipt in receipts:
        if receipt.status not in {"received", "confirmed"}:
            continue
        value = receipt_value(po, receipt)
        if value <= 0:
            continue
        returns_value += value
        returns.append({
            "receipt_id": receipt.id, "code": receipt.code, "status": receipt.status,
            "value": str(value), "currency": po.currency,
            "received_at": receipt.received_at.isoformat() if receipt.received_at else None,
        })

    credits: list[dict] = []
    credits_value = Decimal("0")
    credited_by_invoice = await _credited_by_invoice(session, tenant, [row.id for row in invoices])
    for invoice in invoices:
        if invoice.status not in OPEN_INVOICE_STATUSES:
            continue
        total = numbers.money(invoice.total)
        credited = numbers.money(credited_by_invoice.get(invoice.id, Decimal("0")))
        open_credit = numbers.money(max(total - credited, Decimal("0")))
        if open_credit <= 0:
            continue
        credits_value += open_credit
        credits.append({
            "invoice_id": invoice.id, "number": invoice.number, "status": invoice.status,
            "total": str(total), "credited": str(credited), "open_credit": str(open_credit),
            "paid_amount": str(numbers.money(invoice.paid_amount)),
            "currency": invoice.currency,
            "refund": (numbers.parse_decimal(invoice.paid_amount) or Decimal("0")) > 0,
        })

    open_commitment = await budget_service.open_commitment(
        session, tenant, ref_type="purchase_order", ref_id=po.id,
        consumed_refs=[("receipt", row["receipt_id"]) for row in returns])

    if returns and credits:
        route = ROUTE_RETURN_AND_CREDIT
    elif returns:
        route = ROUTE_RETURN
    elif credits:
        route = ROUTE_CREDIT
    else:
        route = ROUTE_NOTHING
    return {
        "route": route,
        "goods_returns": returns,
        "invoice_credits": credits,
        "goods_return_value": str(numbers.money(returns_value)),
        "invoice_credit_value": str(numbers.money(credits_value)),
        "currency": po.currency,
        # What cancelling will actually hand back, read from the ledger rather than computed on a
        # screen: zero when the order is not coded to a budget, when close_po already released the
        # remainder, or when a receipt consumed its share.
        "open_commitment": open_commitment["amount"],
        "open_commitment_currency": open_commitment["currency"] or po.currency,
        "budgeted": open_commitment["budgeted"],
        "nothing_to_unwind": route == ROUTE_NOTHING,
    }


async def _credited_by_invoice(session: AsyncSession, tenant: Tenant,
                               invoice_ids: list[str]) -> dict[str, Decimal]:
    if not invoice_ids:
        return {}
    from sqlalchemy import func

    rows = (await session.execute(
        select(SupplierCreditNote.invoice_id, func.coalesce(func.sum(SupplierCreditNote.amount), 0))
        .where(SupplierCreditNote.tenant_id == tenant.id,
               SupplierCreditNote.invoice_id.in_(invoice_ids))
        .group_by(SupplierCreditNote.invoice_id)
    )).all()
    return {invoice_id: numbers.money(total) for invoice_id, total in rows}


async def cancel_purchase_order(session: AsyncSession, tenant: Tenant, po: PurchaseOrder, *,
                                user: User, reason: str, ip: str = "",
                                request_id: str = "") -> dict:
    """Cancel the order, give its commitment back and record what the cancellation leaves behind.

    Idempotency and concurrency: the row is locked and the status re-read inside the lock, so two
    cancellations arriving together produce one cancellation and one clean refusal, and the budget is
    released once. The reason is mandatory: a cancellation with no reason is a row nobody can audit.
    """
    if not (reason or "").strip():
        return {"ok": False, "code": "reason_required",
                "error": "Cancelling a purchase order needs a reason: it is what the audit trail keeps."}
    locked = await lock_for_update(session, PurchaseOrder, po.id, tenant_id=tenant.id)
    if locked is not None:
        po = locked
    if po.status == NOT_CANCELLABLE:
        return {"ok": False, "code": "already_cancelled",
                "error": f"Purchase order {po.code} is already cancelled.",
                "cancelled_at": po.cancelled_at.isoformat() if po.cancelled_at else None}

    gate = await cancel_authority(session, tenant, po, user)
    if not gate["ok"]:
        await audit(session, tenant_id=tenant.id, action="po.cancel_refused", actor_id=user.id,
                    actor_label=user.email, entity_type="purchase_order", entity_id=po.id,
                    after={"code": po.code, "status": po.status, "codes": gate["codes"],
                           "reasons": gate["reasons"],
                           "limit": str(gate["limit"]) if gate["limit"] is not None else None,
                           "basis": gate.get("basis"), "reason": reason[:300]},
                    ip=ip, request_id=request_id)
        await session.flush()
        return {"ok": False, "code": "not_permitted",
                "error": "; ".join(gate["reasons"]) or "This user cannot cancel this order.",
                "codes": gate["codes"], "reasons": gate["reasons"],
                "limit": str(gate["limit"]) if gate["limit"] is not None else None}

    from_status = po.status
    # Read what the order produced *before* the status changes, so the obligations describe the paper
    # that exists rather than the paper the new status would allow.
    before = await obligations(session, tenant, po)

    po.status = CANCELLED
    po.cancelled_at = datetime.now(UTC)
    po.cancelled_by = user.id
    po.cancel_reason = (reason or "").strip()[:1000]
    po.cancelled_from_status = from_status
    po.cancellation = {
        "cancelled_at": po.cancelled_at.isoformat(),
        "cancelled_by": user.id,
        "cancelled_by_label": user.email,
        "reason": po.cancel_reason,
        "from_status": from_status,
        "route": before["route"],
        "obligations": before,
        "authority": {"basis": gate.get("basis"), "approver_role": gate.get("approver_role"),
                      "limit": str(gate["limit"]) if gate["limit"] is not None else None},
    }
    await session.flush()

    # An invoice that was already approved stays payable, and a payable invoice can be paid and then
    # posted - the two money paths after approval. Moving every still-open invoice to `disputed` is
    # what closes them: `record_payment` only pays approved/partially_paid, and a posting needs an
    # approved or paid invoice. The paper is kept; its own status now says the money is not to leave
    # against a cancelled order.
    disputed: list[str] = []
    for invoice in (await session.execute(
            select(SupplierInvoice).where(SupplierInvoice.tenant_id == tenant.id,
                                          SupplierInvoice.po_id == po.id,
                                          SupplierInvoice.status.in_(OPEN_INVOICE_STATUSES))
    )).scalars().all():
        if invoice.status == "disputed":
            continue
        invoice.status = "disputed"
        note = f"[order cancelled] {po.code}: {po.cancel_reason}"
        invoice.notes = ((invoice.notes or "") + "\n" + note).strip()[:2000]
        disputed.append(invoice.number)
    await session.flush()

    # The commitment the order still holds goes back. What a receipt consumed does not: the goods are
    # here, so the money is spent until they go back or the supplier credits them. The receipts are
    # named because they are what consumed against the budget on this order's behalf.
    released = await budget_service.release_reference(
        session, tenant, ref_type="purchase_order", ref_id=po.id,
        consumed_refs=[("receipt", row["receipt_id"]) for row in before["goods_returns"]],
        actor_id=user.id, reason=f"order {po.code} cancelled: {po.cancel_reason}"[:400])
    if released.get("released"):
        await audit(session, tenant_id=tenant.id, action="budget.released_on_cancel",
                    actor_id=user.id, actor_label=user.email, entity_type="purchase_order",
                    entity_id=po.id,
                    after={"code": po.code, "release": budget_service.jsonable(released)})

    # An override is a named permission to spend past the cap, and a cancelled order must not keep
    # one: the money comes back but the grant would stay live on the budget screen, so a dead order
    # would still be authorising spend. Revoked, never deleted - the history of who allowed what is
    # part of the record.
    overrides_revoked: list[str] = []
    for row in (await session.execute(
            select(BudgetOverride).where(BudgetOverride.tenant_id == tenant.id,
                                         BudgetOverride.ref_type == "purchase_order",
                                         BudgetOverride.ref_id == po.id,
                                         BudgetOverride.status == "active"))).scalars().all():
        await budget_service.revoke_override(
            session, tenant, row.id, actor_id=user.id,
            reason=f"order {po.code} cancelled: {po.cancel_reason}"[:400])
        overrides_revoked.append(row.id)

    await audit(session, tenant_id=tenant.id, action="po.cancelled", actor_id=user.id,
                actor_label=user.email, entity_type="purchase_order", entity_id=po.id,
                after={"code": po.code, "amount": str(po.amount), "currency": po.currency,
                       "from_status": from_status, "reason": po.cancel_reason,
                       "route": before["route"],
                       "goods_returns": [row["code"] for row in before["goods_returns"]],
                       "invoice_credits": [row["number"] for row in before["invoice_credits"]],
                       "invoices_disputed": disputed,
                       "erp_status": po.erp_status or "",
                       "overrides_revoked": overrides_revoked,
                       "released": released.get("amount", "0"),
                       "released_currency": released.get("currency", po.currency),
                       "consumed_kept": released.get("consumed_kept", "0"),
                       "authority": po.cancellation["authority"]}, ip=ip, request_id=request_id)

    # The snapshot is what a screen reads later, so it carries what actually moved, not what the
    # figures looked like before the release.
    po.cancellation = {**(po.cancellation or {}),
                       "budget": {"released": released.get("amount", "0"),
                                  "currency": released.get("currency", po.currency),
                                  "consumed_kept": released.get("consumed_kept", "0"),
                                  "overrides_revoked": len(overrides_revoked)}}
    await session.flush()

    if (po.erp_status or "") == "exported":
        # The ERP holds an order the platform has given back. Nothing here can reach into it, so the
        # reversal is raised as work for a human and left on the record rather than assumed.
        await audit(session, tenant_id=tenant.id, action="po.cancel_erp_reversal_required",
                    actor_id=user.id, actor_label=user.email, entity_type="purchase_order",
                    entity_id=po.id, after={"code": po.code, "erp_status": po.erp_status},
                    ip=ip, request_id=request_id)
        await notify_role(session, tenant_id=tenant.id, role_code="procurement_manager",
                          kind="po_cancelled_erp",
                          title=f"PO {po.code} cancelled after it reached the ERP",
                          title_ar=f"ألغي أمر الشراء {po.code} بعد ترحيله إلى نظام ERP",
                          body=("The order was exported before it was cancelled. Reverse or cancel it "
                                "in the ERP so the two systems agree."),
                          link=f"/purchase-orders/{po.id}", severity="warning")

    body = (f"Cancelled by {user.email}: {po.cancel_reason}"
            + (f" · {released.get('amount')} {released.get('currency') or po.currency} released"
               if released.get("released") else ""))
    await notify(session, tenant_id=tenant.id, user_id=po.created_by, kind="po_cancelled",
                 title=f"PO {po.code} cancelled",
                 title_ar=f"تم إلغاء أمر الشراء {po.code}",
                 body=body, link=f"/purchase-orders/{po.id}", severity="warning")
    if before["invoice_credits"]:
        # Finance owns the credit: the order is cancelled but the supplier's paper is still out.
        await notify_role(
            session, tenant_id=tenant.id, role_code="finance_approver", kind="po_cancelled_credit_due",
            title=f"PO {po.code} cancelled with invoices to credit",
            title_ar=f"أُلغي أمر الشراء {po.code} وتوجد فواتير تحتاج إشعاراً دائناً",
            body=(f"{len(before['invoice_credits'])} invoice(s), "
                  f"{before['invoice_credit_value']} {before['currency']} open: "
                  + ", ".join(row["number"] for row in before["invoice_credits"])),
            link=f"/purchase-orders/{po.id}", severity="warning")
    if before["goods_returns"]:
        await notify_role(
            session, tenant_id=tenant.id, role_code="warehouse", kind="po_cancelled_return_due",
            title=f"PO {po.code} cancelled with goods to return",
            title_ar=f"أُلغي أمر الشراء {po.code} وتوجد بضاعة ترد للمورد",
            body=(f"{len(before['goods_returns'])} receipt(s), "
                  f"{before['goods_return_value']} {before['currency']}: "
                  + ", ".join(row["code"] for row in before["goods_returns"])),
            link=f"/purchase-orders/{po.id}", severity="warning")
    await p2p.touch(session, tenant.id, po, actor_id=user.id, source="po_cancelled")

    return {
        "ok": True, "id": po.id, "code": po.code, "status": po.status,
        "cancelled_at": po.cancelled_at.isoformat(), "cancelled_by": user.id,
        "cancelled_by_label": user.email, "reason": po.cancel_reason,
        "from_status": from_status, "route": before["route"],
        "budget": {"released": released.get("amount", "0"),
                   "currency": released.get("currency", po.currency),
                   "consumed_kept": released.get("consumed_kept", "0"),
                   "movements": released.get("movements", [])},
        "invoices_disputed": disputed,
        "obligations": before,
    }
