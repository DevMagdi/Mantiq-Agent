"""The seeded story has to hold together in every direction, not just the one that was reported.

The demo's open RFQ was seeded with three invitations marked answered and no offer behind any of
them, so the comparison screen - the main flow - opened empty. Fixing that exposed the same defect
in three other shapes, all of them present in the seed: invitations that say nobody answered while
the offer sits in the next table, a stage history that skips the reply, a closed RFQ holding a
"selected" offer with no approval and no purchase order (which `services/analytics.py:_award_offer`
reads as realised savings), and a timeline in which the RFQ was sent *after* it was answered.

So these tests read the seeded tenant the way a reviewer with a SQL prompt does: every row that
asserts something about another row is checked against that row, and the dates are checked for order.
A screen is a view of these rows, and a client reads the screens.

The seeded RFQs are the ones the fixture created when it seeded; other tests in this suite create
RFQs of their own as they run, so the queries below are scoped to the seeded ones by their titles
rather than to "every RFQ".
"""
from __future__ import annotations

import re
from decimal import Decimal

from sqlalchemy import select

from app.db.models.entities import (
    RFQ,
    Approval,
    Offer,
    OfferLine,
    PurchaseOrder,
    RFQLine,
    RFQSupplier,
    Supplier,
)

#: Statuses the board treats as still in play - the ones a demo actually opens.
IN_FLIGHT = {"draft", "sent", "replied", "negotiating"}

#: The demo dataset's own RFQs. The seeder creates them first in a freshly seeded tenant, so their
#: codes are the first three the tenant ever issues. Other tests in this suite create RFQs of their
#: own as the run goes on and get later codes; a query for "every RFQ" would hold their half-finished
#: ones to the demo's standard.
#:
#: Keyed on codes rather than titles on purpose: this test has to fail on the commit *before* the
#: seed was fixed, and a title that only exists after the fix would make it fail for the wrong reason.
DEMO_RFQ_CODES = {"RFQ-2026-00001", "RFQ-2026-00002", "RFQ-2026-00003"}
DEMO_OPEN_CODE = "RFQ-2026-00003"


async def _seeded_rfqs(db) -> list[RFQ]:
    return [rfq for rfq in (await db.execute(select(RFQ).order_by(RFQ.code))).scalars().all()
            if rfq.code in DEMO_RFQ_CODES]


async def _seeded_invitations(db) -> list[RFQSupplier]:
    seeded_ids = {rfq.id for rfq in await _seeded_rfqs(db)}
    return [invitation for invitation in (await db.execute(select(RFQSupplier))).scalars().all()
            if invitation.rfq_id in seeded_ids]


async def _seeded_offers(db) -> list[Offer]:
    seeded_ids = {rfq.id for rfq in await _seeded_rfqs(db)}
    return [offer for offer in (await db.execute(select(Offer))).scalars().all()
            if offer.rfq_id in seeded_ids]


# --------------------------------------------------------------------------------------------
# 1. Invitation <-> offer, both directions, including the channel fields the screens read.
# --------------------------------------------------------------------------------------------
async def test_an_invitation_marked_replied_has_an_offer(db) -> None:
    invitations = await _seeded_invitations(db)
    offers = {(offer.rfq_id, offer.supplier_id) for offer in await _seeded_offers(db)}

    responded = [invitation for invitation in invitations if invitation.status == "responded"]
    assert responded, "the demo needs at least one supplier that answered"

    unanswered = [(invitation.rfq_id, invitation.supplier_id) for invitation in responded
                  if (invitation.rfq_id, invitation.supplier_id) not in offers]
    assert unanswered == [], "these invitations say the supplier answered but hold no offer"


async def test_an_invitation_whose_offer_is_in_says_it_answered(db) -> None:
    """The mirror of the reported defect: the offer exists, so the invitation cannot still read "sent"."""
    offers = {(offer.rfq_id, offer.supplier_id) for offer in await _seeded_offers(db)}
    silent = [(invitation.rfq_id, invitation.supplier_id, invitation.status)
              for invitation in await _seeded_invitations(db)
              if (invitation.rfq_id, invitation.supplier_id) in offers
              and invitation.status != "responded"]
    assert silent == [], "these invitations hold an offer but do not say the supplier answered"


async def test_a_supplier_who_answered_reads_as_answered_on_the_channel(db) -> None:
    """`comm_status` and `reply_count` are derived from the reply, so an offer without them is a
    channels panel that tells a buyer nobody has answered a supplier whose price is on screen."""
    offers = {(offer.rfq_id, offer.supplier_id) for offer in await _seeded_offers(db)}
    stale = [(invitation.rfq_id, invitation.supplier_id, invitation.comm_status, invitation.reply_count)
             for invitation in await _seeded_invitations(db)
             if (invitation.rfq_id, invitation.supplier_id) in offers
             and (invitation.comm_status != "replied" or not invitation.reply_count)]
    assert stale == [], "these invitations hold an offer but their channel status says nobody replied"


async def test_an_invitation_without_an_offer_says_nobody_answered(db) -> None:
    offers = {(offer.rfq_id, offer.supplier_id) for offer in await _seeded_offers(db)}
    claimed = [(invitation.rfq_id, invitation.supplier_id, invitation.comm_status)
               for invitation in await _seeded_invitations(db)
               if (invitation.rfq_id, invitation.supplier_id) not in offers
               and (invitation.status == "responded" or invitation.comm_status == "replied"
                    or invitation.reply_count)]
    assert claimed == [], "these invitations claim a reply and hold no offer"


async def test_every_seeded_offer_belongs_to_an_invitation(db) -> None:
    invitations = {(invitation.rfq_id, invitation.supplier_id) for invitation in await _seeded_invitations(db)}
    orphans = [(offer.rfq_id, offer.supplier_id) for offer in await _seeded_offers(db)
               if (offer.rfq_id, offer.supplier_id) not in invitations]
    assert orphans == [], "these offers name a supplier who was never invited to that RFQ"


# --------------------------------------------------------------------------------------------
# 2. Every offer is a real quote: lines that belong to the RFQ, and a subtotal that adds up.
# --------------------------------------------------------------------------------------------
async def test_every_seeded_offer_has_lines_and_a_total_that_adds_up(db) -> None:
    rfq_lines = {line.id: line for line in (await db.execute(select(RFQLine))).scalars().all()}
    offers = await _seeded_offers(db)
    assert offers

    for offer in offers:
        lines = list((await db.execute(
            select(OfferLine).where(OfferLine.offer_id == offer.id)
        )).scalars().all())
        assert lines, f"offer {offer.id} has no lines, so the matrix shows a price with no source"
        assert all(line.rfq_line_id in rfq_lines for line in lines), \
            f"offer {offer.id} prices a line that is not on any RFQ"
        assert all(rfq_lines[line.rfq_line_id].rfq_id == offer.rfq_id for line in lines), \
            f"offer {offer.id} prices another RFQ's line"
        assert all(Decimal(str(line.unit_price)) > 0 for line in lines), \
            f"offer {offer.id} carries a line with no price"
        summed = sum((Decimal(str(line.line_total)) for line in lines), Decimal("0"))
        assert Decimal(str(offer.subtotal)) == summed, \
            f"offer {offer.id} subtotal {offer.subtotal} is not the sum of its lines {summed}"
        assert Decimal(str(offer.tco_total or 0)) > 0, f"offer {offer.id} has no TCO to rank"


# --------------------------------------------------------------------------------------------
# 3. The RFQ's own status and stage history agree with the offers it holds.
# --------------------------------------------------------------------------------------------
async def test_a_seeded_rfq_status_agrees_with_its_offers(db) -> None:
    for rfq in await _seeded_rfqs(db):
        offers = list((await db.execute(select(Offer).where(Offer.rfq_id == rfq.id))).scalars().all())
        stages = [row.get("stage") for row in (rfq.stage_history or [])]
        assert stages, f"{rfq.code} has no stage history"
        assert stages[0] == "draft" and stages[-1] == rfq.status, \
            f"{rfq.code} reads '{rfq.status}' but its history ends at '{stages[-1]}'"
        if offers:
            assert rfq.status not in {"draft", "sent"}, \
                f"{rfq.code} holds {len(offers)} offer(s) and still reads '{rfq.status}'"
            assert "replied" in stages, f"{rfq.code} has offers but its history is {stages}"
        if rfq.status in {"replied", "negotiating", "closed"}:
            assert rfq.sent_at is not None, f"{rfq.code} reads '{rfq.status}' with no send recorded"
        if rfq.status == "closed":
            assert rfq.closed_at is not None, f"{rfq.code} is closed with no closed_at"


async def test_a_seeded_rfq_has_at_least_one_open_comparison(db) -> None:
    in_flight = [rfq for rfq in await _seeded_rfqs(db) if rfq.status in IN_FLIGHT]
    assert in_flight, "the demo needs an RFQ in flight"
    for rfq in in_flight:
        offers = list((await db.execute(select(Offer).where(Offer.rfq_id == rfq.id))).scalars().all())
        assert len(offers) >= 2, f"{rfq.code} is open for comparison with {len(offers)} offer(s)"


# --------------------------------------------------------------------------------------------
# 4. Time runs forwards: send, then reply, then offer, then decision, then order.
# --------------------------------------------------------------------------------------------
async def test_the_seeded_timeline_runs_forwards(db) -> None:
    for rfq in await _seeded_rfqs(db):
        stages = {row.get("stage"): row.get("at") for row in (rfq.stage_history or [])}
        stamps = [row.get("at") for row in (rfq.stage_history or [])]
        assert stamps == sorted(stamps), f"{rfq.code} stage history is not in order: {stamps}"
        assert rfq.sent_at is not None
        assert stages["sent"] >= rfq.sent_at.isoformat(), \
            f"{rfq.code} records the sent stage before sent_at"
        if rfq.closed_at is not None:
            assert rfq.closed_at >= rfq.sent_at, f"{rfq.code} is closed before it was sent"

        invitations = list((await db.execute(
            select(RFQSupplier).where(RFQSupplier.rfq_id == rfq.id)
        )).scalars().all())
        offers = list((await db.execute(select(Offer).where(Offer.rfq_id == rfq.id))).scalars().all())
        for invitation in invitations:
            assert invitation.sent_at is not None
            assert invitation.sent_at >= rfq.created_at, \
                f"{rfq.code}: invitation sent before the RFQ existed"
            if invitation.status == "responded":
                assert invitation.responded_at is not None
                assert invitation.responded_at > invitation.sent_at, \
                    f"{rfq.code}: the reply is stamped before the invitation went out"
                assert invitation.responded_at >= rfq.sent_at
                assert stages["replied"] >= invitation.responded_at.isoformat(), \
                    f"{rfq.code}: the replied stage is before the reply"
        for offer in offers:
            assert offer.created_at > rfq.sent_at, f"{rfq.code}: an offer predates the RFQ's send"
            if rfq.closed_at is not None:
                assert offer.created_at < rfq.closed_at, \
                    f"{rfq.code}: an offer arrived after the RFQ was closed"

        for approval in (await db.execute(
            select(Approval).where(Approval.rfq_id == rfq.id)
        )).scalars().all():
            if approval.status in {"queued", "pending"}:
                # A step behind the one that is waiting has not been decided, and says so.
                assert approval.decided_at is None, (
                    f"{rfq.code}: an undecided step carries a decision")
                continue
            assert approval.decided_at is not None, (
                f"{rfq.code}: step {approval.step_no} is {approval.status} with no decision")
            assert approval.decided_at >= rfq.sent_at, \
                f"{rfq.code}: an approval was decided before the RFQ went out"
            if rfq.closed_at is not None:
                assert approval.decided_at <= rfq.closed_at, \
                    f"{rfq.code}: an approval was decided after the RFQ closed"

        # Only the order the seed itself issued, named by the award it came from: other tests in this
        # suite create purchase orders on the demo tenant's RFQs too, and they are not seeded data.
        selected = [offer for offer in offers if offer.status == "selected"]
        for order in (await db.execute(
            select(PurchaseOrder).where(PurchaseOrder.offer_id.in_([offer.id for offer in selected]))
        )).scalars().all():
            approving = (await db.execute(
                select(Approval).where(Approval.id == order.award_approval_id)
            )).scalar_one_or_none()
            assert approving is not None, f"{order.code} names no approval that authorised it"
            assert order.created_at >= approving.decided_at, \
                f"{order.code} was issued before the decision that authorised it"
            if order.promised_at is not None:
                assert order.promised_at >= order.created_at, \
                    f"{order.code} promises delivery before it was issued"


# --------------------------------------------------------------------------------------------
# 5. "selected" is an award, and an award is an approval plus an order - or a stated reason.
# --------------------------------------------------------------------------------------------
async def test_a_selected_offer_is_an_award_with_a_purchase_order(db) -> None:
    """`selected` is written by `services/approval.py:finalize_award` and nowhere else, and that
    function always issues a purchase order against an approved award. A seeded "selected" offer with
    no order behind it is read by `services/analytics.py:_award_offer` as realised savings, so the
    dashboard reported money saved on a purchase nobody made."""
    for rfq in await _seeded_rfqs(db):
        offers = list((await db.execute(select(Offer).where(Offer.rfq_id == rfq.id))).scalars().all())
        selected = [offer for offer in offers if offer.status == "selected"]
        assert len(selected) <= 1, f"{rfq.code} awards {len(selected)} offers"
        for offer in selected:
            orders = list((await db.execute(
                select(PurchaseOrder).where(PurchaseOrder.rfq_id == offer.rfq_id,
                                            PurchaseOrder.offer_id == offer.id)
            )).scalars().all())
            assert orders, f"offer {offer.id} is 'selected' with no purchase order behind it"
            approvals = list((await db.execute(
                select(Approval).where(Approval.rfq_id == offer.rfq_id, Approval.offer_id == offer.id,
                                       Approval.status == "approved")
            )).scalars().all())
            assert approvals, f"offer {offer.id} is 'selected' with no approved award behind it"
        if offers and not selected and rfq.status == "closed":
            assert "بدون ترسية" in (rfq.notes or "") or "without award" in (rfq.notes or "").lower(), \
                f"{rfq.code} is closed with offers, no award and no stated reason"


# --------------------------------------------------------------------------------------------
# 6. The screens the demo opens: the comparison endpoint and the suppliers' master data.
# --------------------------------------------------------------------------------------------
async def test_the_comparison_endpoint_ranks_the_seeded_offers(client, buyer, manager, db) -> None:
    rfq = next(rfq for rfq in await _seeded_rfqs(db)
               if rfq.code == DEMO_OPEN_CODE and rfq.status in IN_FLIGHT)

    response = await client.get(f"/api/v1/rfqs/{rfq.id}/comparison", headers=manager["headers"])

    assert response.status_code == 200, response.text
    body = response.json()
    assert len(body["columns"]) >= 2
    assert all(Decimal(column["tco_total"]) > 0 for column in body["columns"]), \
        "a column with no TCO is a comparison the buyer cannot act on"
    assert [column["rank"] for column in body["columns"]] == sorted(
        column["rank"] for column in body["columns"]), "the matrix must rank what it shows"
    assert body["ranking"], "the matrix must rank the offers it shows"
    assert body["rows"], "the matrix must carry the RFQ's lines"
    assert body["rows"][0]["cells"], "a row with no cells is a comparison of nothing"


async def test_the_seeded_suppliers_read_like_an_egyptian_market(db) -> None:
    """Master data a client recognises: a firm per category, a governorate and industrial zone, a
    phone in the prefixes this market uses, a nine-digit tax registration, a commercial register with
    its office, and a label saying the whole thing is invented."""
    suppliers = list((await db.execute(select(Supplier))).scalars().all())
    assert suppliers, "the demo tenant has no suppliers"
    # Only the seeded rows: other tests in this suite add suppliers to the same tenant as they run.
    egyptian = [supplier for supplier in suppliers if supplier.country == "EG"
                and any((flag or {}).get("type") == "demo_data" for flag in (supplier.flags or []))]
    assert len(egyptian) >= 12, f"only {len(egyptian)} Egyptian suppliers to run a market with"

    for supplier in egyptian:
        assert supplier.vat_id and re.fullmatch(r"\d{3}-\d{3}-\d{3}", supplier.vat_id), \
            f"{supplier.name} has no nine-digit tax registration number: {supplier.vat_id!r}"
        registry = getattr(supplier, "commercial_registry_no", None)
        assert registry and re.fullmatch(r"\d{6,8}", registry), \
            f"{supplier.name} has no commercial register number: {registry!r}"
        assert getattr(supplier, "commercial_registry_office", None) and \
            getattr(supplier, "commercial_registry_office_ar", None), \
            f"{supplier.name} does not say which office issued its commercial register"
        assert supplier.city_ar and supplier.address, f"{supplier.name} has no Arabic address"
        assert any(zone in (supplier.address or "") for zone in
                   ("المنطقة الصناعية", "شارع", "مدينة")), \
            f"{supplier.name} has no street or zone in its address: {supplier.address!r}"
        assert supplier.flags and any(flag.get("type") == "demo_data" for flag in supplier.flags), \
            f"{supplier.name} is invented data with nothing on it saying so"
        assert "بيانات تجريبية" in (supplier.notes or ""), \
            f"{supplier.name} has no demo label a client can read"

    names = [supplier.name for supplier in egyptian]
    assert len(names) == len(set(names)), "two seeded suppliers share a name"

    # The phone number lives on the (encrypted) contact row, so the format is checked on the dataset
    # that produced it: an Egyptian landline is +20 <area> <number> and a mobile is +20 1[0125] ...
    from app.services.catalog_data import DEMO_SUPPLIERS

    for definition in DEMO_SUPPLIERS:
        if definition["country"] != "EG":
            continue
        phone = definition["phone"]
        assert re.match(r"^\+20 (2|3|4\d|5\d|6\d) ", phone) or re.match(r"^\+20 1[0125] ", phone), \
            f"{definition['name']} has a phone that is not an Egyptian number: {phone!r}"
        assert definition["email"].endswith(".example.com"), \
            f"{definition['name']} has an address that could belong to a real firm"
        assert definition["city_ar"], f"{definition['name']} has no Arabic city"


async def test_the_seeded_prices_are_this_market_and_not_round_numbers(db) -> None:
    """A quote that reads 20,000 for a tonne of rebar is a number from an old sheet: the market this
    tenant buys in trades rebar near 40,000 EGP a tonne. Round numbers everywhere read as generated
    data, which is what the demo is trying not to look like."""
    rfq = next(rfq for rfq in await _seeded_rfqs(db) if rfq.code == DEMO_OPEN_CODE)
    steel_line = next(line for line in (await db.execute(
        select(RFQLine).where(RFQLine.rfq_id == rfq.id))).scalars().all()
        if line.taxonomy_code == "30102400")
    steel_offers = []
    for offer in (await db.execute(select(Offer).where(Offer.rfq_id == rfq.id))).scalars().all():
        line = (await db.execute(
            select(OfferLine).where(OfferLine.offer_id == offer.id,
                                    OfferLine.rfq_line_id == steel_line.id)
        )).scalar_one_or_none()
        if line is not None:
            steel_offers.append(Decimal(str(line.unit_price)))
    assert steel_offers, "no offer prices the rebar line"
    for price in steel_offers:
        assert Decimal("30000") < price < Decimal("60000"), \
            f"rebar at {price} EGP a tonne is not this market"
        assert price % 500 != 0, f"rebar at a round {price} EGP a tonne reads as generated data"
