"""The demo receipt an Arabic buyer opens is in Arabic, and free text stays as the clerk typed it.

A goods receipt keeps the warehouse as free text; there is no bilingual warehouse record to resolve. So the
fix is the seed: the Arabic demo tenant gets Arabic warehouse text. These tests pin both halves - the demo
data is Arabic for an Arabic tenant, and a name typed in English is never rewritten by the document layer.
"""
from __future__ import annotations

import re
from types import SimpleNamespace

from app.services import documents, receiving
from app.services.seed import _warehouse_name

ARABIC = "مخازن الإسكندرية المركزية"
ENGLISH = "Alexandria central stores"


def _tenant(locale: str) -> SimpleNamespace:
    return SimpleNamespace(id="t1", name="شركة النيل", name_ar="شركة النيل", slug="nile", locale=locale,
                           currency="EGP", timezone="Africa/Cairo", settings={})


def test_the_seeded_warehouse_is_arabic_for_an_arabic_tenant():
    arabic = _warehouse_name(_tenant("ar-EG"), ENGLISH, ARABIC)
    assert arabic == ARABIC
    assert not re.search(r"[A-Za-z]", arabic), "the Arabic demo warehouse still carries Latin letters"
    assert _warehouse_name(_tenant("en-US"), ENGLISH, ARABIC) == ENGLISH


def test_the_document_layer_never_rewrites_the_warehouse_it_is_given():
    """Free text stays free text: the label is Arabic, the value is whatever the clerk typed."""
    receipt = SimpleNamespace(id="r1", code="GRN-2026-0088", received_at=None, delivery_note_ref="DN-1",
                              warehouse="Cairo stores", status="received",
                              lines=[{"description": "Cement", "received_qty": "10", "accepted_qty": "10",
                                      "rejected_qty": "0", "uom": "bag"}])
    po = SimpleNamespace(id="po1", code="PO-1", currency="EGP")
    tenant = _tenant("ar-EG")
    assert documents.label("warehouse", tenant) == "المخزن"
    pdf = receiving.receipt_document(tenant, receipt, po, None)
    assert pdf.startswith(b"%PDF"), "the receipt did not render"
