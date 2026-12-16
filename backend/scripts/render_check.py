"""Render the invoice and the receipt from the current tree so a human can look at the page.

Two defects were found by looking rather than by testing: a total column that truncated a large number,
and an English warehouse string inside an Arabic document. This script builds both documents with the
awkward data - a seven-figure total, a long supplier name, a warehouse name - and writes the PDFs.
"""
from __future__ import annotations

import sys
from datetime import UTC, datetime
from types import SimpleNamespace

sys.path.insert(0, ".")

from app.services import invoicing, receiving  # noqa: E402

OUT = "/downloads"


def tenant(locale: str) -> SimpleNamespace:
    return SimpleNamespace(id="t1", name="شركة النيل للتجارة", name_ar="شركة النيل للتجارة",
                           slug="nile", locale=locale, currency="EGP", timezone="Africa/Cairo",
                           settings={"numerals": "western"}, vat_number="300-123-456",
                           address="١٢ شارع الجلاء، القاهرة")


def po() -> SimpleNamespace:
    return SimpleNamespace(id="po1", code="PO-2026-0042", amount=1_234_567.89, currency="EGP",
                           status="issued", supplier_id="s1")


def supplier() -> SimpleNamespace:
    return SimpleNamespace(id="s1", name="Delta Building Materials Trading Company",
                           name_ar="شركة دلتا لمواد البناء والتجارة")


def invoice() -> SimpleNamespace:
    lines = [
        {"description": "أسمنت بورتلاندي عادي ٥٠ كجم", "quantity": "1200", "uom": "كيس",
         "unit_price": "985.75", "line_total": "1182900.00"},
        {"description": "حديد تسليح ١٢ مم", "quantity": "18", "uom": "طن",
         "unit_price": "2870.44", "line_total": "51667.89"},
    ]
    return SimpleNamespace(id="inv1", number="INV-2026-0107", invoice_date=datetime(2026, 12, 10, tzinfo=UTC),
                           status="matched", currency="EGP", lines=lines, total=1_234_567.89,
                           subtotal=1_234_567.89, tax=0, notes="")


def receipt() -> SimpleNamespace:
    lines = [{"description": "أسمنت بورتلاندي عادي ٥٠ كجم", "received_qty": "1200",
              "accepted_qty": "1190", "rejected_qty": "10", "uom": "كيس"}]
    return SimpleNamespace(id="r1", code="GRN-2026-0088", received_at=datetime(2026, 12, 12, tzinfo=UTC),
                           delivery_note_ref="DN-5521", warehouse="مخازن الإسكندرية المركزية", status="received",
                           lines=lines)


def main() -> None:
    for locale, tag in (("ar-EG", "ar"), ("en-US", "en")):
        t = tenant(locale)
        inv = invoicing.invoice_document(t, invoice(), po(), supplier())
        open(f"{OUT}/check-invoice-{tag}.pdf", "wb").write(inv)
        rec = receiving.receipt_document(t, receipt(), po(), supplier())
        open(f"{OUT}/check-receipt-{tag}.pdf", "wb").write(rec)
        print(f"{tag}: invoice {len(inv)} bytes, receipt {len(rec)} bytes")


if __name__ == "__main__":
    main()
