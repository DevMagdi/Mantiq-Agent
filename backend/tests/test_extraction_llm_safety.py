"""LLM extraction safety: the model may corroborate a number, never invent one (FR-EX-2/3).

Every message in this file is copied verbatim from the local-model bench (`/tmp/llm/bench.py`,
qwen2.5:1.5b-instruct) where the model produced the wrong answer. The stub provider replays the
model's exact output, so each test reproduces a real failure and then proves it is contained:

* a number the model returns must appear in the source text, or the field is dropped and the
  document goes to a human;
* no offer row without a price and a quantity;
* two currencies in one reply is a currency-ambiguous offer, not a silent pick;
* two distinct offers in one reply are both surfaced, not silently the first.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select
from tenant_db import bound_session

from app.adapters.base import InboundMessage
from app.db.models.entities import RFQ, ExtractedField, ExtractionResult, Offer, Supplier, Tenant
from app.services import extraction
from app.services.extraction_guard import (
    currencies_mentioned,
    distinct_offers,
    number_in_source,
    price_is_grounded,
    quantity_is_grounded,
)
from app.services.llm.base import LLMResponse

# --- the exact bench messages -------------------------------------------------------------
SIGNATURE_ONLY = (
    "Best regards,\nAhmed Hassan\nSales Manager\nNile Steel Co.\n"
    "Tel: +20 100 123 4567 | Fax: 02 2345 6789\nCR No: 123456789 | Tax ID 456-789-123\n"
    "www.nilesteel.example"
)
MIXED_CURRENCY = "Unit price USD 430 per ton (about 21,000 EGP at today's rate). Lead time 20 days."
TWO_OFFERS = (
    "Option A: rebar 16mm B420D at 20,800 EGP per ton, 10 days delivery. "
    "Option B: rebar 16mm Grade 60 at 22,100 EGP per ton, 5 days delivery."
)
GROUNDED = ("Unit price: 20,500 EGP per ton\nLead time: 21 days\nValidity: 14 days\n"
            "Payment terms: Net 30\nIncoterm: DAP")
NO_OFFER_TEXT = "Thanks for your message. Please call me to discuss the requirements."


class _StubLLM:
    """Replays one model answer, exactly as the bench recorded it."""

    name = "stub"
    model = "stub-1"

    def __init__(self, fields: dict) -> None:
        self.fields = fields

    async def complete(self, request):  # noqa: ANN001 - same shape as the real provider
        return LLMResponse(text="", data={"fields": self.fields}, model=self.model, provider=self.name)


@pytest.fixture
def model_says(monkeypatch):
    def install(fields: dict) -> None:
        stub = _StubLLM(fields)

        async def _fake_llm_for(session, tenant, user_id=None):  # noqa: ANN001
            return stub

        monkeypatch.setattr(extraction, "llm_for", _fake_llm_for)

    return install


async def _tenant(session) -> Tenant:
    return (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()


async def _open_rfq(client, manager, buyer, requester) -> tuple[str, str]:
    pr = await client.post("/api/v1/intake/text", headers=requester["headers"], json={
        "text": "Need 40 t rebar 16mm, target 21000 EGP per ton.", "title": "LLM safety fixture",
    })
    pr_id = pr.json()["id"]
    detail = (await client.get(f"/api/v1/requests/{pr_id}", headers=requester["headers"])).json()
    for question in detail.get("clarifications", []):
        if question["status"] == "open":
            await client.post(f"/api/v1/requests/{pr_id}/clarifications/{question['id']}/answer",
                              headers=requester["headers"], json={"answer": "ASTM A615"})
    await client.post(f"/api/v1/requests/{pr_id}/submit", headers=requester["headers"])
    suppliers = (await client.get("/api/v1/suppliers", headers=manager["headers"],
                                  params={"page_size": 1})).json()["items"]
    rfq = await client.post("/api/v1/rfqs", headers=manager["headers"], json={
        "pr_id": pr_id, "supplier_ids": [suppliers[0]["id"]], "deadline_days": 7,
    })
    rfq_id = rfq.json()["id"]
    await client.post(f"/api/v1/rfqs/{rfq_id}/dispatch", headers=manager["headers"], json={})
    detail = (await client.get(f"/api/v1/rfqs/{rfq_id}", headers=manager["headers"])).json()
    return rfq_id, detail["suppliers"][0]["supplier_id"]


async def _ingest(rfq_id: str, supplier_id: str, body: str, external_id: str) -> dict:
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        rfq = (await session.execute(select(RFQ).where(RFQ.id == rfq_id))).scalar_one()
        supplier = (await session.execute(select(Supplier).where(Supplier.id == supplier_id))).scalar_one()
        from app.services.suppliers import contact_pii, primary_contact

        contact = await primary_contact(session, tenant, supplier.id)
        sender = ""
        if contact:
            sender, _ = await contact_pii(session, tenant, contact)
        result = await extraction.ingest_inbound(session, tenant, InboundMessage(
            channel="email", external_id=external_id, sender=sender, subject=f"Re: {rfq.code}",
            body=body, attachments=[], in_reply_to="", received_at="",
        ))
        await session.commit()
        return result


async def _extraction_row(extraction_id: str) -> ExtractionResult:
    async with bound_session(slug="nile") as session:
        return (await session.execute(
            select(ExtractionResult).where(ExtractionResult.id == extraction_id)
        )).scalar_one()


async def _fields(extraction_id: str) -> list[ExtractedField]:
    async with bound_session(slug="nile") as session:
        return list((await session.execute(
            select(ExtractedField).where(ExtractedField.extraction_id == extraction_id)
        )).scalars().all())


async def _offers_for(rfq_id: str) -> list[Offer]:
    async with bound_session(slug="nile") as session:
        return list((await session.execute(
            select(Offer).where(Offer.rfq_id == rfq_id)
        )).scalars().all())


# --- guard primitives ---------------------------------------------------------------------
def test_number_in_source_accepts_the_ways_suppliers_write_the_same_number():
    assert number_in_source(20500, "Unit price 20,500 EGP per ton")
    assert number_in_source(21500, "سعر الطن ٢١٬٥٠٠ جنيه")          # Arabic-Indic digits + separator
    assert number_in_source(20400, "rebar 16mm @ 20.4k/ton EGP")     # "k" is a thousand
    assert number_in_source(20500.5, "price 20,500.50 EGP")


def test_a_signature_block_grounds_no_price_and_no_quantity():
    # Plain presence is deliberately weak: "100" *is* in the signature, inside a phone number.
    assert number_in_source(100, SIGNATURE_ONLY)
    # The containment rule is contextual, and that is what stops the phantom offer.
    for invented in (Decimal("10.50"), Decimal("100"), Decimal("4567"), Decimal("123456789")):
        assert not price_is_grounded(invented, SIGNATURE_ONLY), invented
        assert not quantity_is_grounded(invented, SIGNATURE_ONLY), invented
    assert not price_is_grounded(Decimal("21000"), "Unit price USD 430 per ton")
    assert price_is_grounded(Decimal("430"), "Unit price USD 430 per ton")
    assert quantity_is_grounded(Decimal("40"), "We can supply 40 tonnes at 21 EGP per kg")


def test_currencies_mentioned_lists_every_currency_in_the_reply():
    assert currencies_mentioned(MIXED_CURRENCY) == ["USD", "EGP"]
    assert currencies_mentioned("Unit price: 20,500 EGP per ton") == ["EGP"]


def test_distinct_offers_finds_both_options_and_ignores_a_converted_aside():
    offers = distinct_offers(TWO_OFFERS)
    assert [int(offer["unit_price"]) for offer in offers] == [20800, 22100]
    assert [offer["lead_time_days"] for offer in offers] == [10, 5]
    # A parenthetical conversion carries no lead time and no offer marker, so it is not an offer.
    assert distinct_offers(MIXED_CURRENCY) == []


# --- the four containment rules ------------------------------------------------------------
async def test_invented_price_never_becomes_an_offer(client, buyer, manager, requester, model_says):
    """The bench's signature-block message: the model invented price/qty from a phone number."""
    rfq_id, supplier_id = await _open_rfq(client, manager, buyer, requester)
    model_says({"unit_price": {"value": "10.50", "confidence": 0.9},
                "currency": {"value": "EGP", "confidence": 0.9},
                "quantity": {"value": "100", "confidence": 0.9},
                "payment_terms": {"value": "Net 30", "confidence": 0.9}})
    result = await _ingest(rfq_id, supplier_id, SIGNATURE_ONLY, "llm-safety-signature")

    assert result["matched"] is True
    assert result["offers"] == [], "a signature block must never produce an offer"
    assert await _offers_for(rfq_id) == []

    row = await _extraction_row(result["extractions"][0])
    assert "INVENTED_PRICE" in row.issues
    assert "INVENTED_QUANTITY" in row.issues
    assert row.needs_review is True
    assert row.status == "needs_review"

    fields = {field.field_name: field for field in await _fields(row.id)}
    assert fields["unit_price"].value == "", "the invented price must not survive as a usable value"
    assert fields["quantity"].value == ""
    rejected = fields["rejected_unit_price"]
    assert rejected.is_low_confidence is True
    assert Decimal(rejected.value) == Decimal("10.50"), "the human still sees what the model claimed"


async def test_invented_quantity_is_dropped_while_a_grounded_price_survives(client, buyer, manager, requester,
                                                                            model_says):
    rfq_id, supplier_id = await _open_rfq(client, manager, buyer, requester)
    model_says({"unit_price": {"value": "20500", "confidence": 0.9},
                "currency": {"value": "EGP", "confidence": 0.9},
                "quantity": {"value": "100", "confidence": 0.9},
                "lead_time_days": {"value": "21", "confidence": 0.9}})
    result = await _ingest(rfq_id, supplier_id, GROUNDED, "llm-safety-quantity")

    row = await _extraction_row(result["extractions"][0])
    assert "INVENTED_QUANTITY" in row.issues
    assert "INVENTED_PRICE" not in row.issues
    assert row.needs_review is True
    fields = {field.field_name: field for field in await _fields(row.id)}
    assert fields["quantity"].value == ""
    assert fields["unit_price"].value == "20500"
    assert result["offers"], "a grounded price still produces an offer"


async def test_no_price_and_no_quantity_creates_no_offer(client, buyer, manager, requester, model_says):
    rfq_id, supplier_id = await _open_rfq(client, manager, buyer, requester)
    model_says({})
    result = await _ingest(rfq_id, supplier_id, NO_OFFER_TEXT, "llm-safety-empty")

    assert result["offers"] == []
    assert await _offers_for(rfq_id) == []
    row = await _extraction_row(result["extractions"][0])
    assert "NO_OFFER_CONTENT" in row.issues
    assert row.needs_review is True


async def test_two_currencies_make_the_offer_currency_ambiguous(client, buyer, manager, requester, model_says):
    rfq_id, supplier_id = await _open_rfq(client, manager, buyer, requester)
    model_says({"unit_price": {"value": "21000", "confidence": 0.55},
                "currency": {"value": "EGP", "confidence": 0.55},
                "lead_time_days": {"value": "20", "confidence": 0.9}})
    result = await _ingest(rfq_id, supplier_id, MIXED_CURRENCY, "llm-safety-currency")

    row = await _extraction_row(result["extractions"][0])
    assert "CURRENCY_AMBIGUOUS" in row.issues
    assert row.needs_review is True
    fields = {field.field_name: field for field in await _fields(row.id)}
    assert fields["currency"].is_low_confidence is True
    assert float(fields["currency"].confidence) < extraction.LOW_CONFIDENCE
    assert fields["currency_candidates"].value == "USD,EGP"
    # No offer while the currency is ambiguous: the same 21,000 is a plausible amount in either
    # currency, so a row here would put a wrong number into the comparison.
    assert result["offers"] == []
    assert await _offers_for(rfq_id) == []


async def test_two_offers_in_one_reply_are_both_surfaced(client, buyer, manager, requester, model_says):
    rfq_id, supplier_id = await _open_rfq(client, manager, buyer, requester)
    model_says({"unit_price": {"value": "20800", "confidence": 0.9},
                "currency": {"value": "EGP", "confidence": 0.9},
                "lead_time_days": {"value": "10", "confidence": 0.9}})
    result = await _ingest(rfq_id, supplier_id, TWO_OFFERS, "llm-safety-two-offers")

    row = await _extraction_row(result["extractions"][0])
    assert "MULTIPLE_OFFERS" in row.issues
    assert row.needs_review is True
    fields = {field.field_name: field for field in await _fields(row.id)}
    assert fields["offer_2_unit_price"].value == "22100"
    assert fields["offer_2_lead_time_days"].value == "5"
    assert float(fields["offer_2_unit_price"].confidence) < extraction.LOW_CONFIDENCE


async def test_a_clean_grounded_reply_is_not_flagged(client, buyer, manager, requester, model_says):
    rfq_id, supplier_id = await _open_rfq(client, manager, buyer, requester)
    model_says({"unit_price": {"value": "20500", "confidence": 0.9},
                "currency": {"value": "EGP", "confidence": 0.9},
                "lead_time_days": {"value": "21", "confidence": 0.9},
                "validity_days": {"value": "14", "confidence": 0.9}})
    result = await _ingest(rfq_id, supplier_id, GROUNDED, "llm-safety-clean")

    row = await _extraction_row(result["extractions"][0])
    for code in ("INVENTED_PRICE", "INVENTED_QUANTITY", "NO_OFFER_CONTENT",
                 "CURRENCY_AMBIGUOUS", "MULTIPLE_OFFERS"):
        assert code not in row.issues
    assert result["offers"], "a complete grounded quotation must still create an offer"
    offer = (await _offers_for(rfq_id))[0]
    assert offer.currency == "EGP"
    assert offer.subtotal >= 20500  # unit price carried through at the requested quantity


async def test_a_human_supplied_price_creates_the_offer_and_is_audited(client, buyer, manager, requester, admin,
                                                                      model_says):
    """The drawer says "fix this"; the human's correction must be able to finish the job."""
    rfq_id, supplier_id = await _open_rfq(client, manager, buyer, requester)
    model_says({"unit_price": {"value": "10.50", "confidence": 0.9},
                "currency": {"value": "EGP", "confidence": 0.9},
                "lead_time_days": {"value": "30", "confidence": 0.9}})
    result = await _ingest(rfq_id, supplier_id, SIGNATURE_ONLY, "llm-safety-human-fix")
    extraction_id = result["extractions"][0]
    assert result["offers"] == []

    fields = {field.field_name: field for field in await _fields(extraction_id)}
    price_field = fields["unit_price"]
    assert price_field.value == ""

    corrected = await client.post(
        f"/api/v1/extractions/{extraction_id}/fields/{price_field.id}/verify",
        headers=manager["headers"], json={"value": "21,500"},
    )
    assert corrected.status_code == 200
    offer_id = corrected.json()["offer_id"]
    assert offer_id, "verifying the missing price must create the offer"

    offers = await _offers_for(rfq_id)
    assert len(offers) == 1
    assert offers[0].id == offer_id
    assert offers[0].currency == "EGP"
    assert offers[0].subtotal > 0

    audit = (await client.get("/api/v1/audit", headers=admin["headers"],
                              params={"action": "extraction.offer_created_by_human", "limit": 5})).json()
    assert any(item.get("entity_id") == offer_id for item in audit["items"]), audit


async def test_one_action_sets_the_price_and_the_currency(client, buyer, manager, requester, model_says):
    """The human picks the currency with the price, in one click, and the offer names them."""
    rfq_id, supplier_id = await _open_rfq(client, manager, buyer, requester)
    model_says({"unit_price": {"value": "21000", "confidence": 0.55},
                "currency": {"value": "EGP", "confidence": 0.55},
                "lead_time_days": {"value": "20", "confidence": 0.9}})
    result = await _ingest(rfq_id, supplier_id, MIXED_CURRENCY, "llm-safety-currency-choice")
    extraction_id = result["extractions"][0]
    assert result["offers"] == []

    fields = {field.field_name: field for field in await _fields(extraction_id)}
    price_field = fields["unit_price"]
    assert price_field.value == "21000"

    corrected = await client.post(
        f"/api/v1/extractions/{extraction_id}/fields/{price_field.id}/verify",
        headers=manager["headers"], json={"value": "430", "currency": "USD"},
    )
    assert corrected.status_code == 200
    offer_id = corrected.json()["offer_id"]
    assert offer_id

    offer = (await _offers_for(rfq_id))[0]
    assert offer.id == offer_id
    assert offer.currency == "USD", "the human's currency choice wins over the parser's guess"
    assert offer.subtotal > 0
    assert offer.created_by is not None, "the offer records who set the price"

    fields = {field.field_name: field for field in await _fields(extraction_id)}
    assert fields["currency"].value == "USD"
    assert fields["currency"].verified_at is not None
