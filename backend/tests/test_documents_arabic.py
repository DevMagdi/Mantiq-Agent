"""Every document speaks the tenant's language, with one number format and the right reading direction.

The defect this pins: the purchase-order PDF was Arabic while the Excel exports carried English
headers, and an Arabic sheet printed left-to-right reverses the columns a reader expects.
"""
from __future__ import annotations

import io
import re

import openpyxl
from tenant_db import bound_session

from app.db.models.entities import Tenant
from app.services import documents
from app.services.po import po_excel

LATIN = re.compile(r"[A-Za-z]")


def _tenant(locale: str, name: str = "شركة النيل", currency: str = "EGP") -> Tenant:
    return Tenant(id="t-1", slug="nile", name=name, locale=locale, currency=currency)


def _po():
    from datetime import UTC, datetime

    from app.db.models.entities import PurchaseOrder

    return PurchaseOrder(
        id="po-1", tenant_id="t-1", code="PO-2026-00012", rfq_id=None, supplier_id="sup-1",
        amount=12500, currency="EGP", status="issued", issued_at=datetime(2026, 3, 4, tzinfo=UTC),
        lines=[{"description": "أسمنت بورتلاندي 50 كجم", "quantity": "100", "uom": "كيس",
                "unit_price": "125", "line_total": "12500", "line_no": 1}],
    )


def _cells(payload: bytes) -> list[list]:
    workbook = openpyxl.load_workbook(io.BytesIO(payload))
    return [list(row) for row in workbook.active.iter_rows(values_only=True)]


def _headers(rows: list[list]) -> list[str]:
    # The header row is the one that names description/quantity/uom/unit price/line total.
    for row in rows:
        if any(isinstance(cell, str) and cell in
               ("الوصف", "Description") for cell in row):
            return [cell for cell in row if isinstance(cell, str)]
    return []


def test_an_arabic_purchase_order_sheet_has_no_english_header_and_reads_right_to_left():
    tenant = _tenant("ar")
    payload = po_excel(_po(), tenant)
    rows = _cells(payload)
    headers = _headers(rows)
    assert headers and not any(LATIN.search(cell) for cell in headers), headers
    assert "الوصف" in headers and "الإجمالي" not in headers
    workbook = openpyxl.load_workbook(io.BytesIO(payload))
    assert workbook.active.sheet_view.rightToLeft is True
    flat = [cell for row in rows for cell in row if isinstance(cell, str)]
    assert any("أمر شراء PO-2026-00012" in cell for cell in flat), flat[:4]
    assert any("شركة النيل" in cell for cell in flat), flat[:4]


def test_an_english_tenant_still_gets_an_english_sheet_reading_left_to_right():
    tenant = _tenant("en-US", name="Nile Cement")
    payload = po_excel(_po(), tenant)
    rows = _cells(payload)
    headers = _headers(rows)
    assert headers == ["Description", "Quantity", "UOM", "Unit price", "Line total"], headers
    workbook = openpyxl.load_workbook(io.BytesIO(payload))
    assert workbook.active.sheet_view.rightToLeft in (False, None)


def test_numbers_are_formatted_the_same_way_in_every_document():
    arabic, english = _tenant("ar"), _tenant("en")
    assert documents.money("12500", arabic, "EGP") == documents.money("12500", arabic, "EGP")
    assert documents.money("12500", arabic, "EGP") != documents.money("12500", english, "EGP")
    assert "ج.م" in documents.money("12500", arabic, "EGP") or "EGP" in documents.money(
        "12500", arabic, "EGP")
    assert documents.date(None, arabic) == ""


async def test_the_usage_export_speaks_the_tenant_language(client, admin):
    """An export with English headers is the same defect as an English column in a spreadsheet."""
    arabic = await client.get("/api/v1/billing/usage-export", headers=admin["headers"])
    assert arabic.status_code == 200, arabic.text
    first = arabic.text.splitlines()[0].lstrip("\ufeff")
    assert first == "التاريخ,النوع,الكمية,التكلفة بالدولار", first
    assert not LATIN.search(first), first


def test_the_purchase_order_prints_the_arabic_city_and_falls_back_to_the_latin_one():
    """A supplier line must never print an empty city: Arabic when it exists, the stored one otherwise."""
    from app.services.po import render_po_html

    tenant = _tenant("ar")
    po = _po()
    rfq = __import__("types").SimpleNamespace(code="RFQ-2026-00003", incoterm="DAP",
                                              delivery_location="Cairo", payment_terms="Net 30")
    with_arabic = __import__("types").SimpleNamespace(name="Delta Steel", name_ar="مصنع الدلتا",
                                                      city="Cairo", city_ar="القاهرة", country="EG")
    without = __import__("types").SimpleNamespace(name="Delta Steel", name_ar="مصنع الدلتا",
                                                 city="Cairo", city_ar="", country="EG")
    arabic_html = render_po_html(tenant, rfq, with_arabic, po)
    fallback_html = render_po_html(tenant, rfq, without, po)
    # Only the supplier line matters here: the delivery location is free data and stays as stored.
    def supplier_line(html: str) -> str:
        return next(line for line in html.splitlines() if "المورد" in line)

    assert "القاهرة" in supplier_line(arabic_html), supplier_line(arabic_html)
    assert "Cairo" not in supplier_line(arabic_html), supplier_line(arabic_html)
    assert "مصر" in supplier_line(arabic_html), supplier_line(arabic_html)
    assert "Cairo" in supplier_line(fallback_html), supplier_line(fallback_html)
    assert "مصر" in supplier_line(fallback_html), supplier_line(fallback_html)


async def test_the_supplier_portal_message_is_in_the_tenant_language():
    """The portal prints this sentence to a supplier; English prose in an Arabic product is the defect."""
    import uuid

    from sqlalchemy import select

    from app.db.models.entities import Supplier, Tenant
    from app.services.portal import create_portal_token, portal_view

    async with bound_session(slug="nile") as session:
        tenant = (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()
        supplier = Supplier(tenant_id=tenant.id, name=f"Portal {uuid.uuid4().hex[:6]}", status="active",
                            country="EG", city="Cairo", preferred_language="ar")
        session.add(supplier)
        await session.flush()
        await create_portal_token(session, tenant, supplier.id, purpose="profile")
        from app.db.models.entities import SupplierPortalToken
        row = (await session.execute(select(SupplierPortalToken).where(
            SupplierPortalToken.supplier_id == supplier.id))).scalars().first()
        view = await portal_view(session, row.token)
        await session.rollback()
    message = view["message"]
    assert not LATIN.search(message), message


def test_a_client_message_renders_in_both_languages_and_falls_back_to_its_key():
    from app.services import text_catalog

    arabic = text_catalog.message("portal.link_expired", "ar")
    english = text_catalog.message("portal.link_expired", "en")
    assert not LATIN.search(arabic), arabic
    assert english == "This quotation link has expired.", english
    # A key with no translation renders as itself: a visible gap, never English prose.
    assert text_catalog.message("portal.not_a_key", "ar") == "portal.not_a_key"


def test_every_error_code_used_in_the_code_has_a_message_in_both_languages():
    """The failure this prevents: the next code ships as an untranslated token in a customer's face."""
    import pathlib
    import re

    from app.services import text_catalog

    root = pathlib.Path(__file__).resolve().parents[1] / "app"
    used = set()
    for path in root.rglob("*.py"):
        used |= set(re.findall(r'code="([a-z0-9_.]+)"', path.read_text()))
    missing = sorted(key for key in used if key.startswith(("portal.", "invoice.")) and key not in text_catalog.MESSAGES)
    assert not missing, f"these client-facing codes have no message: {missing}"
    for key, entry in text_catalog.MESSAGES.items():
        assert entry.get("ar") and entry.get("en"), key


def test_a_money_column_is_wide_enough_for_its_widest_amount():
    """The defect: a large line total printed as '2,050,000.00 E...' — a truncated number lies."""
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm

    from app.services.documents import _measure, _table_widths

    usable = A4[0] - 36 * mm
    columns = ["الوصف", "الكمية", "الوحدة", "سعر الوحدة", "إجمالي البند"]
    rows = [["حديد تسليح 16 مم عالي المقاومة", "410", "طن", "5,000.00 EGP", "2,050,000.00 EGP"]]
    widths = _table_widths(columns, rows, usable)
    # The drawing reserves 4mm inside each column, so the width must cover the amount plus that gap:
    # measuring without it is what made the old fixed width truncate at 76.5pt.
    for index, cell in enumerate(rows[0]):
        assert widths[index] >= _measure(cell, 8.5) + 4 * mm, (index, cell, widths[index])
    assert sum(widths) <= usable + 0.5, sum(widths)


def test_the_product_name_is_the_one_the_user_chose():
    """'ذكاء المشتريات' is the wrong name for the product: 'المشتريات الذكي' is the user's word."""
    from app.services import documents
    from app.services.po import render_po_html

    wrong = "ذكاء المشتريات"
    for key, entry in documents.LABELS.items():
        assert wrong not in entry.get("ar", ""), key
    tenant = _tenant("ar")
    html = render_po_html(tenant, __import__("types").SimpleNamespace(
        code="RFQ-2026-00003", incoterm="DAP", delivery_location="Cairo", payment_terms="Net 30"),
        __import__("types").SimpleNamespace(name="Delta", name_ar="الدلتا", city="Cairo",
                                            city_ar="القاهرة", country="EG"), _po())
    assert wrong not in html, "the wrong product name is still printed on the document"
    assert "المشتريات الذكي" in html, "the document does not carry the product name"


def test_neither_the_old_arabic_nor_the_old_english_product_name_can_come_back():
    """The product is "نظام المشتريات الذكي" / "Smart Procurement". Both old names must stay gone."""
    import pathlib

    from app.services import documents

    old = ("ذكاء المشتريات", "Procurement Intelligence", "PROCUREMENT INTELLIGENCE")
    for key, entry in documents.LABELS.items():
        for language in ("ar", "en"):
            for phrase in old:
                assert phrase not in entry.get(language, ""), (key, language, phrase)
    # The full name, not the truncation: الذكي agrees with نظام, and the bare "المشتريات الذكي" reads
    # as a grammar error to an Arabic speaker.
    assert documents.label("brand", _tenant("ar")) == "منطق — نظام المشتريات الذكي"
    assert documents.label("brand", _tenant("en")) == "MANTIQ — Smart Procurement"
    # The email footer carries the brand too.
    messaging = (pathlib.Path(__file__).resolve().parents[1] / "app/services/messaging.py").read_text()
    for phrase in old:
        assert phrase not in messaging, phrase
