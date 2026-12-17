"""Route-level guards in the RFQ surface: a missing parent, an unreadable price, a negative weight.

* ``POST /extractions/{id}/verify`` and ``.../request-missing-info`` read the extraction's RFQ and
  supplier with ``scalar_one()``, so an extraction whose parent row had gone raised NoResultFound —
  a 500 after the extraction had already been marked verified, or before the supplier was messaged.
* ``POST /rfqs/{id}/simulate-reply`` built ``Decimal(unit_price)`` directly, so ``"abc"`` was an
  InvalidOperation 500 and a negative price was accepted into the pipeline.
* ``PUT /rfqs/{id}/weights`` checked only that the weights summed to 1.0, so
  ``{"price": 2.0, "lead_time": -1.0}`` passed and scored a slower delivery as better.
"""
from __future__ import annotations

import uuid

from sqlalchemy import select
from tenant_db import bound_session

from app.db.models.entities import RFQ, ExtractionResult, Supplier, Tenant


async def _nile():
    async with bound_session(slug="nile") as session:
        tenant = (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()
        rfq = (await session.execute(
            select(RFQ).where(RFQ.tenant_id == tenant.id).order_by(RFQ.created_at)
        )).scalars().first()
        supplier = (await session.execute(
            select(Supplier).where(Supplier.tenant_id == tenant.id).order_by(Supplier.created_at)
        )).scalars().first()
        return tenant, rfq, supplier


async def _orphan_extraction() -> str:
    """An extraction whose RFQ id points at nothing: the row an RFQ deletion leaves behind."""
    tenant, _rfq, supplier = await _nile()
    async with bound_session(slug="nile") as session:
        row = ExtractionResult(tenant_id=tenant.id, rfq_id=str(uuid.uuid4()), supplier_id=supplier.id,
                               source_kind="text", status="pending", confidence=0.4,
                               needs_review=True, issues=[], raw_text="fixture")
        session.add(row)
        await session.commit()
        return row.id


async def test_verifying_an_orphaned_extraction_is_a_404_not_a_500(client, manager):
    extraction_id = await _orphan_extraction()
    response = await client.post(f"/api/v1/extractions/{extraction_id}/verify",
                                 headers=manager["headers"])
    assert response.status_code == 404, response.text


async def test_requesting_missing_info_for_an_orphaned_extraction_is_a_404(client, manager):
    extraction_id = await _orphan_extraction()
    response = await client.post(f"/api/v1/extractions/{extraction_id}/request-missing-info",
                                 headers=manager["headers"])
    assert response.status_code == 404, response.text


async def test_an_unreadable_simulated_price_is_a_422(client, manager):
    _tenant, rfq, supplier = await _nile()
    response = await client.post(f"/api/v1/rfqs/{rfq.id}/simulate-reply", headers=manager["headers"],
                                 json={"supplier_id": supplier.id, "kind": "text", "unit_price": "abc"})
    assert response.status_code == 422, response.text


async def test_a_negative_simulated_price_is_a_422(client, manager):
    _tenant, rfq, supplier = await _nile()
    response = await client.post(f"/api/v1/rfqs/{rfq.id}/simulate-reply", headers=manager["headers"],
                                 json={"supplier_id": supplier.id, "kind": "text", "unit_price": "-5"})
    assert response.status_code == 422, response.text


async def test_a_weight_that_sums_to_one_but_is_negative_is_refused(client, manager):
    _tenant, rfq, _supplier = await _nile()
    response = await client.put(f"/api/v1/rfqs/{rfq.id}/weights", headers=manager["headers"],
                                json={"price": 2.0, "lead_time": -1.0})
    assert response.status_code == 422, response.text


async def test_a_sane_weight_set_is_still_accepted(client, manager):
    _tenant, rfq, _supplier = await _nile()
    response = await client.put(f"/api/v1/rfqs/{rfq.id}/weights", headers=manager["headers"],
                                json={"price": 0.6, "lead_time": 0.3, "quality": 0.1})
    assert response.status_code == 200, response.text
