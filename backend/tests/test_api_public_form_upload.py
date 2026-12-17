"""The public quote form must never record a price the supplier did not quote.

``POST /public/form/{token}/upload`` answered 200 and created a quotation whose every line was priced
at 1: the uploaded bytes were read and dropped, and the downstream line validator needs a positive
price, so the route supplied one. The supplier's file was never stored, and the invented quote entered
the buyer's verification queue and the comparison as a real offer.

The endpoint now refuses, and this test pins both halves of that: the refusal, and the absence of any
offer or extraction for the RFQ afterwards.
"""
from __future__ import annotations

from sqlalchemy import func, select

from app.db.models.entities import ExtractionResult, Offer
from app.db.session import SessionLocal

from tests.test_services_privacy_portal import _open_rfq_with_token


async def _offer_count(rfq_id: str) -> int:
    async with SessionLocal() as session:
        return int((await session.execute(
            select(func.count()).select_from(Offer).where(Offer.rfq_id == rfq_id)
        )).scalar_one())


async def _extraction_count(rfq_id: str) -> int:
    async with SessionLocal() as session:
        return int((await session.execute(
            select(func.count()).select_from(ExtractionResult).where(ExtractionResult.rfq_id == rfq_id)
        )).scalar_one())


async def test_an_uploaded_file_is_refused_rather_than_priced_at_one(client, buyer, requester):
    token, rfq_id, _supplier = await _open_rfq_with_token(client, buyer, requester)
    before_offers = await _offer_count(rfq_id)
    before_extractions = await _extraction_count(rfq_id)

    response = await client.post(f"/api/v1/public/form/{token}/upload",
                                 files={"file": ("quotation.pdf", b"%PDF-1.4 fake", "application/pdf")})

    assert response.status_code == 422, response.text
    assert response.json()["code"] == "public_form_attachment_unsupported"
    assert await _offer_count(rfq_id) == before_offers, "no offer may be recorded from an attachment"
    assert await _extraction_count(rfq_id) == before_extractions


async def test_an_unknown_form_token_is_still_a_404(client):
    response = await client.post("/api/v1/public/form/not-a-token/upload",
                                 files={"file": ("quotation.pdf", b"%PDF-1.4 fake", "application/pdf")})
    assert response.status_code == 404, response.text
