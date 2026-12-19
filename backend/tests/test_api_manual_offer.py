"""Recording an offer a buyer already has: the quote that came by phone, or into a mailbox nobody reads.

The parsing pipeline turns a supplier's reply into an offer. A buyer who rings a supplier has the same
facts and no message, and until this route existed the only way into the comparison was to hand-build
rows. These tests drive the API the way the drawer does, and hold it to the rules the parsed path
enforces: an offer needs a price, it belongs to an invitation on this RFQ, one supplier answers once,
and the invitation and the RFQ move to the state the answer implies.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from tenant_db import bound_session

from app.db.models.entities import (
    RFQ,
    AuditLog,
    Offer,
    OfferLine,
    RFQLine,
    RFQSupplier,
)
from app.services.suppliers import create_supplier
from tests.conftest import unique


async def _dispatched_rfq(client, manager, requester, buyer, *, title: str,
                          supplier_ids: list[str] | None = None) -> dict:
    """A requisition turned into an RFQ, sent to two suppliers: the state a buyer records against."""
    pr = await client.post("/api/v1/intake/text", headers=requester["headers"],
                           json={"text": "Need 30 t rebar 16mm B420D, target 20500 EGP per ton.",
                                 "title": title})
    assert pr.status_code in {200, 201}, pr.text
    pr_id = pr.json()["id"]
    detail = (await client.get(f"/api/v1/requests/{pr_id}", headers=requester["headers"])).json()
    for question in detail.get("clarifications", []):
        if question["status"] == "open":
            await client.post(f"/api/v1/requests/{pr_id}/clarifications/{question['id']}/answer",
                              headers=requester["headers"], json={"answer": "ASTM A615 grade 60"})
    assert (await client.post(f"/api/v1/requests/{pr_id}/submit",
                              headers=requester["headers"])).status_code in {200, 201}

    if supplier_ids is None:
        suppliers = (await client.get("/api/v1/suppliers", headers=manager["headers"],
                                      params={"page_size": 3})).json()["items"]
        supplier_ids = [row["id"] for row in suppliers[:2]]
    else:
        suppliers = [{"id": supplier_id} for supplier_id in supplier_ids]
    created = await client.post("/api/v1/rfqs", headers=manager["headers"], json={
        "pr_id": pr_id, "supplier_ids": supplier_ids,
        "deadline_days": 7, "title": title,
    })
    assert created.status_code == 201, created.text
    rfq = created.json()
    dispatched = await client.post(f"/api/v1/rfqs/{rfq['id']}/dispatch", headers=manager["headers"], json={})
    assert dispatched.status_code in {200, 201}, dispatched.text
    detail = (await client.get(f"/api/v1/rfqs/{rfq['id']}", headers=manager["headers"])).json()
    assert detail["status"] == "sent", detail
    return {"rfq": rfq, "detail": detail, "suppliers": suppliers[:2], "pr_id": pr_id}


def _line_id(detail: dict) -> str:
    return detail["lines"][0]["id"]


async def test_a_recorded_offer_lands_in_the_comparison(client, requester, buyer, db, manager) -> None:
    scene = await _dispatched_rfq(client, manager, requester, buyer, title=f"Phone quote {unique('rfq')}")
    rfq_id = scene["rfq"]["id"]
    supplier_id = scene["suppliers"][0]["id"]

    response = await client.post(f"/api/v1/rfqs/{rfq_id}/offers", headers=manager["headers"], json={
        "supplier_id": supplier_id,
        "lines": [{"rfq_line_id": _line_id(scene["detail"]), "unit_price": "20350"}],
        "lead_time_days": 12,
        "validity_days": 14,
        "notes": "Rang Mahmoud at the supplier; quote confirmed on the phone.",
    })

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["status"] == "verified", "a person read these numbers; the offer is verified, not pending"
    assert Decimal(body["subtotal"]) == Decimal("20350") * Decimal(scene["detail"]["lines"][0]["quantity"])
    assert body["rfq_status"] == "replied"
    assert body["invitation_status"] == "responded"

    offer = (await db.execute(select(Offer).where(Offer.id == body["id"]))).scalar_one()
    assert offer.rfq_id == rfq_id
    assert offer.supplier_id == supplier_id
    assert offer.extraction_id is None, "a hand-recorded offer has no source text to point at"
    assert Decimal(str(offer.subtotal)) > 0
    lines = list((await db.execute(select(OfferLine).where(OfferLine.offer_id == offer.id))).scalars().all())
    assert len(lines) == 1
    assert Decimal(str(lines[0].unit_price)) == Decimal("20350")

    invitation = (await db.execute(
        select(RFQSupplier).where(RFQSupplier.rfq_id == rfq_id, RFQSupplier.supplier_id == supplier_id)
    )).scalar_one()
    assert invitation.status == "responded"
    assert invitation.responded_at is not None
    rfq = (await db.execute(select(RFQ).where(RFQ.id == rfq_id))).scalar_one()
    assert rfq.status == "replied"
    assert [row["stage"] for row in rfq.stage_history][-1] == "replied"

    matrix = await client.get(f"/api/v1/rfqs/{rfq_id}/comparison", headers=manager["headers"])
    assert matrix.status_code == 200, matrix.text
    columns = matrix.json()["columns"]
    assert [column["offer_id"] for column in columns] == [offer.id]
    assert Decimal(columns[0]["tco_total"]) > Decimal("0"), "a column with no TCO cannot be compared"
    assert columns[0]["rank"] == 1


async def test_the_offer_is_in_the_audit_trail(client, requester, buyer, db, manager) -> None:
    scene = await _dispatched_rfq(client, manager, requester, buyer, title=f"Audited quote {unique('rfq')}")
    response = await client.post(f"/api/v1/rfqs/{scene['rfq']['id']}/offers", headers=manager["headers"],
                                 json={"supplier_id": scene["suppliers"][0]["id"],
                                       "lines": [{"rfq_line_id": _line_id(scene["detail"]),
                                                  "unit_price": "20100"}]})
    assert response.status_code == 201, response.text

    rows = list((await db.execute(
        select(AuditLog).where(AuditLog.action == "offer.recorded", AuditLog.entity_id == response.json()["id"])
    )).scalars().all())
    assert rows, "recording an offer by hand is a change to the commercial record and must be audited"


async def test_the_rfq_defaults_fill_in_what_the_buyer_did_not_type(client, requester, buyer, db, manager) -> None:
    scene = await _dispatched_rfq(client, manager, requester, buyer, title=f"Defaults {unique('rfq')}")
    detail = scene["detail"]
    response = await client.post(f"/api/v1/rfqs/{scene['rfq']['id']}/offers", headers=manager["headers"],
                                 json={"supplier_id": scene["suppliers"][1]["id"],
                                       "lines": [{"rfq_line_id": _line_id(detail), "unit_price": "20900"}]})
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["currency"] == detail["currency"]
    assert body["incoterm"] == detail["incoterm"]
    assert body["payment_terms"] == detail["payment_terms"]
    assert body["lead_time_days"] is None, "a lead time nobody quoted is not invented"


async def test_an_offer_without_a_price_is_refused(client, requester, buyer, manager) -> None:
    scene = await _dispatched_rfq(client, manager, requester, buyer, title=f"No price {unique('rfq')}")
    supplier_id = scene["suppliers"][0]["id"]
    line_id = _line_id(scene["detail"])

    for price in ("0", "-5", "free"):
        response = await client.post(f"/api/v1/rfqs/{scene['rfq']['id']}/offers", headers=manager["headers"],
                                     json={"supplier_id": supplier_id,
                                           "lines": [{"rfq_line_id": line_id, "unit_price": price}]})
        assert response.status_code == 422, f"{price!r} was accepted as a price: {response.text}"

    empty = await client.post(f"/api/v1/rfqs/{scene['rfq']['id']}/offers", headers=manager["headers"],
                              json={"supplier_id": supplier_id, "lines": []})
    assert empty.status_code == 422, "an offer with no priced line is not an offer"


async def test_a_line_from_another_rfq_is_refused(client, requester, buyer, manager) -> None:
    first = await _dispatched_rfq(client, manager, requester, buyer, title=f"Line owner {unique('rfq')}")
    second = await _dispatched_rfq(client, manager, requester, buyer, title=f"Line stranger {unique('rfq')}")

    response = await client.post(f"/api/v1/rfqs/{second['rfq']['id']}/offers", headers=manager["headers"],
                                 json={"supplier_id": second["suppliers"][0]["id"],
                                       "lines": [{"rfq_line_id": _line_id(first["detail"]),
                                                  "unit_price": "20000"}]})
    assert response.status_code == 422, response.text
    assert "belong" in response.text.lower() or "rfq_line" in response.text.lower()


async def test_a_supplier_who_was_not_invited_cannot_be_recorded(client, requester, buyer, manager) -> None:
    scene = await _dispatched_rfq(client, manager, requester, buyer, title=f"Uninvited {unique('rfq')}")
    strangers = (await client.get("/api/v1/suppliers", headers=manager["headers"],
                                  params={"page_size": 100})).json()["items"]
    invited = {row["id"] for row in scene["suppliers"]}
    outsider = next(row["id"] for row in strangers if row["id"] not in invited)

    response = await client.post(f"/api/v1/rfqs/{scene['rfq']['id']}/offers", headers=manager["headers"],
                                 json={"supplier_id": outsider,
                                       "lines": [{"rfq_line_id": _line_id(scene["detail"]),
                                                  "unit_price": "20000"}]})
    assert response.status_code == 409, response.text
    assert "invited" in response.text.lower()


async def test_one_supplier_answers_once(client, requester, buyer, manager) -> None:
    scene = await _dispatched_rfq(client, manager, requester, buyer, title=f"Twice {unique('rfq')}")
    payload = {"supplier_id": scene["suppliers"][0]["id"],
               "lines": [{"rfq_line_id": _line_id(scene["detail"]), "unit_price": "20000"}]}
    first = await client.post(f"/api/v1/rfqs/{scene['rfq']['id']}/offers", headers=manager["headers"],
                              json=payload)
    assert first.status_code == 201, first.text

    second = await client.post(f"/api/v1/rfqs/{scene['rfq']['id']}/offers", headers=manager["headers"],
                               json=payload)
    assert second.status_code == 409, second.text
    assert "already has an offer" in second.text.lower()


async def test_a_closed_rfq_takes_no_new_offer(client, requester, buyer, manager) -> None:
    scene = await _dispatched_rfq(client, manager, requester, buyer, title=f"Closed {unique('rfq')}")
    closed = await client.post(f"/api/v1/rfqs/{scene['rfq']['id']}/close", headers=manager["headers"])
    assert closed.status_code == 200, closed.text

    response = await client.post(f"/api/v1/rfqs/{scene['rfq']['id']}/offers", headers=manager["headers"],
                                 json={"supplier_id": scene["suppliers"][0]["id"],
                                       "lines": [{"rfq_line_id": _line_id(scene["detail"]),
                                                  "unit_price": "20000"}]})
    assert response.status_code == 409, response.text


async def test_recording_an_offer_needs_the_verification_authority(client, requester, buyer,
                                                                  manager) -> None:
    scene = await _dispatched_rfq(client, manager, requester, buyer, title=f"Authority {unique('rfq')}")
    response = await client.post(f"/api/v1/rfqs/{scene['rfq']['id']}/offers", headers=requester["headers"],
                                 json={"supplier_id": scene["suppliers"][0]["id"],
                                       "lines": [{"rfq_line_id": _line_id(scene["detail"]),
                                                  "unit_price": "20000"}]})
    assert response.status_code == 403, response.text


async def test_a_supplier_from_another_tenant_is_not_found(client, requester, buyer, second_tenant, manager) -> None:
    scene = await _dispatched_rfq(client, manager, requester, buyer, title=f"Foreign {unique('rfq')}")
    async with bound_session(second_tenant.id) as session:
        foreign = await create_supplier(session, second_tenant, name=f"Isolation Metals {unique('s')}",
                                        country="EG", city="Cairo", categories=["STEEL"])
        foreign_id = foreign.id
        await session.commit()

    response = await client.post(f"/api/v1/rfqs/{scene['rfq']['id']}/offers", headers=manager["headers"],
                                 json={"supplier_id": foreign_id,
                                       "lines": [{"rfq_line_id": _line_id(scene["detail"]),
                                                  "unit_price": "20000"}]})
    assert response.status_code == 404, response.text


async def test_a_supplier_who_quoted_some_lines_leaves_the_others_empty(client, requester, buyer, db, manager) -> None:
    """The bearings house does not sell rebar. A quote that covers one line of a two-line RFQ is a
    real answer, and the comparison shows an empty cell rather than a price nobody quoted."""
    scene = await _dispatched_rfq(client, manager, requester, buyer, title=f"Partial {unique('rfq')}")
    rfq_id = scene["rfq"]["id"]
    first_line = (await db.execute(select(RFQLine).where(RFQLine.rfq_id == rfq_id))).scalars().first()
    second_line = RFQLine(tenant_id=first_line.tenant_id, rfq_id=rfq_id, line_no=2,
                          description="Bearing SKF 6205-2RS", quantity=Decimal("120"), uom="pcs",
                          target_price=Decimal("400"), taxonomy_code="31171500")
    db.add(second_line)
    await db.commit()

    response = await client.post(f"/api/v1/rfqs/{rfq_id}/offers", headers=manager["headers"], json={
        "supplier_id": scene["suppliers"][0]["id"],
        "lines": [{"rfq_line_id": second_line.id, "unit_price": "385", "quantity": "120"}],
    })
    assert response.status_code == 201, response.text
    body = response.json()
    assert [line["rfq_line_id"] for line in body["lines"]] == [second_line.id]
    assert Decimal(body["subtotal"]) == Decimal("46200")

    matrix = (await client.get(f"/api/v1/rfqs/{rfq_id}/comparison", headers=manager["headers"])).json()
    cells = {row["rfq_line_id"]: row["cells"][0] for row in matrix["rows"]}
    assert cells[first_line.id]["unit_price"] is None, "a line the supplier did not quote has no price"
    assert Decimal(cells[second_line.id]["unit_price"]) == Decimal("385")


async def test_a_second_offer_from_another_supplier_adds_a_column(client, requester, buyer, manager) -> None:
    scene = await _dispatched_rfq(client, manager, requester, buyer, title=f"Two columns {unique('rfq')}")
    line_id = _line_id(scene["detail"])
    for index, supplier in enumerate(scene["suppliers"]):
        response = await client.post(f"/api/v1/rfqs/{scene['rfq']['id']}/offers", headers=manager["headers"],
                                     json={"supplier_id": supplier["id"],
                                           "lines": [{"rfq_line_id": line_id,
                                                      "unit_price": str(20000 + index * 400)}],
                                           "lead_time_days": 10 + index * 5})
        assert response.status_code == 201, response.text

    matrix = (await client.get(f"/api/v1/rfqs/{scene['rfq']['id']}/comparison",
                               headers=manager["headers"])).json()
    assert len(matrix["columns"]) == 2
    ranks = [column["rank"] for column in matrix["columns"]]
    assert ranks == [1, 2], f"both offers must be ranked: {ranks}"


# ---------------------------------------------------------------------------------------------
# The identity of the firm that quoted.
#
# A phone quote is a name, a tax registration number and a commercial register number. The numbers
# are what tell one trader in an industrial zone from the one next door, so a number that contradicts
# the supplier's record is refused, and a number the record was missing is captured with the offer.
# ---------------------------------------------------------------------------------------------
async def test_the_offer_carries_the_registration_numbers_on_the_quote(client, requester, buyer, manager) -> None:
    scene = await _dispatched_rfq(client, manager, requester, buyer, title=f"Registry {unique('rfq')}")
    supplier_id = scene["suppliers"][0]["id"]
    record = (await client.get(f"/api/v1/suppliers/{supplier_id}", headers=manager["headers"])).json()
    assert record["tax_registration_no"] and record["commercial_registry_no"], \
        "the seeded supplier has no registration numbers to read off a quote"

    response = await client.post(f"/api/v1/rfqs/{scene['rfq']['id']}/offers", headers=manager["headers"],
                                 json={"supplier_id": supplier_id,
                                       "lines": [{"rfq_line_id": _line_id(scene["detail"]),
                                                  "unit_price": "20200"}],
                                       "tax_registration_no": record["tax_registration_no"],
                                       "commercial_registry_no": record["commercial_registry_no"]})
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["tax_registration_no"] == record["tax_registration_no"]
    assert body["commercial_registry_no"] == record["commercial_registry_no"]


async def test_a_tax_number_that_belongs_to_another_firm_is_refused(client, requester, buyer, db, manager) -> None:
    scene = await _dispatched_rfq(client, manager, requester, buyer, title=f"Wrong tax {unique('rfq')}")
    supplier_id = scene["suppliers"][0]["id"]

    response = await client.post(f"/api/v1/rfqs/{scene['rfq']['id']}/offers", headers=manager["headers"],
                                 json={"supplier_id": supplier_id,
                                       "lines": [{"rfq_line_id": _line_id(scene["detail"]),
                                                  "unit_price": "20200"}],
                                       "tax_registration_no": "999-888-777"})
    assert response.status_code == 409, response.text
    assert "another firm" in response.text.lower()
    written = list((await db.execute(
        select(Offer).where(Offer.rfq_id == scene["rfq"]["id"], Offer.supplier_id == supplier_id)
    )).scalars().all())
    assert written == [], "a refused quote must not leave an offer behind"


async def test_a_registration_number_the_record_was_missing_is_captured(client, requester, buyer, manager) -> None:
    """A trader whose master record was created from a phone call has no numbers on it yet. The quote
    that carries them is where they get recorded - once, with the offer."""
    fresh = await client.post("/api/v1/suppliers", headers=manager["headers"],
                              json={"name": f"New Trader {unique('s')}", "city": "Cairo",
                                    "email": "sales@new-trader.example.com",
                                    "phone": "+20 10 4478 3921"})
    assert fresh.status_code == 201, fresh.text
    supplier_id = fresh.json()["id"]
    assert fresh.json()["tax_registration_no"] is None

    scene = await _dispatched_rfq(client, manager, requester, buyer, title=f"Capture {unique('rfq')}",
                                  supplier_ids=[supplier_id])
    response = await client.post(f"/api/v1/rfqs/{scene['rfq']['id']}/offers", headers=manager["headers"],
                                 json={"supplier_id": supplier_id,
                                       "lines": [{"rfq_line_id": _line_id(scene["detail"]),
                                                  "unit_price": "19800"}],
                                       "tax_registration_no": "215-874-330",
                                       "commercial_registry_no": "1234567"})
    assert response.status_code == 201, response.text

    detail = (await client.get(f"/api/v1/suppliers/{supplier_id}", headers=manager["headers"])).json()
    assert detail["tax_registration_no"] == "215-874-330"
    assert detail["commercial_registry_no"] == "1234567"


async def test_a_registration_number_in_the_wrong_shape_is_refused(client, requester, buyer, manager) -> None:
    scene = await _dispatched_rfq(client, manager, requester, buyer, title=f"Bad shape {unique('rfq')}")
    for field, value in [("tax_registration_no", "12345"), ("tax_registration_no", "phone 0100"),
                         ("commercial_registry_no", "12"), ("commercial_registry_no", "123456789")]:
        response = await client.post(f"/api/v1/rfqs/{scene['rfq']['id']}/offers", headers=manager["headers"],
                                     json={"supplier_id": scene["suppliers"][0]["id"],
                                           "lines": [{"rfq_line_id": _line_id(scene["detail"]),
                                                      "unit_price": "20200"}],
                                           field: value})
        assert response.status_code == 422, f"{field}={value!r} was accepted: {response.text}"


# ---------------------------------------------------------------------------------------------
# The rules a typed price does not escape.
#
# A hand-entered offer is held to the same arithmetic and the same plausibility rule as a parsed
# one, because the comparison cannot tell them apart and neither can the person awarding.
# ---------------------------------------------------------------------------------------------
async def test_a_price_past_the_column_bound_is_a_refusal_not_a_crash(client, requester, buyer, manager) -> None:
    """`numbers.bounded` raises for a value the schema cannot hold; every other caller turns that into
    a 422. A 500 here is the client's own number reported as our failure."""
    scene = await _dispatched_rfq(client, manager, requester, buyer, title=f"Bound {unique('rfq')}")
    response = await client.post(f"/api/v1/rfqs/{scene['rfq']['id']}/offers", headers=manager["headers"],
                                 json={"supplier_id": scene["suppliers"][0]["id"],
                                       "lines": [{"rfq_line_id": _line_id(scene["detail"]),
                                                  "unit_price": "100000000000000"}]})
    assert response.status_code == 422, response.text
    assert response.status_code != 500


async def test_the_price_history_is_keyed_on_the_rfq_line_not_the_quote_wording(client, requester, buyer, db, manager) -> None:
    """The benchmark and the outlier rule look the item up by the RFQ line's description. A history row
    keyed on the supplier's own wording is a row nothing reads."""
    from app.db.models.entities import PriceHistory, RFQLine

    scene = await _dispatched_rfq(client, manager, requester, buyer, title=f"History key {unique('rfq')}")
    line = (await db.execute(select(RFQLine).where(RFQLine.id == _line_id(scene["detail"])))).scalar_one()

    response = await client.post(f"/api/v1/rfqs/{scene['rfq']['id']}/offers", headers=manager["headers"],
                                 json={"supplier_id": scene["suppliers"][0]["id"],
                                       "lines": [{"rfq_line_id": line.id, "unit_price": "20300",
                                                  "description": "Steel bars 16 mm"}]})
    assert response.status_code == 201, response.text

    rows = list((await db.execute(
        select(PriceHistory).where(PriceHistory.rfq_id == scene["rfq"]["id"])
    )).scalars().all())
    assert [row.item_key for row in rows] == [line.description[:120]], \
        "the price history must be keyed on the RFQ line, or the benchmark and the outlier rule miss it"


async def test_a_typed_price_far_from_the_market_is_flagged_like_a_parsed_one(client, requester, buyer, db, manager) -> None:
    """A per-kilogram figure typed into the per-tonne box is an outlier. The parser flags it, so the
    hand-recorded offer is flagged too: it cannot become the best-value column and it blocks the award."""
    from app.db.models.entities import PriceHistory, RFQLine

    scene = await _dispatched_rfq(client, manager, requester, buyer, title=f"Outlier {unique('rfq')}")
    line = (await db.execute(select(RFQLine).where(RFQLine.id == _line_id(scene["detail"])))).scalar_one()
    for months in range(3, 0, -1):
        db.add(PriceHistory(tenant_id=line.tenant_id, item_key=line.description[:120],
                            supplier_id=scene["suppliers"][0]["id"], rfq_id=None,
                            unit_price=Decimal("41000"), currency="EGP",
                            unit_price_base=Decimal("41000"),
                            observed_at=datetime.now(UTC) - timedelta(days=months * 30)))
    await db.commit()

    response = await client.post(f"/api/v1/rfqs/{scene['rfq']['id']}/offers", headers=manager["headers"],
                                 json={"supplier_id": scene["suppliers"][0]["id"],
                                       "lines": [{"rfq_line_id": line.id, "unit_price": "20"}]})
    assert response.status_code == 201, response.text

    offer = (await db.execute(select(Offer).where(Offer.id == response.json()["id"]))).scalar_one()
    assert offer.is_low_confidence is True, "a price 2000x below the market is not a comparable offer"
    assert "PRICE_OUTLIER" in (offer.notes or "")

    matrix = (await client.get(f"/api/v1/rfqs/{scene['rfq']['id']}/comparison",
                               headers=manager["headers"])).json()
    assert matrix["blocked_for_low_confidence"] is True, \
        "the comparison must not present an outlier as a clean best value"
