"""Writing an offer: the one place its lines, totals, FX and price history are produced.

Two paths produce offers. `services/extraction.py` parses a supplier's reply into fields and calls
`write_offer` with the lines it reconstructed; `record_offer` here is the path for a quote that never
arrived as a message - a buyer who rang the supplier, or a quote sitting in a mailbox nobody
connected. Both end in the same writer, so a hand-recorded offer carries exactly the totals, the FX
conversion, the price-history row and the invitation/RFQ transitions a parsed one does. Two copies of
that arithmetic would drift the first time one of them was fixed.
"""
from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import Conflict, ValidationFailed
from app.db.models.entities import (
    RFQ,
    Offer,
    OfferLine,
    PriceHistory,
    RFQLine,
    RFQSupplier,
    Supplier,
    Tenant,
)
from app.services import numbers
from app.services.common import get_fx_rate
from app.services.rfq import append_stage

log = logging.getLogger("procureai.offers")

#: An RFQ in one of these states is still buying, so a quote can still land on it. A draft has not
#: been sent to anyone (there is no invitation to answer), and a closed or cancelled request is
#: finished: recording an offer against it would reopen a decision somebody already made.
OFFERABLE_STATUSES = ("sent", "replied", "negotiating")

#: Lead time is a delivery promise in days. The bound is generous but finite: a quote promising
#: delivery in a decade is a typo, and the OTIF metric would carry it for ever.
MAX_LEAD_TIME_DAYS = 3650
#: Validity is how long the price holds. Same reasoning, shorter horizon.
MAX_VALIDITY_DAYS = 365

#: Egyptian tax registration numbers are nine digits, printed with or without hyphens (the same
#: number is the VAT number); a commercial register number is six to eight digits and is always read
#: with its issuing governorate. Both are formats, not checks: the authority publishes no check digit,
#: so this refuses a phone number typed into the wrong box and nothing more.
TAX_REGISTRATION_PATTERN = r"^\d{3}-?\d{3}-?\d{3}$"
COMMERCIAL_REGISTRY_PATTERN = r"^\d{6,8}$"


def _price(value: object, *, field: str) -> Decimal:
    """A price a human typed, parsed and bounded the way every other money value is."""
    parsed = numbers.parse_decimal(value)
    if parsed is None:
        raise ValidationFailed(f"{field} must be a number.")
    try:
        bounded = numbers.bounded(parsed, numbers.MAX_AMOUNT, field=field)
    except ValueError as exc:
        # `numbers.bounded` raises for a value the column cannot hold. Every other caller turns that
        # into a refusal (`api/v1/rfq_comparison.py` does the same for the policy prices); a number
        # past the bound is the client's input, not an internal error.
        raise ValidationFailed(str(exc)) from exc
    if bounded is None or bounded <= 0:
        raise ValidationFailed(f"{field} must be greater than zero: an offer with no price is not an offer.")
    return numbers.money(bounded)


def digits_only(value: str | None) -> str:
    return "".join(ch for ch in (value or "") if ch.isdigit())


async def write_offer(
    session: AsyncSession,
    tenant: Tenant,
    *,
    rfq: RFQ,
    supplier: Supplier,
    lines: list[dict],
    currency: str,
    incoterm: str,
    payment_terms: str,
    lead_time_days: int | None,
    validity_date: datetime | None,
    moq: Decimal | None,
    status: str,
    confidence: Decimal,
    is_low_confidence: bool,
    notes: str = "",
    extraction_id: str | None = None,
    created_by: str | None = None,
) -> Offer:
    """Persist one offer and the facts that follow from it arriving.

    `lines` is the offer's priced lines, already resolved to RFQ lines:
    `{rfq_line_id, description, quantity, uom, unit_price, lead_time_days?, moq?, confidence?}`.
    Everything downstream - line totals, subtotal, the FX rate to the RFQ's currency, the base
    total, the TCO starting point, the price-history row, the invitation's answered state and the
    RFQ's move to "replied" - is computed once, here.
    """
    if not lines:
        raise ValidationFailed("An offer needs at least one priced line.")
    offer = Offer(
        tenant_id=tenant.id, rfq_id=rfq.id, supplier_id=supplier.id, currency=currency,
        incoterm=incoterm, payment_terms=payment_terms, lead_time_days=lead_time_days,
        validity_date=validity_date, moq=moq, confidence=confidence,
        is_low_confidence=is_low_confidence, status=status, notes=notes[:2000],
        extraction_id=extraction_id, created_by=created_by,
    )
    session.add(offer)
    await session.flush()

    subtotal = Decimal("0")
    for row in lines:
        line_total = numbers.money(Decimal(str(row["unit_price"])) * Decimal(str(row["quantity"])))
        session.add(OfferLine(
            tenant_id=tenant.id, offer_id=offer.id, rfq_line_id=row.get("rfq_line_id"),
            description=str(row.get("description") or "")[:400], quantity=row["quantity"],
            uom=row.get("uom") or "pcs", unit_price=row["unit_price"], currency=currency,
            line_total=line_total, lead_time_days=row.get("lead_time_days"),
            moq=row.get("moq"), confidence=row.get("confidence") or confidence,
        ))
        subtotal += line_total

    fx = await get_fx_rate(session, currency, rfq.currency, tenant_id=tenant.id)
    offer.subtotal = numbers.money(subtotal)
    offer.fx_rate = fx
    offer.total_base = numbers.money(offer.subtotal * fx)
    # Landed cost and TCO are computed when the comparison is built (`services/comparison.py`); this
    # is the starting value every offer carries before anything reads it.
    offer.tco_total = offer.total_base

    # Keyed on the RFQ line, not on the wording the quote used: `price_context_for` looks the item up
    # by the RFQ line's description, and a reply that words the item its own way ("Steel bars 16 mm"
    # against "Rebar 16mm B420D أطوال") would otherwise write a history row nothing ever reads, so the
    # 60% outlier rule would have no median to compare against and the benchmark would come back empty.
    first = lines[0]
    item_key = ""
    if first.get("rfq_line_id"):
        rfq_line = (await session.execute(
            select(RFQLine).where(RFQLine.id == first["rfq_line_id"])
        )).scalar_one_or_none()
        if rfq_line is not None:
            item_key = (rfq_line.description or "")[:120]
    item_key = item_key or str(first.get("description") or offer.id)[:120]
    session.add(PriceHistory(
        tenant_id=tenant.id, item_key=item_key, supplier_id=supplier.id, rfq_id=rfq.id,
        unit_price=Decimal(str(first["unit_price"])), currency=currency,
        unit_price_base=numbers.money(Decimal(str(first["unit_price"])) * fx),
        observed_at=datetime.now(UTC),
    ))

    # The invitation said "sent" and now it has an answer; the RFQ said "sent" and now it has one
    # too. The state is the same fact whether the answer arrived by e-mail or over the phone.
    invitation = (await session.execute(
        select(RFQSupplier).where(RFQSupplier.rfq_id == rfq.id, RFQSupplier.supplier_id == supplier.id)
    )).scalar_one_or_none()
    if invitation is not None:
        invitation.status = "responded"
        invitation.responded_at = datetime.now(UTC)
        invitation.comm_status = "replied"
        invitation.reply_count = max(1, int(invitation.reply_count or 0))
    if rfq.status in {"draft", "sent"}:
        append_stage(rfq, "replied", created_by or "system")
    await session.flush()
    return offer


async def record_offer(
    session: AsyncSession,
    tenant: Tenant,
    rfq: RFQ,
    *,
    supplier: Supplier,
    quoted_lines: list[dict],
    currency: str | None = None,
    incoterm: str | None = None,
    payment_terms: str | None = None,
    lead_time_days: int | None = None,
    validity_days: int | None = None,
    moq: object = None,
    notes: str = "",
    tax_registration_no: str | None = None,
    commercial_registry_no: str | None = None,
    actor_id: str | None = None,
) -> Offer:
    """Record one offer the buyer received outside the platform, and move the RFQ with it.

    `quoted_lines` is a list of `{rfq_line_id, unit_price, quantity?, uom?, description?}`: one entry
    per RFQ line the supplier priced. A supplier who quoted only some of the lines is normal (the
    bearings house does not sell rebar), so a subset is accepted and the lines it did not quote stay
    empty in the comparison rather than being filled with somebody else's price.

    The tax registration and commercial register numbers are the ones an Egyptian buyer reads off
    the quote's letterhead. They identify *which* firm is quoting - the same name can be three
    traders in one industrial zone - so a number that contradicts the supplier's record is a refusal,
    not an overwrite, and a number the record was missing is captured on it.
    """
    if rfq.status not in OFFERABLE_STATUSES:
        raise Conflict(
            f"An RFQ in '{rfq.status}' cannot take a new offer.",
            code="rfq_not_offering",
            # Not "status": the problem+json body's `status` member is the HTTP status code, and a 409
            # that reads "status": "draft" is a refusal a client cannot parse.
            extra={"rfq_status": rfq.status, "allowed": list(OFFERABLE_STATUSES)},
        )

    invitation = (await session.execute(
        select(RFQSupplier).where(RFQSupplier.rfq_id == rfq.id, RFQSupplier.supplier_id == supplier.id)
    )).scalar_one_or_none()
    if invitation is None:
        # An offer belongs to an invitation. Without one there is no thread, no deadline and no
        # record that this supplier was ever asked, so the answer is "invite them first", not a row
        # that the comparison would show beside invitations that were actually sent.
        raise Conflict(
            f"{supplier.name} was not invited to {rfq.code}. Invite the supplier before recording their offer.",
            code="supplier_not_invited",
            extra={"rfq_id": rfq.id, "supplier_id": supplier.id},
        )
    if supplier.status == "blacklisted":
        raise Conflict(f"{supplier.name} is blacklisted and cannot be awarded, so their offer is not recorded.",
                       code="supplier_blacklisted", extra={"supplier_id": supplier.id})

    existing = (await session.execute(
        select(Offer).where(Offer.rfq_id == rfq.id, Offer.supplier_id == supplier.id,
                            Offer.status != "rejected")
    )).scalars().first()
    if existing is not None:
        # A second quote from the same supplier on the same RFQ is a negotiation round, not a new
        # offer: recording it as a parallel column would show the same supplier twice and rank both.
        raise Conflict(
            f"{supplier.name} already has an offer on {rfq.code}. Record a revision through negotiation.",
            code="offer_already_recorded",
            extra={"rfq_id": rfq.id, "supplier_id": supplier.id, "offer_id": existing.id},
        )

    # Stored as printed on the quote; compared as digits, because "214-583-901" and "214583901" are
    # the same registration.
    tax_no_raw = (tax_registration_no or "").strip() or None
    registry_no_raw = (commercial_registry_no or "").strip() or None
    tax_no = digits_only(tax_no_raw) or None
    registry_no = digits_only(registry_no_raw) or None
    if tax_no and supplier.vat_id and digits_only(supplier.vat_id) != tax_no:
        raise Conflict(
            f"The tax registration number on this quote belongs to another firm: {supplier.name} is "
            f"registered as {supplier.vat_id}.",
            code="tax_number_mismatch",
            extra={"supplier_id": supplier.id, "on_record": supplier.vat_id, "quoted": tax_no},
        )
    if registry_no and supplier.commercial_registry_no and \
            digits_only(supplier.commercial_registry_no) != registry_no:
        raise Conflict(
            f"The commercial register number on this quote belongs to another firm: {supplier.name} is "
            f"registered as {supplier.commercial_registry_no}.",
            code="commercial_registry_mismatch",
            extra={"supplier_id": supplier.id, "on_record": supplier.commercial_registry_no,
                   "quoted": registry_no},
        )

    rfq_lines = {line.id: line for line in (await session.execute(
        select(RFQLine).where(RFQLine.rfq_id == rfq.id).order_by(RFQLine.line_no)
    )).scalars().all()}
    if not rfq_lines:
        raise ValidationFailed("This RFQ has no lines to quote against.")

    prepared: list[dict] = []
    seen: set[str] = set()
    for index, entry in enumerate(quoted_lines or []):
        rfq_line_id = str((entry or {}).get("rfq_line_id") or "")
        rfq_line = rfq_lines.get(rfq_line_id)
        if rfq_line is None:
            raise ValidationFailed(f"Line {index + 1} does not belong to {rfq.code}.",
                                   code="rfq_line_not_on_rfq")
        if rfq_line_id in seen:
            raise ValidationFailed(f"Line {rfq_line.line_no} is quoted twice.",
                                   code="rfq_line_duplicate")
        seen.add(rfq_line_id)
        unit_price = _price(entry.get("unit_price"), field=f"unit_price (line {rfq_line.line_no})")
        raw_quantity = entry.get("quantity")
        quantity = numbers.parse_decimal(raw_quantity) if raw_quantity not in (None, "") else None
        quantity = quantity if quantity is not None else Decimal(str(rfq_line.quantity or 0))
        if quantity <= 0:
            raise ValidationFailed(f"quantity (line {rfq_line.line_no}) must be greater than zero.")
        prepared.append({
            "rfq_line_id": rfq_line.id,
            "description": str(entry.get("description") or rfq_line.description or ""),
            "quantity": quantity,
            "uom": numbers.normalize_uom(str(entry.get("uom") or rfq_line.uom or "pcs")),
            "unit_price": unit_price,
        })
    if not prepared:
        raise ValidationFailed("Record at least one priced line: an offer with no price is not an offer.")

    offer_currency = (currency or rfq.currency or "EGP").strip().upper()
    if len(offer_currency) != 3 or not offer_currency.isalpha():
        raise ValidationFailed("currency must be a three-letter ISO code.")
    offer_incoterm = (incoterm or rfq.incoterm or "DAP").strip().upper()[:12]
    offer_terms = (payment_terms or rfq.payment_terms or "")[:120]
    if lead_time_days is not None and not 0 <= int(lead_time_days) <= MAX_LEAD_TIME_DAYS:
        raise ValidationFailed(f"lead_time_days must be between 0 and {MAX_LEAD_TIME_DAYS}.")
    if validity_days is not None and not 1 <= int(validity_days) <= MAX_VALIDITY_DAYS:
        raise ValidationFailed(f"validity_days must be between 1 and {MAX_VALIDITY_DAYS}.")

    # The price-plausibility rule a parsed reply goes through (`services/extraction.py:validate_fields`):
    # a unit price more than 60% away from the observed median for that RFQ line is an outlier, and an
    # outlier is not silently comparable. Without this a per-kilogram figure typed into the per-tonne
    # box landed as the best-value column and the buyer could award on it.
    from app.services.extraction import price_context_for

    outliers: list[int] = []
    for row in prepared:
        rfq_line = rfq_lines[row["rfq_line_id"]]
        context = await price_context_for(session, tenant.id, [rfq_line])
        median = context.get("median")
        if median and median > 0 and row["unit_price"]:
            if abs(float(row["unit_price"]) - median) / median > 0.6:
                outliers.append(rfq_line.line_no)
    if outliers:
        notes = (notes + f" | PRICE_OUTLIER on line(s) {', '.join(str(no) for no in outliers)}"
                 )[:2000]

    offer = await write_offer(
        session, tenant, rfq=rfq, supplier=supplier, lines=prepared,
        currency=offer_currency, incoterm=offer_incoterm, payment_terms=offer_terms,
        lead_time_days=int(lead_time_days) if lead_time_days is not None else None,
        validity_date=(datetime.now(UTC) + timedelta(days=int(validity_days))) if validity_days else None,
        moq=numbers.parse_decimal(moq) if moq not in (None, "") else None,
        # A person read the quote and typed these numbers: that is what the verification drawer does
        # to a parsed offer, so the offer it produces is verified, not "received".
        status="verified", confidence=Decimal("1"), is_low_confidence=bool(outliers),
        notes=notes, created_by=actor_id,
    )

    # Numbers the supplier's record was missing are captured from the quote, once, with the offer
    # that carried them. A number that was already on record had to match (above) to get here.
    if tax_no_raw and not supplier.vat_id:
        supplier.vat_id = tax_no_raw
    if registry_no_raw and not supplier.commercial_registry_no:
        supplier.commercial_registry_no = registry_no_raw
    await session.flush()
    log.info("offer %s recorded by hand on %s for supplier %s", offer.id, rfq.code, supplier.id)
    return offer
