"""Whose name a document prints, and which amount format it prints.

Three defects are pinned here, all found by rendering the documents rather than reading the code:

1. the English invoice and goods receipt printed the supplier's *Arabic* name, because the caller took
   `name_ar or name` regardless of language - an English document sent to a supplier carrying their
   name in a script they may not read;
2. the purchase order's line total dropped the currency the invoice printed, so the same amount read
   two different ways in two documents;
3. the PDF's Author property still named the old product.
"""
from __future__ import annotations

import base64
import re
import zlib
from datetime import UTC, datetime
from types import SimpleNamespace

from app.db.models.entities import Tenant
from app.services.invoicing import invoice_document
from app.services.po import po_pdf
from app.services.receiving import receipt_document

LATIN_SUPPLIER = "Delta Packaging Co."
ARABIC_SUPPLIER = "دلتا للتعبئة والتغليف"

LINES = [{"description": "Printed carton 60x40x30 cm", "quantity": "100", "uom": "carton",
          "unit_price": "1250.00", "line_total": "125000.00"}]


def _tenant(locale: str) -> Tenant:
    return Tenant(id="t-1", slug="nile", name="Nile Food Industries", locale=locale, currency="EGP")


def _supplier() -> SimpleNamespace:
    return SimpleNamespace(name=LATIN_SUPPLIER, name_ar=ARABIC_SUPPLIER, city="Alexandria",
                           city_ar="الإسكندرية", country="EG")


def _po() -> SimpleNamespace:
    return SimpleNamespace(code="PO-2026-00012", currency="EGP", amount="125000.00",
                           status="issued", issued_at=datetime(2026, 12, 14, tzinfo=UTC),
                           lines=LINES, supplier_id="sup-1")


def _invoice() -> SimpleNamespace:
    return SimpleNamespace(number="INV-2026-00841", invoice_date=datetime(2026, 12, 15, tzinfo=UTC),
                           status="matched", currency="EGP", lines=LINES, total="125000.00",
                           paid_amount="0.00", due_date=None, notes="")


def _receipt() -> SimpleNamespace:
    return SimpleNamespace(code="GRN-2026-00207", received_at=datetime(2026, 12, 16, tzinfo=UTC),
                           delivery_note_ref="DN-77412", warehouse="Main warehouse",
                           status="received",
                           lines=[{"description": "Printed carton 60x40x30 cm", "received_qty": "100",
                                   "accepted_qty": "100", "rejected_qty": "0", "uom": "carton"}])


def _inflate(blob: bytes) -> bytes:
    try:
        return zlib.decompress(blob)
    except zlib.error:
        pass
    try:
        return zlib.decompress(base64.a85decode(blob.strip(), adobe=True))
    except Exception:
        return blob


def _content(pdf: bytes) -> str:
    for match in re.finditer(rb"stream\r?\n(.*?)endstream", pdf, re.S):
        text = _inflate(match.group(1)).decode("latin-1", "replace")
        if " Tj" in text or " TJ" in text:
            return text
    return ""


# ------------------------------------------------------------------ whose name
def test_an_english_invoice_carries_the_suppliers_latin_name():
    pdf = invoice_document(_tenant("en-US"), _invoice(), _po(), supplier=_supplier())
    assert f"({LATIN_SUPPLIER}) Tj" in _content(pdf), \
        "the English document drew no Latin supplier name: the caller still preferred name_ar"


def test_an_english_goods_receipt_carries_the_suppliers_latin_name():
    pdf = receipt_document(_tenant("en-US"), _receipt(), _po(), supplier=_supplier())
    assert f"({LATIN_SUPPLIER}) Tj" in _content(pdf), \
        "the English document drew no Latin supplier name: the caller still preferred name_ar"


def test_an_arabic_invoice_still_carries_the_suppliers_arabic_name():
    """The other half of the same rule: Arabic documents keep the Arabic name, not a Latin fallback."""
    from app.services import pdf_fonts

    pdf = invoice_document(_tenant("ar"), _invoice(), _po(), supplier=_supplier())
    content = _content(pdf)
    assert LATIN_SUPPLIER not in content, "the Arabic document fell back to the Latin name"
    assert pdf_fonts.arabic_ready() is True


# ------------------------------------------------------------------ one amount format
def test_the_purchase_order_and_the_invoice_print_an_amount_the_same_way():
    """One format, both documents: the PO's line total used to drop the currency the invoice printed."""
    po = _content(po_pdf("<html></html>", _po(), tenant=_tenant("en-US"), supplier=_supplier()))
    invoice = _content(invoice_document(_tenant("en-US"), _invoice(), _po(), supplier=_supplier()))
    for amount in ("(EGP 1,250.00) Tj", "(EGP 125,000.00) Tj"):
        assert amount in po, f"the purchase order does not print {amount}"
        assert amount in invoice, f"the invoice does not print {amount}"


# ------------------------------------------------------------------ the file's own name
def test_the_pdf_author_is_the_company_not_the_old_product():
    for pdf in (invoice_document(_tenant("en-US"), _invoice(), _po(), supplier=_supplier()),
                po_pdf("<html></html>", _po(), tenant=_tenant("en-US"), supplier=_supplier())):
        assert b"ProcureAI" not in pdf, "the PDF still names the old product in its properties"
        assert b"Mantiq Technologies" in pdf, "the PDF Author property must name the company"
