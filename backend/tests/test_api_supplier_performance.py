"""The supplier scorecard over the API: measured numbers, a review, and an attributed override.

The service tests prove the arithmetic. These prove the surface a buyer actually uses: the numbers
come back with their definitions, recording a review needs the permission that means "you may judge a
supplier", and a typed quality figure is refused unless the person typing it says why.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from conftest import unique
from sqlalchemy import delete, select
from tenant_db import bound_session

from app.db.models.entities import (
    AuditLog,
    GoodsReceipt,
    PurchaseOrder,
    Supplier,
    SupplierPerformanceReview,
    SupplierRatingHistory,
    Tenant,
)

WINDOW_START = datetime.now(UTC) - timedelta(days=30)
WINDOW_END = datetime.now(UTC) + timedelta(days=1)


@pytest.fixture(autouse=True)
async def _remove_what_these_tests_booked():
    """Take the orders back out afterwards.

    These tests go through the API, so they commit. A committed purchase order is real spend in the
    tenant's analytics, and enough of them push another test's order out of the top-ten supplier
    breakdown. The audit rows stay: the trail is append-only by design, and an audit row about a
    deleted supplier is exactly what the trail is for.
    """
    yield
    async with bound_session(slug="nile") as session:
        ids = [row.id for row in (await session.execute(
            select(Supplier).where(Supplier.name.like("API Perf Supplier%"))
        )).scalars().all()]
        if not ids:
            return
        await session.execute(delete(GoodsReceipt).where(GoodsReceipt.supplier_id.in_(ids)))
        await session.execute(delete(PurchaseOrder).where(PurchaseOrder.supplier_id.in_(ids)))
        await session.execute(delete(SupplierPerformanceReview).where(
            SupplierPerformanceReview.supplier_id.in_(ids)))
        await session.execute(delete(SupplierRatingHistory).where(
            SupplierRatingHistory.supplier_id.in_(ids)))
        await session.execute(delete(Supplier).where(Supplier.id.in_(ids)))
        await session.commit()


async def _tenant(session) -> Tenant:
    return (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()


async def _supplier_with_delivery(session) -> Supplier:
    """A supplier with three delivered orders, so the scorecard clears its evidence floor."""
    tenant = await _tenant(session)
    supplier = Supplier(tenant_id=tenant.id, name=unique("API Perf Supplier"), country="EG",
                        rating_quality=Decimal("60"), overall_score=Decimal("60"))
    session.add(supplier)
    await session.flush()
    for _ in range(3):
        po = PurchaseOrder(
            tenant_id=tenant.id, code=unique("PO-API"), rfq_id="", supplier_id=supplier.id,
            amount=Decimal("9000"), currency="EGP", status="received",
            issued_at=datetime.now(UTC) - timedelta(days=20),
            promised_at=datetime.now(UTC) - timedelta(days=8), promised_source="offer_lead_time",
            lines=[{"description": "Rebar 12mm", "quantity": "90", "uom": "t", "unit_price": "100",
                    "line_total": "9000"}],
        )
        session.add(po)
        await session.flush()
        session.add(GoodsReceipt(
            tenant_id=tenant.id, code=unique("GR-API"), po_id=po.id, supplier_id=supplier.id,
            status="confirmed", received_at=datetime.now(UTC) - timedelta(days=9),
            lines=[{"line_no": 1, "description": "Rebar 12mm", "uom": "t", "ordered_qty": "90",
                    "received_qty": "100", "accepted_qty": "90", "rejected_qty": "10", "condition": "ok"}],
        ))
        await session.flush()
    return supplier


async def test_the_scorecard_returns_measured_metrics_with_their_definitions(client, db, buyer, manager):
    supplier = await _supplier_with_delivery(db)
    await db.commit()

    response = await client.get(f"/api/v1/suppliers/{supplier.id}/scorecard", headers=manager["headers"])

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["metrics"]["quality"]["score"] == 90.0
    assert body["metrics"]["otif"]["score"] == 100.0
    assert body["metrics"]["invoice_accuracy"]["score"] is None
    # 90 quality and 100 OTIF, renormalised over their two weights: (90x0.4 + 100x0.4)/0.8 = 95.
    assert body["score"] == 95.0
    assert body["evidence"]["meets_floor"] is True
    assert "Based on 3 order(s)" in body["evidence"]["sentence"]
    assert body["definitions"]["quality"].startswith("Accepted quantity divided by delivered")
    # Nothing has recomputed the stored rating yet in this fixture: the scorecard's own quality is
    # measured live, while `quality_in_force` reports the rating currently on the supplier record.
    assert body["quality_in_force"]["source"] == "manual"
    assert body["period"]["start"] and body["period"]["end"]


async def test_the_scorecard_needs_a_signed_in_caller(client, db):
    supplier = await _supplier_with_delivery(db)
    await db.commit()

    response = await client.get(f"/api/v1/suppliers/{supplier.id}/scorecard")

    assert response.status_code == 401


async def test_recording_a_review_needs_the_supplier_update_permission(client, db, requester, buyer, manager):
    supplier = await _supplier_with_delivery(db)
    await db.commit()
    payload = {"period_start": WINDOW_START.date().isoformat(),
               "period_end": WINDOW_END.date().isoformat(), "decision": "watch",
               "notes": "Quality slipped on the last delivery."}

    refused = await client.post(f"/api/v1/suppliers/{supplier.id}/reviews", json=payload,
                                headers=requester["headers"])
    assert refused.status_code == 403, refused.text

    accepted = await client.post(f"/api/v1/suppliers/{supplier.id}/reviews", json=payload,
                                 headers=manager["headers"])
    assert accepted.status_code == 201, accepted.text
    body = accepted.json()
    assert body["review"]["decision"] == "watch"
    assert body["review"]["metrics"]["quality"]["score"] == 90.0

    twice = await client.post(f"/api/v1/suppliers/{supplier.id}/reviews", json=payload,
                              headers=manager["headers"])
    assert twice.status_code == 409, twice.text
    assert twice.json()["review_id"] == body["review"]["id"]

    listed = await client.get(f"/api/v1/suppliers/{supplier.id}/reviews", headers=manager["headers"])
    assert listed.status_code == 200
    assert [row["decision"] for row in listed.json()["items"]] == ["watch"]


async def test_a_typed_quality_figure_without_a_reason_is_refused(client, db, buyer, manager):
    from app.services import supplier_performance

    supplier = await _supplier_with_delivery(db)
    tenant = await _tenant(db)
    # The measured figure has to exist for the override to be reported beside it.
    await supplier_performance.recompute_quality(db, tenant, supplier, reason="api test fixture")
    await db.commit()

    no_reason = await client.post(f"/api/v1/suppliers/{supplier.id}/quality-override",
                                  json={"quality": 95, "reason": "ok"}, headers=manager["headers"])
    assert no_reason.status_code == 422, no_reason.text

    # The quality record is the sourcing role's: the buyer / requester is refused, the manager is not.
    refused = await client.post(
        f"/api/v1/suppliers/{supplier.id}/quality-override",
        json={"quality": 95, "reason": "Certified mill restart; inspection report attached."},
        headers=buyer["headers"])
    assert refused.status_code == 403, refused.text
    accepted = await client.post(
        f"/api/v1/suppliers/{supplier.id}/quality-override",
        json={"quality": 95, "reason": "Certified mill restart; inspection report attached."},
        headers=manager["headers"])
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["quality_in_force"]["source"] == "override"
    assert accepted.json()["quality_in_force"]["derived"] == 90.0

    detail = await client.get(f"/api/v1/suppliers/{supplier.id}", headers=manager["headers"])
    assert detail.json()["ratings"]["quality"] == 95.0
    assert detail.json()["quality_in_force"]["override_reason"].startswith("Certified mill restart")

    await db.commit()
    row = (await db.execute(
        select(AuditLog).where(AuditLog.action == "supplier.quality.overridden",
                               AuditLog.entity_id == supplier.id)
    )).scalar_one()
    assert row.actor_id == manager["user"]["id"], "the audit names who overrode the figure"
    assert row.after["quality"]["override"] == 95.0

    cleared = await client.post(f"/api/v1/suppliers/{supplier.id}/quality-override/clear",
                                params={"reason": "Measured figure is trustworthy again"},
                                headers=manager["headers"])
    assert cleared.status_code == 200, cleared.text
    # Back to what the receipts say, not to the 60 the record happened to hold before.
    assert cleared.json()["quality_in_force"]["source"] == "receipts"
    assert cleared.json()["quality_in_force"]["override"] is None
    assert cleared.json()["quality_in_force"]["effective"] == 90.0


async def test_the_ratings_endpoint_cannot_change_quality_without_a_reason(client, db, buyer, manager):
    supplier = await _supplier_with_delivery(db)
    await db.commit()

    refused = await client.post(f"/api/v1/suppliers/{supplier.id}/ratings",
                                json={"quality": 88}, headers=manager["headers"])
    assert refused.status_code == 422, refused.text

    # The other dimensions are still editable the way they always were.
    accepted = await client.post(f"/api/v1/suppliers/{supplier.id}/ratings",
                                 json={"price": 77, "lead_time": 82}, headers=manager["headers"])
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["overall_score"] > 0
