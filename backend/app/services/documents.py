"""One place for how a document talks: language, numbers, dates and sheet direction.

Every document the product produces — the purchase-order PDF, the spreadsheets, the exports — takes
its labels, its number format and its reading direction from here. A document in Arabic must carry no
English header, and the same amount must read the same way in the PDF, the spreadsheet and the screen.
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from app.services import numbers

# The vocabulary the documents use. English is the fallback, so a missing Arabic label is a visible
# gap in a test rather than a silent English word inside an Arabic document.
LABELS: dict[str, dict[str, str]] = {
    "purchase_order": {"ar": "أمر شراء", "en": "Purchase Order"},
    "supplier": {"ar": "المورد", "en": "Supplier"},
    "date": {"ar": "التاريخ", "en": "Date"},
    "description": {"ar": "الوصف", "en": "Description"},
    "quantity": {"ar": "الكمية", "en": "Quantity"},
    "uom": {"ar": "الوحدة", "en": "UOM"},
    "unit_price": {"ar": "سعر الوحدة", "en": "Unit price"},
    "line_total": {"ar": "إجمالي البند", "en": "Line total"},
    "total": {"ar": "الإجمالي", "en": "Total"},
    "currency": {"ar": "العملة", "en": "Currency"},
    "metric": {"ar": "المؤشر", "en": "Metric"},
    "value": {"ar": "القيمة", "en": "Value"},
    "amount": {"ar": "المبلغ", "en": "Amount"},
    "period": {"ar": "الفترة", "en": "Period"},
    "average_unit_price": {"ar": "متوسط سعر الوحدة", "en": "Average unit price"},
    "samples": {"ar": "عدد العينات", "en": "Samples"},
    "savings": {"ar": "الوفر", "en": "Savings"},
    "spend_by_category": {"ar": "الإنفاق حسب الفئة", "en": "Spend by category"},
    "spend_by_supplier": {"ar": "الإنفاق حسب المورد", "en": "Spend by supplier"},
    "spend_by_plant": {"ar": "الإنفاق حسب الموقع", "en": "Spend by plant"},
    "price_trends": {"ar": "اتجاه الأسعار", "en": "Price trends"},
    "issued": {"ar": "تاريخ الإصدار", "en": "Issued"},
    "tenant_label": {"ar": "المنشأة", "en": "Tenant"},
    "supplier_label": {"ar": "المورد", "en": "Supplier"},
    "rfq_label": {"ar": "طلب عرض", "en": "RFQ"},
    "delivery_label": {"ar": "التسليم", "en": "Delivery"},
    "payment_label": {"ar": "الدفع", "en": "Payment"},
    "buyer_premises": {"ar": "مقر المشتري", "en": "Buyer premises"},
    "tax_note": {"ar": "الضرائب المدرجة تظهر في فاتورة المورد، وليست في هذا الأمر.",
                 "en": "Included taxes are stated on the supplier invoice, not on this order."},
    "approval_note": {"ar": "صدر بعد موافقة بشرية. هذه الوثيقة ليست أمر دفع.",
                      "en": "Issued after human approval. This document is not a payment instruction."},
    "brand": {"ar": "منطق — ذكاء المشتريات", "en": "MANTIQ — PROCUREMENT INTELLIGENCE"},
    "invoice": {"ar": "فاتورة", "en": "Invoice"},
    "goods_receipt": {"ar": "محضر استلام", "en": "Goods Receipt"},
    "invoice_number": {"ar": "رقم الفاتورة", "en": "Invoice number"},
    "receipt_number": {"ar": "رقم المحضر", "en": "Receipt number"},
    "po_number": {"ar": "أمر الشراء", "en": "Purchase order"},
    "received_at": {"ar": "تاريخ الاستلام", "en": "Received on"},
    "received_by": {"ar": "المستلم", "en": "Received by"},
    "delivery_note": {"ar": "إشعار التسليم", "en": "Delivery note"},
    "warehouse": {"ar": "المخزن", "en": "Warehouse"},
    "accepted": {"ar": "المقبول", "en": "Accepted"},
    "rejected": {"ar": "المرفوض", "en": "Rejected"},
    "status": {"ar": "الحالة", "en": "Status"},
}


def language(tenant) -> str:  # noqa: ANN001 - Tenant, kept loose to avoid a circular import
    """The language a document is written in: the tenant's own, Arabic unless it says otherwise."""
    locale = (getattr(tenant, "locale", "") or "").lower()
    return "en" if locale.startswith("en") else "ar"


def is_rtl(tenant) -> bool:  # noqa: ANN001
    return language(tenant) == "ar"


def label(key: str, tenant) -> str:  # noqa: ANN001
    entry = LABELS.get(key)
    if entry is None:
        raise KeyError(f"no document label for {key!r}")
    return entry[language(tenant)]


def money(value, tenant, currency: str | None = None) -> str:  # noqa: ANN001
    """The same formatting the screen uses: one function, one format, everywhere."""
    code = (currency or getattr(tenant, "currency", "EGP") or "EGP").upper()[:3]
    return numbers.fmt_amount(Decimal(str(value or 0)), code, language(tenant))


def date(value: datetime | None, tenant) -> str:  # noqa: ANN001
    if value is None:
        return ""
    return value.strftime("%Y-%m-%d")


def title(key: str, tenant, code: str) -> str:  # noqa: ANN001
    """`أمر شراء PO-2026-00012` / `Purchase Order PO-2026-00012`, with the tenant's name."""
    name = getattr(tenant, "name", "") or ""
    return f"{label(key, tenant)} {code}" + (f" — {name}" if name else "")


def rtl(sheet) -> None:  # noqa: ANN001 - openpyxl worksheet
    """Right-to-left reading direction, so an Arabic sheet is not a mirrored table."""
    if is_rtl_sheet(sheet):
        return
    sheet.sheet_view.rightToLeft = True


def is_rtl_sheet(sheet) -> bool:  # noqa: ANN001
    return bool(sheet.sheet_view.rightToLeft)


def prepare_sheet(sheet, tenant, widths: list[int] | None = None) -> None:  # noqa: ANN001
    """Direction, widths and print setup: a printed Arabic sheet must not clip its columns.

    Without the fit-to-width setting the last column falls off the right of an Arabic sheet when it is
    printed or exported to PDF, because the sheet grows leftwards from the right margin.
    """
    from openpyxl.worksheet.properties import PageSetupProperties

    if is_rtl(tenant):
        rtl(sheet)
    for index, width in enumerate(widths or [], start=1):
        sheet.column_dimensions[chr(64 + index)].width = width
    sheet.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 0
    sheet.page_setup.orientation = "landscape"
