"""Every invitation the demo marks answered has an offer behind it.

The open RFQ is the demo's main flow: the buyer opens it, compares offers, recommends, and starts the
approval chain. It was seeded with three invitations marked `responded` and no offer rows, so the
comparison screen opened empty and every step after it was unreachable. The screenshots were fine and
the flow was not.

These tests read the seeded tenant the way the screens do: an invitation that says a supplier answered
must have that supplier's offer, the in-flight RFQ must produce a comparable matrix, and the comparison
endpoint must return ranked columns with a real total.

The seeded RFQs are the ones the fixture created days ago; other tests in this suite create RFQs of
their own as they run, so the queries below are scoped to the seeded ones rather than to "every RFQ".
"""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

from app.db.models.entities import RFQ, Offer, OfferLine, RFQSupplier

#: Statuses the board treats as still in play - the ones a demo actually opens.
IN_FLIGHT = {"draft", "sent", "replied", "negotiating"}

#: The demo dataset's own RFQs, by the titles the seeder gives them. Other tests in this suite create
#: RFQs of their own as the run goes on, and a query for "every RFQ" would hold their half-finished
#: ones to the demo's standard.
DEMO_TITLES = {
    "Q3 raw material replenishment",
    "Hydraulic & gear oil - Alexandria plant",
    "Q4 steel + bearings - Sadat plant",
}
DEMO_OPEN_TITLE = "Q4 steel + bearings - Sadat plant"


async def _seeded_rfqs(db) -> list[RFQ]:
    return [rfq for rfq in (await db.execute(select(RFQ))).scalars().all()
            if rfq.title in DEMO_TITLES]


async def test_no_invitation_claims_a_reply_without_an_offer(db) -> None:
    seeded_ids = {rfq.id for rfq in await _seeded_rfqs(db)}
    invitations = [inv for inv in (await db.execute(select(RFQSupplier))).scalars().all()
                   if inv.rfq_id in seeded_ids]
    offers = {(offer.rfq_id, offer.supplier_id) for offer in
              (await db.execute(select(Offer))).scalars().all()}

    responded = [invitation for invitation in invitations if invitation.status == "responded"]
    assert responded, "the demo needs at least one supplier that answered"

    unanswered = [(inv.rfq_id, inv.supplier_id) for inv in responded
                  if (inv.rfq_id, inv.supplier_id) not in offers]
    assert unanswered == [], "these invitations say the supplier answered but hold no offer"


async def test_every_seeded_offer_carries_lines_and_a_total(db) -> None:
    seeded_ids = {rfq.id for rfq in await _seeded_rfqs(db)}
    offers = [offer for offer in (await db.execute(select(Offer))).scalars().all()
              if offer.rfq_id in seeded_ids]
    assert offers

    for offer in offers:
        lines = list((await db.execute(
            select(OfferLine).where(OfferLine.offer_id == offer.id)
        )).scalars().all())
        assert lines, f"offer {offer.id} has no lines, so the matrix shows a price with no source"
        assert Decimal(str(offer.subtotal or 0)) > 0


async def test_the_seeded_open_rfq_has_enough_offers_to_compare(db) -> None:
    in_flight = [rfq for rfq in await _seeded_rfqs(db)
                 if rfq.title == DEMO_OPEN_TITLE and rfq.status in IN_FLIGHT]
    assert in_flight, "the demo needs an RFQ in flight"

    for rfq in in_flight:
        offers = list((await db.execute(
            select(Offer).where(Offer.rfq_id == rfq.id)
        )).scalars().all())
        assert len(offers) >= 2, f"{rfq.code} is open for comparison with {len(offers)} offer(s)"


async def test_the_comparison_endpoint_ranks_the_seeded_offers(client, buyer, db) -> None:
    rfq = next(rfq for rfq in await _seeded_rfqs(db)
               if rfq.title == DEMO_OPEN_TITLE and rfq.status in IN_FLIGHT)

    response = await client.get(f"/api/v1/rfqs/{rfq.id}/comparison", headers=buyer["headers"])

    assert response.status_code == 200, response.text
    body = response.json()
    assert len(body["columns"]) >= 2
    assert all(Decimal(column["tco_total"]) > 0 for column in body["columns"]), \
        "a column with no TCO is a comparison the buyer cannot act on"
    assert body["ranking"], "the matrix must rank the offers it shows"
    assert body["rows"], "the matrix must carry the RFQ's lines"


async def test_the_open_rfq_says_replied_once_its_offers_are_in(db) -> None:
    """The RFQ's own status has to agree with its invitations: a board card reading "sent" beside
    three received offers is the same falsehood one level up."""
    rfq = next(rfq for rfq in await _seeded_rfqs(db) if rfq.title == DEMO_OPEN_TITLE)

    assert rfq.status == "replied"
