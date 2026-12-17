"""Supplier performance measured from what happened: quality, OTIF, invoice accuracy, review.

The defect these tests pin: quality was only ever set by hand, and ``rate_from_outcomes`` passed it
through unchanged, so a delivery the requester rejected at inspection left the supplier's score
untouched while the evidence sat in the receipts table. Each metric below has a test that fails when
the underlying data says something different — a rejected receipt, a late delivery, a short delivery,
an invoice that missed the match — because a metric nobody can break is a metric nobody can trust.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from conftest import unique
from sqlalchemy import select

from app.db.models.entities import (
    AuditLog,
    GoodsReceipt,
    PurchaseOrder,
    Supplier,
    SupplierInvoice,
    SupplierPerformanceReview,
    Tenant,
)
from app.services import invoicing, supplier_performance

WINDOW_START = datetime.now(UTC) - timedelta(days=30)
WINDOW_END = datetime.now(UTC) + timedelta(days=1)


async def _tenant(session) -> Tenant:
    return (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()


async def _supplier(session, tenant: Tenant, *, quality: float = 60.0) -> Supplier:
    supplier = Supplier(tenant_id=tenant.id, name=unique("Perf Supplier"), country="EG",
                        rating_quality=Decimal(str(quality)), rating_price=Decimal("80"),
                        rating_lead_time=Decimal("80"), rating_responsiveness=Decimal("80"),
                        overall_score=Decimal(str(quality)))
    session.add(supplier)
    await session.flush()
    return supplier


async def _po(session, tenant: Tenant, supplier: Supplier, *, promised_at: datetime | None = None,
               quantity: str = "100", unit_price: str = "100", status: str = "issued") -> PurchaseOrder:
    po = PurchaseOrder(
        tenant_id=tenant.id, code=unique("PO-PERF"), rfq_id="", supplier_id=supplier.id,
        amount=Decimal(quantity) * Decimal(unit_price), currency="EGP", status=status,
        issued_at=datetime.now(UTC) - timedelta(days=40),
        lines=[{"description": "Rebar 12mm", "quantity": quantity, "uom": "t",
                "unit_price": unit_price, "line_total": str(Decimal(quantity) * Decimal(unit_price))}],
        promised_at=promised_at, promised_source="offer_lead_time" if promised_at else "",
    )
    session.add(po)
    await session.flush()
    return po


async def _receipt(session, tenant: Tenant, po: PurchaseOrder, *, received_at: datetime,
                   received: str = "100", accepted: str | None = None, rejected: str = "0",
                   status: str = "confirmed", line_no: int = 1) -> GoodsReceipt:
    accepted = accepted if accepted is not None else received
    receipt = GoodsReceipt(
        tenant_id=tenant.id, code=unique("GR-PERF"), po_id=po.id, supplier_id=po.supplier_id,
        status=status, received_at=received_at, received_by=None, confirmed_by=None,
        lines=[{"line_no": line_no, "description": "Rebar 12mm", "uom": "t",
                "ordered_qty": str(Decimal(received) + Decimal(rejected)),
                "received_qty": received, "accepted_qty": accepted, "rejected_qty": rejected,
                "condition": "ok", "note": ""}],
    )
    session.add(receipt)
    await session.flush()
    return receipt



async def _delivered_orders(session, tenant: Tenant, supplier: Supplier, *, count: int = 3,
                            promised_offset_days: int = -6, delivered_offset_days: int = -1,
                            accepted: str = "100") -> None:
    """Enough delivered, promised orders to clear the scorecard's evidence floor."""
    for _ in range(count):
        po = await _po(session, tenant, supplier,
                       promised_at=datetime.now(UTC) + timedelta(days=promised_offset_days))
        await _receipt(session, tenant, po,
                       received_at=datetime.now(UTC) + timedelta(days=delivered_offset_days),
                       received="100", accepted=accepted)


# ------------------------------------------------------------------ quality
async def test_quality_is_the_quantity_weighted_acceptance_rate(db):
    tenant = await _tenant(db)
    supplier = await _supplier(db, tenant)
    po = await _po(db, tenant, supplier)
    await _receipt(db, tenant, po, received_at=datetime.now(UTC) - timedelta(days=5), received="100")
    await _receipt(db, tenant, po, received_at=datetime.now(UTC) - timedelta(days=4),
                   received="50", accepted="40", rejected="10")

    quality = await supplier_performance.quality_metrics(db, tenant.id, supplier.id, WINDOW_START, WINDOW_END)

    # (100 accepted + 40 accepted) / (100 + 50 delivered) = 93.33, not the average of 100% and 80%.
    assert quality["score"] == 93.33
    assert quality["accepted_qty"] == "140.0000"
    assert quality["delivered_qty"] == "150.0000"
    assert quality["receipts"] == 2
    assert quality["receipts_with_rejection"] == 1


async def test_a_receipt_rejected_at_inspection_counts_as_nothing_accepted(db):
    tenant = await _tenant(db)
    supplier = await _supplier(db, tenant)
    po = await _po(db, tenant, supplier)
    # The warehouse booked all 100 as good, and the requester then sent them back.
    await _receipt(db, tenant, po, received_at=datetime.now(UTC) - timedelta(days=3),
                   received="100", accepted="100", status="rejected")

    quality = await supplier_performance.quality_metrics(db, tenant.id, supplier.id, WINDOW_START, WINDOW_END)

    assert quality["score"] == 0.0
    assert quality["accepted_qty"] == "0.0000"
    assert quality["delivered_qty"] == "100.0000"
    assert quality["rejected_receipts"] == 1


async def test_a_receipt_still_awaiting_confirmation_is_not_evidence_yet(db):
    tenant = await _tenant(db)
    supplier = await _supplier(db, tenant)
    po = await _po(db, tenant, supplier)
    await _receipt(db, tenant, po, received_at=datetime.now(UTC) - timedelta(days=2), status="received")

    quality = await supplier_performance.quality_metrics(db, tenant.id, supplier.id, WINDOW_START, WINDOW_END)

    assert quality["score"] is None
    assert quality["receipts"] == 0


async def test_confirming_and_rejecting_a_receipt_moves_the_supplier_score(db):
    """The loop itself: the requester's inspection decision is what moves the rating."""
    from app.services import receiving

    tenant = await _tenant(db)
    supplier = await _supplier(db, tenant, quality=70.0)
    # The live rating carries the same evidence floor as the scorecard, so the loop is exercised with
    # enough orders to clear it: three promised orders, one of them rejected at inspection.
    for index in range(4):
        po = await _po(db, tenant, supplier, promised_at=datetime.now(UTC) + timedelta(days=10))
        receipt = await _receipt(db, tenant, po, received_at=datetime.now(UTC) - timedelta(days=6 - index),
                                 received="100", accepted="100", status="received")
        if index == 3:
            await receiving.confirm_receipt(
                db, tenant, receipt, confirmed_by=None,
                checks={"quantity_ok": False, "quality_ok": False, "spec_ok": True},
                comment="Rebar out of tolerance, returned to the supplier.", decision="reject")
        else:
            await receiving.confirm_receipt(
                db, tenant, receipt, confirmed_by=None,
                checks={"quantity_ok": True, "quality_ok": True, "spec_ok": True}, decision="confirm")

    # 300 accepted of 400 delivered: the rejected delivery moved the number. Four orders because a
    # rejected delivery never completes an order, so it cannot itself clear the order floor.
    assert float(supplier.rating_quality_derived) == 75.0
    assert float(supplier.rating_quality) == 75.0
    trail = (await db.execute(
        select(AuditLog).where(AuditLog.tenant_id == tenant.id,
                               AuditLog.action == "supplier.performance.recomputed",
                               AuditLog.entity_id == supplier.id)
        .order_by(AuditLog.created_at.desc()).limit(1)
    )).scalar_one()
    assert trail.after["receipts"] == 4
    assert trail.after["below_floor"] is False
    assert "rejected" in trail.after["reason"]


async def test_the_live_rating_obeys_the_evidence_floor_too(db):
    """One accepted delivery must not read as 100 on the supplier card, the sort or agent ranking."""
    from app.services import receiving

    tenant = await _tenant(db)
    supplier = await _supplier(db, tenant, quality=60.0)
    po = await _po(db, tenant, supplier, promised_at=datetime.now(UTC) + timedelta(days=10))
    receipt = await _receipt(db, tenant, po, received_at=datetime.now(UTC) - timedelta(days=2),
                             received="1", accepted="1", status="received")
    await receiving.confirm_receipt(db, tenant, receipt, confirmed_by=None,
                                    checks={"quantity_ok": True, "quality_ok": True, "spec_ok": True},
                                    decision="confirm")

    assert supplier.rating_quality_derived is None
    assert float(supplier.rating_quality) == 60.0


async def test_a_manual_quality_rating_is_not_silently_overwritten_by_a_receipt(db):
    """An override in force survives a delivery: the measured figure is reported beside it."""
    tenant = await _tenant(db)
    supplier = await _supplier(db, tenant, quality=55.0)
    await _delivered_orders(db, tenant, supplier, count=3, promised_offset_days=-6,
                            delivered_offset_days=-3)

    applied = await supplier_performance.set_quality_override(
        db, tenant, supplier, value=91.0, reason="Recovered after a documented quality programme.",
        actor_id=None, actor_label="buyer@nile.example.com",
    )
    assert applied["ok"] is True

    await supplier_performance.recompute_quality(db, tenant, supplier, reason="receipt after override")

    assert float(supplier.rating_quality_override) == 91.0
    assert float(supplier.rating_quality_derived) == 100.0
    assert supplier_performance.effective_quality(supplier) == 91.0
    assert supplier_performance.quality_view(supplier)["source"] == "override"


# ------------------------------------------------------------------ OTIF
async def test_on_time_in_full_scores_a_complete_delivery_that_met_the_promise(db):
    tenant = await _tenant(db)
    supplier = await _supplier(db, tenant)
    promised = datetime.now(UTC) - timedelta(days=5)
    po = await _po(db, tenant, supplier, promised_at=promised)
    await _receipt(db, tenant, po, received_at=promised - timedelta(days=1))

    otif = await supplier_performance.otif_metrics(db, tenant.id, supplier.id, WINDOW_START, WINDOW_END)

    assert otif["score"] == 100.0
    assert otif["orders_measured"] == 1
    assert otif["otif_orders"] == 1


async def test_a_late_delivery_scores_zero_and_says_how_late(db):
    tenant = await _tenant(db)
    supplier = await _supplier(db, tenant)
    promised = datetime.now(UTC) - timedelta(days=10)
    po = await _po(db, tenant, supplier, promised_at=promised)
    await _receipt(db, tenant, po, received_at=promised + timedelta(days=4))

    otif = await supplier_performance.otif_metrics(db, tenant.id, supplier.id, WINDOW_START, WINDOW_END)

    assert otif["score"] == 0.0
    assert otif["orders"][0]["on_time"] is False
    assert otif["orders"][0]["in_full"] is True
    assert otif["orders"][0]["days_late"] == 4


async def test_a_short_delivery_is_not_in_full_even_when_it_arrived_on_time(db):
    tenant = await _tenant(db)
    supplier = await _supplier(db, tenant)
    promised = datetime.now(UTC) - timedelta(days=4)
    po = await _po(db, tenant, supplier, promised_at=promised, quantity="100")
    await _receipt(db, tenant, po, received_at=promised - timedelta(days=1),
                   received="100", accepted="60", rejected="40")

    otif = await supplier_performance.otif_metrics(db, tenant.id, supplier.id, WINDOW_START, WINDOW_END)

    assert otif["score"] == 0.0
    assert otif["orders"][0]["in_full"] is False
    assert otif["in_full_orders"] == 0


async def test_an_early_complete_delivery_is_measured_even_if_the_promise_is_next_week(db):
    """A delivery that arrived today counts today, whatever date the supplier promised."""
    tenant = await _tenant(db)
    supplier = await _supplier(db, tenant)
    po = await _po(db, tenant, supplier, promised_at=datetime.now(UTC) + timedelta(days=7))
    await _receipt(db, tenant, po, received_at=datetime.now(UTC) - timedelta(days=1))

    otif = await supplier_performance.otif_metrics(db, tenant.id, supplier.id, WINDOW_START, WINDOW_END)

    assert otif["orders_measured"] == 1
    assert otif["score"] == 100.0


async def test_an_order_promised_and_completed_outside_the_period_is_not_measured(db):
    tenant = await _tenant(db)
    supplier = await _supplier(db, tenant)
    po = await _po(db, tenant, supplier, promised_at=datetime.now(UTC) - timedelta(days=200))
    await _receipt(db, tenant, po, received_at=datetime.now(UTC) - timedelta(days=199))

    otif = await supplier_performance.otif_metrics(db, tenant.id, supplier.id, WINDOW_START, WINDOW_END)

    assert otif["orders_measured"] == 0
    assert otif["score"] is None


async def test_an_order_with_no_promise_is_unmeasured_not_assumed_on_time(db):
    tenant = await _tenant(db)
    supplier = await _supplier(db, tenant)
    po = await _po(db, tenant, supplier, promised_at=None)
    await _receipt(db, tenant, po, received_at=datetime.now(UTC) - timedelta(days=2))

    otif = await supplier_performance.otif_metrics(db, tenant.id, supplier.id, WINDOW_START, WINDOW_END)

    assert otif["score"] is None
    assert otif["orders_measured"] == 0
    assert otif["orders_without_promised_date"] == 1


async def test_the_grace_period_comes_from_the_tenant_setting(db):
    tenant = await _tenant(db)
    supplier = await _supplier(db, tenant)
    promised = datetime.now(UTC) - timedelta(days=10)
    po = await _po(db, tenant, supplier, promised_at=promised)
    await _receipt(db, tenant, po, received_at=promised + timedelta(days=2))

    strict = await supplier_performance.otif_metrics(db, tenant.id, supplier.id, WINDOW_START, WINDOW_END,
                                                     grace_days=0)
    lenient = await supplier_performance.otif_metrics(db, tenant.id, supplier.id, WINDOW_START, WINDOW_END,
                                                      grace_days=3)

    assert strict["score"] == 0.0
    assert lenient["score"] == 100.0


# ------------------------------------------------------------------ invoice accuracy
async def test_invoice_accuracy_reads_the_recorded_three_way_match(db):
    tenant = await _tenant(db)
    supplier = await _supplier(db, tenant)
    po = await _po(db, tenant, supplier, promised_at=datetime.now(UTC) - timedelta(days=5),
                   quantity="100", unit_price="100")
    await _receipt(db, tenant, po, received_at=datetime.now(UTC) - timedelta(days=4))

    clean = await invoicing.create_invoice(
        db, tenant, po, number=unique("INV-PERF"), received_by=None,
        lines=[{"line_no": 1, "quantity": "60", "unit_price": "100"}], tax_amount="0",
        invoice_date=datetime.now(UTC) - timedelta(days=3),
    )
    assert clean["status"] == "matched"
    assert clean["match"]["status"] == "matched"

    wrong_price = await invoicing.create_invoice(
        db, tenant, po, number=unique("INV-PERF"), received_by=None,
        lines=[{"line_no": 1, "quantity": "40", "unit_price": "110"}], tax_amount="0",
        invoice_date=datetime.now(UTC) - timedelta(days=2),
    )
    assert wrong_price["status"] == "mismatched"
    assert wrong_price["match"]["status"] == "mismatch"

    accuracy = await supplier_performance.invoice_accuracy_metrics(
        db, tenant.id, supplier.id, WINDOW_START, WINDOW_END)

    assert accuracy["invoices_measured"] == 2
    assert accuracy["invoices_matched"] == 1
    assert accuracy["score"] == 50.0
    assert accuracy["issue_counts"] == {"PRICE_VARIANCE": 1}


async def test_an_invoice_never_matched_is_not_counted_either_way(db):
    tenant = await _tenant(db)
    supplier = await _supplier(db, tenant)
    po = await _po(db, tenant, supplier, promised_at=None)
    db.add(SupplierInvoice(tenant_id=tenant.id, po_id=po.id, supplier_id=supplier.id,
                           number=unique("INV-PERF"), currency="EGP", subtotal=Decimal("10"),
                           total=Decimal("10"), invoice_date=datetime.now(UTC) - timedelta(days=1),
                           status="received", lines=[], match_result={}))
    await db.flush()

    accuracy = await supplier_performance.invoice_accuracy_metrics(
        db, tenant.id, supplier.id, WINDOW_START, WINDOW_END)

    assert accuracy["score"] is None
    assert accuracy["invoices_measured"] == 0
    assert accuracy["invoices_unchecked"] == 1


# ------------------------------------------------------------------ the scorecard
async def test_the_composite_is_the_weighted_mean_of_the_metrics_that_have_data(db):
    tenant = await _tenant(db)
    supplier = await _supplier(db, tenant)
    # Three promised orders, all late: enough evidence to score, OTIF 0, quality 100.
    await _delivered_orders(db, tenant, supplier, count=3, promised_offset_days=-6,
                            delivered_offset_days=-1)

    card = await supplier_performance.scorecard(db, tenant, supplier,
                                                period_start=WINDOW_START, period_end=WINDOW_END)

    assert card["metrics"]["quality"]["score"] == 100.0
    assert card["metrics"]["otif"]["score"] == 0.0
    assert card["metrics"]["invoice_accuracy"]["score"] is None
    assert card["evidence"]["meets_floor"] is True
    # quality 0.40 of 100 + otif 0.40 of 0, renormalised over 0.80 of weight.
    assert card["score"] == 50.0
    assert card["weights_applied"]["invoice_accuracy"] is None
    assert card["definitions"]["otif"].startswith("Percentage of purchase orders")


async def test_a_supplier_with_no_evidence_scores_none_not_zero(db):
    tenant = await _tenant(db)
    supplier = await _supplier(db, tenant)

    card = await supplier_performance.scorecard(db, tenant, supplier,
                                                period_start=WINDOW_START, period_end=WINDOW_END)

    assert card["score"] is None
    assert all(card["metrics"][name]["score"] is None for name in supplier_performance.COMPONENTS)


async def test_weights_come_from_the_tenant_settings(db):
    tenant = await _tenant(db)
    supplier = await _supplier(db, tenant)
    await _delivered_orders(db, tenant, supplier, count=3, promised_offset_days=-6,
                            delivered_offset_days=-1)
    tenant.settings = {**(tenant.settings or {}),
                       "supplier_performance": {"weights": {"quality": 3, "otif": 1, "invoice_accuracy": 1}}}
    await db.flush()

    card = await supplier_performance.scorecard(db, tenant, supplier,
                                                period_start=WINDOW_START, period_end=WINDOW_END)

    # (100 x 3 + 0 x 1) / 4, with the invoice weight dropped because there is no invoice data.
    assert card["weights"]["quality"] == 3.0
    assert card["score"] == 75.0
    tenant.settings = {key: value for key, value in (tenant.settings or {}).items()
                       if key != "supplier_performance"}
    await db.flush()


async def test_the_scorecard_measures_the_period_asked_for(db):
    tenant = await _tenant(db)
    supplier = await _supplier(db, tenant)
    old_po = await _po(db, tenant, supplier, promised_at=None)
    await _receipt(db, tenant, old_po, received_at=datetime.now(UTC) - timedelta(days=200),
                   received="100", accepted="10", rejected="90")
    fresh_po = await _po(db, tenant, supplier, promised_at=None)
    await _receipt(db, tenant, fresh_po, received_at=datetime.now(UTC) - timedelta(days=3),
                   received="100", accepted="100")

    recent = await supplier_performance.scorecard(db, tenant, supplier,
                                                  period_start=WINDOW_START, period_end=WINDOW_END)
    lifetime = await supplier_performance.scorecard(
        db, tenant, supplier, period_start=datetime.now(UTC) - timedelta(days=400),
        period_end=WINDOW_END)

    assert recent["metrics"]["quality"]["score"] == 100.0
    assert lifetime["metrics"]["quality"]["score"] == 55.0  # 110 accepted of 200 delivered


# ------------------------------------------------------------------ the periodic review
async def test_a_review_records_the_period_it_judged_without_touching_the_live_rating(db):
    tenant = await _tenant(db)
    supplier = await _supplier(db, tenant)
    old_po = await _po(db, tenant, supplier, promised_at=None)
    await _receipt(db, tenant, old_po, received_at=datetime.now(UTC) - timedelta(days=200),
                   received="100", accepted="0", rejected="100")
    await _delivered_orders(db, tenant, supplier, count=3, promised_offset_days=-9,
                            delivered_offset_days=-2)

    result = await supplier_performance.record_review(
        db, tenant, supplier, period_start=WINDOW_START, period_end=WINDOW_END,
        decision="approved", notes="Recovered: the last delivery was clean.",
        reviewer_id=None, reviewer_label="buyer@nile.example.com",
    )

    assert result["ok"] is True
    review = result["review"]
    assert review["decision"] == "approved"
    # The review stores the arithmetic of the period it judged, not a number of its own: the snapshot
    # must equal the scorecard a buyer would see for the same period.
    assert review["metrics"] == result["scorecard"]["metrics"]
    assert review["score"] == result["scorecard"]["score"]
    # ...and it does not rewrite the live measured rating: a review is a record, not a gate that is
    # weaker than the override it would otherwise bypass.
    assert supplier.rating_quality_derived is None
    stored = (await db.execute(
        select(SupplierPerformanceReview).where(SupplierPerformanceReview.supplier_id == supplier.id)
    )).scalar_one()
    assert stored.reviewer_label == "buyer@nile.example.com"
    assert stored.period_start == WINDOW_START
    actions = [row.action for row in (await db.execute(
        select(AuditLog).where(AuditLog.tenant_id == tenant.id, AuditLog.entity_id == supplier.id)
    )).scalars().all()]
    assert "supplier.review.recorded" in actions


async def test_the_same_period_cannot_be_reviewed_twice(db):
    tenant = await _tenant(db)
    supplier = await _supplier(db, tenant)
    await _delivered_orders(db, tenant, supplier)
    first = await supplier_performance.record_review(
        db, tenant, supplier, period_start=WINDOW_START, period_end=WINDOW_END, decision="watch",
        notes="", reviewer_id=None, reviewer_label="buyer@nile.example.com")
    assert first["ok"] is True

    second = await supplier_performance.record_review(
        db, tenant, supplier, period_start=WINDOW_START, period_end=WINDOW_END, decision="approved",
        notes="", reviewer_id=None, reviewer_label="buyer@nile.example.com")

    assert second["ok"] is False
    assert second["review_id"] == first["review"]["id"]


# ------------------------------------------------------------------ the manual override
async def test_an_override_needs_a_reason_and_lands_in_the_audit_chain(db):
    tenant = await _tenant(db)
    supplier = await _supplier(db, tenant)

    refused = await supplier_performance.set_quality_override(
        db, tenant, supplier, value=90, reason="because", actor_id=None, actor_label="buyer")
    assert refused["ok"] is False
    assert "reason" in refused["error"]

    applied = await supplier_performance.set_quality_override(
        db, tenant, supplier, value=90, reason="Certified line restarted; audit report attached.",
        actor_id=None, actor_label="buyer@nile.example.com")
    assert applied["ok"] is True
    row = (await db.execute(
        select(AuditLog).where(AuditLog.tenant_id == tenant.id,
                               AuditLog.action == "supplier.quality.overridden",
                               AuditLog.entity_id == supplier.id)
    )).scalar_one()
    assert row.after["reason"] == "Certified line restarted; audit report attached."
    assert row.actor_label == "buyer@nile.example.com"

    cleared = await supplier_performance.clear_quality_override(
        db, tenant, supplier, reason="Measured figure is trustworthy again", actor_id=None,
        actor_label="buyer@nile.example.com")
    assert cleared["ok"] is True
    assert supplier.rating_quality_override is None
    # The rating that was in force when the override was set comes back; the cleared 90 does not.
    assert float(supplier.rating_quality) == 60.0
    assert supplier_performance.effective_quality(supplier) == 60.0
    assert supplier.rating_quality_before_override is None


# ------------------------------------------------------------------ regression on the defect
async def test_rate_from_outcomes_no_longer_passes_quality_through(db):
    from app.services.suppliers import rate_from_outcomes

    tenant = await _tenant(db)
    supplier = await _supplier(db, tenant, quality=80.0)

    await rate_from_outcomes(db, tenant, supplier, responded=True, lead_time_days=5, price_index=1.0)

    assert float(supplier.rating_quality) == 80.0
    assert supplier.rating_quality_derived is None
    assert float(supplier.rating_price) == 100.0


# ------------------------------------------------------------------ evidence floor and the blind spots
async def test_one_receipt_does_not_present_as_a_hundred(db):
    """The common case, not the edge case: a new supplier is a supplier with one receipt."""
    tenant = await _tenant(db)
    supplier = await _supplier(db, tenant)
    po = await _po(db, tenant, supplier, promised_at=None)
    await _receipt(db, tenant, po, received_at=datetime.now(UTC) - timedelta(days=2))

    card = await supplier_performance.scorecard(db, tenant, supplier,
                                                period_start=WINDOW_START, period_end=WINDOW_END)

    assert card["metrics"]["quality"]["score"] == 100.0
    assert card["score"] is None
    assert card["evidence"]["meets_floor"] is False
    assert "not enough evidence" in card["evidence"]["sentence"].lower()


async def test_an_unpromised_order_is_reported_as_missing_data_not_hidden(db):
    tenant = await _tenant(db)
    supplier = await _supplier(db, tenant)
    await _delivered_orders(db, tenant, supplier)
    blind = await _po(db, tenant, supplier, promised_at=None)
    await _receipt(db, tenant, blind, received_at=datetime.now(UTC) - timedelta(days=2))

    card = await supplier_performance.scorecard(db, tenant, supplier,
                                                period_start=WINDOW_START, period_end=WINDOW_END)

    assert card["evidence"]["orders_without_promised_date"] == 1
    assert card["evidence"]["orders_in_period"] == 4
    assert "no promised date" in card["evidence"]["sentence"]


async def test_a_voided_invoice_does_not_count_against_the_supplier(db):
    tenant = await _tenant(db)
    supplier = await _supplier(db, tenant)
    po = await _po(db, tenant, supplier, promised_at=None)
    await _receipt(db, tenant, po, received_at=datetime.now(UTC) - timedelta(days=4))
    wrong = await invoicing.create_invoice(
        db, tenant, po, number=unique("INV-PERF"), received_by=None,
        lines=[{"line_no": 1, "quantity": "10", "unit_price": "100"}], tax_amount="0",
        invoice_date=datetime.now(UTC) - timedelta(days=3))
    reissued = await invoicing.create_invoice(
        db, tenant, po, number=unique("INV-PERF"), received_by=None,
        lines=[{"line_no": 1, "quantity": "10", "unit_price": "100"}], tax_amount="0",
        invoice_date=datetime.now(UTC) - timedelta(days=3))
    wrong_row = await db.get(SupplierInvoice, wrong["invoice_id"])
    await invoicing.void_invoice(db, tenant, wrong_row, actor_id=None, reason="Wrong price, reissued")
    assert reissued["match"]["status"] == "matched"

    accuracy = await supplier_performance.invoice_accuracy_metrics(
        db, tenant.id, supplier.id, WINDOW_START, WINDOW_END)

    assert accuracy["invoices_voided"] == 1
    assert accuracy["invoices_measured"] == 1
    assert accuracy["score"] == 100.0


async def test_invoice_accuracy_reads_the_first_match_not_the_latest(db):
    """Billing before anything was received stays on the record after the approval flow re-runs it."""
    tenant = await _tenant(db)
    supplier = await _supplier(db, tenant)
    po = await _po(db, tenant, supplier, promised_at=None, quantity="100", unit_price="100")
    early = await invoicing.create_invoice(
        db, tenant, po, number=unique("INV-PERF"), received_by=None,
        lines=[{"line_no": 1, "quantity": "50", "unit_price": "100"}], tax_amount="0",
        invoice_date=datetime.now(UTC) - timedelta(days=3))
    assert early["match"]["status"] == "incomplete"
    await _receipt(db, tenant, po, received_at=datetime.now(UTC) - timedelta(days=2))

    row = await db.get(SupplierInvoice, early["invoice_id"])
    rematched = await invoicing.compute_match(db, tenant, row)
    assert rematched["status"] == "matched"
    assert row.first_match_status == "incomplete"

    accuracy = await supplier_performance.invoice_accuracy_metrics(
        db, tenant.id, supplier.id, WINDOW_START, WINDOW_END)

    # Billed before the requester confirmed the receipt is the normal order of events, so it is
    # reported rather than scored: the supplier was prompt, not wrong.
    assert accuracy["invoices_measured"] == 0
    assert accuracy["score"] is None
    assert accuracy["invoices_billed_before_confirmation"] == 1


async def test_a_review_over_a_period_with_no_evidence_is_refused(db):
    tenant = await _tenant(db)
    supplier = await _supplier(db, tenant)

    result = await supplier_performance.record_review(
        db, tenant, supplier, period_start=WINDOW_START, period_end=WINDOW_END, decision="approved",
        notes="", reviewer_id=None, reviewer_label="buyer@nile.example.com")

    assert result["ok"] is False
    assert "no evidence" in result["error"]


async def test_an_order_with_goods_booked_cannot_move_its_delivery_promise(db):
    from app.services import receiving

    tenant = await _tenant(db)
    supplier = await _supplier(db, tenant)
    promised = datetime.now(UTC) - timedelta(days=9)
    po = await _po(db, tenant, supplier, promised_at=promised, status="partially_received")
    await _receipt(db, tenant, po, received_at=datetime.now(UTC) - timedelta(days=2),
                   received="40", accepted="40")

    result = await receiving.mark_in_transit(db, tenant, po, actor_id=None, carrier="Nile",
                                             expected_at=datetime.now(UTC) + timedelta(days=5))

    assert result["ok"] is False
    assert po.promised_at == promised


async def test_a_voided_invoice_that_was_wrong_still_counts_against_the_supplier(db):
    """Bill wrong, get it voided, reissue correctly: the metric must still see the error."""
    tenant = await _tenant(db)
    supplier = await _supplier(db, tenant)
    po = await _po(db, tenant, supplier, promised_at=None, quantity="100", unit_price="100")
    await _receipt(db, tenant, po, received_at=datetime.now(UTC) - timedelta(days=4))
    wrong = await invoicing.create_invoice(
        db, tenant, po, number=unique("INV-PERF"), received_by=None,
        lines=[{"line_no": 1, "quantity": "10", "unit_price": "140"}], tax_amount="0",
        invoice_date=datetime.now(UTC) - timedelta(days=3))
    assert wrong["match"]["status"] == "mismatch"
    row = await db.get(SupplierInvoice, wrong["invoice_id"])
    await invoicing.void_invoice(db, tenant, row, actor_id=None, reason="Wrong price, reissued")
    fixed = await invoicing.create_invoice(
        db, tenant, po, number=unique("INV-PERF"), received_by=None,
        lines=[{"line_no": 1, "quantity": "10", "unit_price": "100"}], tax_amount="0",
        invoice_date=datetime.now(UTC) - timedelta(days=2))
    assert fixed["match"]["status"] == "matched"

    accuracy = await supplier_performance.invoice_accuracy_metrics(
        db, tenant.id, supplier.id, WINDOW_START, WINDOW_END)

    assert accuracy["invoices_voided"] == 1
    assert accuracy["invoices_measured"] == 2
    assert accuracy["score"] == 50.0
    # The first run's issue list is not stored, so the code says what is known: it was mismatched when
    # it arrived, whatever the latest run says after the rematch.
    assert accuracy["issue_counts"] == {"VOIDED_AFTER_MISMATCH": 1}


async def test_a_rating_written_while_an_override_was_in_force_cannot_launder_it_back(db):
    from app.services.suppliers import update_ratings

    tenant = await _tenant(db)
    supplier = await _supplier(db, tenant, quality=40.0)
    await supplier_performance.set_quality_override(
        db, tenant, supplier, value=95, reason="Certified restart, report attached.", actor_id=None,
        actor_label="buyer")
    # A price edit made while the override is in force writes a history row carrying 95.
    await update_ratings(db, tenant, supplier, price=70, source="manual")

    cleared = await supplier_performance.clear_quality_override(
        db, tenant, supplier, reason="Measured figure is trustworthy again", actor_id=None,
        actor_label="buyer")

    assert cleared["ok"] is True
    assert float(supplier.rating_quality) == 40.0
    assert supplier_performance.effective_quality(supplier) == 40.0


async def test_a_period_below_the_floor_can_still_be_reviewed(db):
    """Two measured orders are evidence, just not enough to score: the review records the counts."""
    tenant = await _tenant(db)
    supplier = await _supplier(db, tenant)
    await _delivered_orders(db, tenant, supplier, count=2, promised_offset_days=-6,
                            delivered_offset_days=-1)

    result = await supplier_performance.record_review(
        db, tenant, supplier, period_start=WINDOW_START, period_end=WINDOW_END, decision="watch",
        notes="Small volume; watching.", reviewer_id=None, reviewer_label="buyer@nile.example.com")

    assert result["ok"] is True
    assert result["review"]["score"] is None
    assert result["review"]["metrics"]["quality"]["receipts"] == 2


async def test_a_wrong_invoice_billed_before_confirmation_still_counts(db):
    """Billing early is promptness; billing early *and* wrong is an error and must be seen."""
    tenant = await _tenant(db)
    supplier = await _supplier(db, tenant)
    po = await _po(db, tenant, supplier, promised_at=None, quantity="100", unit_price="100")
    early = await invoicing.create_invoice(
        db, tenant, po, number=unique("INV-PERF"), received_by=None,
        lines=[{"line_no": 1, "quantity": "100", "unit_price": "140"}], tax_amount="0",
        invoice_date=datetime.now(UTC) - timedelta(days=2))
    assert early["match"]["status"] == "incomplete"
    assert {issue["code"] for issue in early["match"]["issues"]} >= {"NO_CONFIRMED_RECEIPT", "PRICE_VARIANCE"}

    accuracy = await supplier_performance.invoice_accuracy_metrics(
        db, tenant.id, supplier.id, WINDOW_START, WINDOW_END)

    # The receipt-dependent code is set aside; the price variance is not.
    assert accuracy["invoices_measured"] == 1
    assert accuracy["score"] == 0.0
    assert accuracy["issue_counts"] == {"PRICE_VARIANCE": 1}
    assert accuracy["invoices_billed_before_confirmation"] == 0


async def test_the_live_floor_ignores_orders_promised_outside_the_window(db):
    """The live rating and the scorecard must agree on which orders count."""
    from app.services import receiving

    tenant = await _tenant(db)
    supplier = await _supplier(db, tenant, quality=60.0)
    # Three orders promised two years ago and never delivered: not evidence about this year.
    for _ in range(3):
        await _po(db, tenant, supplier, promised_at=datetime.now(UTC) - timedelta(days=730))
    # Two clean receipts on unpromised orders last month.
    for _ in range(2):
        po = await _po(db, tenant, supplier, promised_at=None)
        receipt = await _receipt(db, tenant, po, received_at=datetime.now(UTC) - timedelta(days=10),
                                 received="10", accepted="10", status="received")
        await receiving.confirm_receipt(db, tenant, receipt, confirmed_by=None,
                                        checks={"quantity_ok": True, "quality_ok": True, "spec_ok": True},
                                        decision="confirm")

    card = await supplier_performance.scorecard(db, tenant, supplier,
                                                period_start=WINDOW_START, period_end=WINDOW_END)

    assert card["evidence"]["orders_measured"] == 0
    assert card["score"] is None
    assert supplier.rating_quality_derived is None
    assert float(supplier.rating_quality) == 60.0


async def test_a_staggered_delivery_invoice_is_promptness_not_a_supplier_error(db):
    """Two lines, one confirmed: the buyer's confirmation queue is not the supplier's fault."""
    tenant = await _tenant(db)
    supplier = await _supplier(db, tenant)
    po = PurchaseOrder(
        tenant_id=tenant.id, code=unique("PO-PERF"), rfq_id="", supplier_id=supplier.id,
        amount=Decimal("20000"), currency="EGP", status="partially_received",
        issued_at=datetime.now(UTC) - timedelta(days=20),
        lines=[{"description": "Line one", "quantity": "100", "uom": "t", "unit_price": "100",
                "line_total": "10000"},
               {"description": "Line two", "quantity": "100", "uom": "t", "unit_price": "100",
                "line_total": "10000"}],
    )
    db.add(po)
    await db.flush()
    # Line 1 confirmed, line 2 delivered but still waiting for the requester.
    await _receipt(db, tenant, po, received_at=datetime.now(UTC) - timedelta(days=3),
                   received="100", accepted="100", line_no=1)
    await _receipt(db, tenant, po, received_at=datetime.now(UTC) - timedelta(days=2),
                   received="100", accepted="100", line_no=2, status="received")

    invoice = await invoicing.create_invoice(
        db, tenant, po, number=unique("INV-PERF"), received_by=None,
        lines=[{"line_no": 1, "quantity": "100", "unit_price": "100"},
               {"line_no": 2, "quantity": "100", "unit_price": "100"}], tax_amount="0",
        invoice_date=datetime.now(UTC) - timedelta(days=1))
    assert invoice["match"]["status"] == "mismatch"  # only because line 2 is unconfirmed

    accuracy = await supplier_performance.invoice_accuracy_metrics(
        db, tenant.id, supplier.id, WINDOW_START, WINDOW_END)

    assert accuracy["invoices_billed_before_confirmation"] == 1
    assert accuracy["invoices_measured"] == 0
    assert accuracy["score"] is None
    assert accuracy["issue_counts"] == {}


async def test_the_live_floor_and_the_scorecard_agree_on_partial_deliveries(db):
    """The card a buyer scans and the scorecard must never answer differently on the same day."""
    from app.services import receiving

    tenant = await _tenant(db)
    supplier = await _supplier(db, tenant, quality=60.0)
    # Three orders promised two years ago, still short, each with a confirmed partial delivery last
    # month: a confirmed receipt is not a completed order.
    for _ in range(3):
        old = await _po(db, tenant, supplier, promised_at=datetime.now(UTC) - timedelta(days=730),
                        quantity="100")
        partial = await _receipt(db, tenant, old, received_at=datetime.now(UTC) - timedelta(days=10),
                                 received="40", accepted="40", status="received")
        await receiving.confirm_receipt(db, tenant, partial, confirmed_by=None,
                                        checks={"quantity_ok": True, "quality_ok": True, "spec_ok": True},
                                        decision="confirm")
    for _ in range(2):
        po = await _po(db, tenant, supplier, promised_at=None)
        done = await _receipt(db, tenant, po, received_at=datetime.now(UTC) - timedelta(days=5),
                              received="10", accepted="10", status="received")
        await receiving.confirm_receipt(db, tenant, done, confirmed_by=None,
                                        checks={"quantity_ok": True, "quality_ok": True, "spec_ok": True},
                                        decision="confirm")

    card = await supplier_performance.scorecard(db, tenant, supplier,
                                                period_start=WINDOW_START, period_end=WINDOW_END)

    # Both surfaces say the same thing: nothing here is measurable as a promise was never recorded,
    # and the confirmed partials are not completed orders.
    assert card["evidence"]["orders_measured"] == 0
    assert card["evidence"]["orders_without_promised_date"] == 2
    assert card["score"] is None
    assert supplier.rating_quality_derived is None
    assert float(supplier.rating_quality) == 60.0
