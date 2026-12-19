"""One place for how a document talks: language, numbers, dates and sheet direction.

Every document the product produces — the purchase-order PDF, the spreadsheets, the exports — takes
its labels, its number format and its reading direction from here. A document in Arabic must carry no
English header, and the same amount must read the same way in the PDF, the spreadsheet and the screen.
"""
from __future__ import annotations

import re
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
    "rfq_document": {"ar": "طلب عرض سعر", "en": "Request for Quotation"},
    "deadline_label": {"ar": "الموعد النهائي", "en": "Deadline"},
    "delivery_label": {"ar": "التسليم", "en": "Delivery"},
    "payment_label": {"ar": "الدفع", "en": "Payment"},
    "buyer_premises": {"ar": "مقر المشتري", "en": "Buyer premises"},
    "tax_note": {"ar": "الضرائب المدرجة تظهر في فاتورة المورد، وليست في هذا الأمر.",
                 "en": "Included taxes are stated on the supplier invoice, not on this order."},
    "approval_note": {"ar": "صدر بعد موافقة بشرية. هذه الوثيقة ليست أمر دفع.",
                      "en": "Issued after human approval. This document is not a payment instruction."},
    # The product's Arabic name in full: الذكي agrees with نظام, so the bare "المشتريات الذكي" reads
    # as a truncation to an Arabic speaker. It is never shortened for space on a document.
    "brand": {"ar": "منطق — نظام المشتريات الذكي", "en": "MANTIQ — Smart Procurement"},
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
    "status_matched": {"ar": "مطابقة", "en": "Matched"},
    "status_confirmed": {"ar": "مؤكد", "en": "Confirmed"},
    "status_received": {"ar": "مستلم", "en": "Received"},
    "status_rejected": {"ar": "مرفوض", "en": "Rejected"},
    "status_issued": {"ar": "صادر", "en": "Issued"},
    "status_cancelled": {"ar": "ملغى", "en": "Cancelled"},
    "status_paid": {"ar": "مدفوع", "en": "Paid"},
    "status_partially_received": {"ar": "مستلم جزئيًا", "en": "Partially received"},
    "status_pending": {"ar": "قيد المراجعة", "en": "Pending"},
    "status_approved": {"ar": "معتمد", "en": "Approved"},
    "metric_period_days": {"ar": "عدد أيام الفترة", "en": "Days in period"},
    "metric_rfqs_total": {"ar": "طلبات عروض", "en": "RFQs"},
    "metric_rfqs_open": {"ar": "طلبات عروض مفتوحة", "en": "Open RFQs"},
    "metric_offers_total": {"ar": "العروض المستلمة", "en": "Offers received"},
    "metric_purchase_orders": {"ar": "أوامر الشراء", "en": "Purchase orders"},
    "metric_purchase_orders_cancelled": {"ar": "أوامر شراء ملغاة", "en": "Cancelled purchase orders"},
    "metric_purchase_orders_total": {"ar": "إجمالي أوامر الشراء", "en": "Purchase orders raised"},
    "metric_pending_approvals": {"ar": "موافقات معلّقة", "en": "Pending approvals"},
    "metric_savings": {"ar": "الوفر", "en": "Savings"},
    "metric_cycle_time_days": {"ar": "زمن الدورة (أيام)", "en": "Cycle time (days)"},
    "metric_supplier_response_rate": {"ar": "نسبة استجابة الموردين", "en": "Supplier response rate"},
    "metric_avg_offers_per_rfq": {"ar": "متوسط العروض لكل طلب", "en": "Average offers per RFQ"},
    "portal_profile_message": {
        "ar": "راجع بيانات شركتك وأكد الفئات التي توردها. أي تعديل يعتمده المشتري قبل أن يؤثر على التوريد.",
        "en": "Review your company profile and confirm the categories you supply. A buyer will approve any change before it affects sourcing.",
    },
    "invoice_note": {"ar": "المبالغ كما وردت في فاتورة المورد.", "en": "Amounts as stated on the supplier's invoice."},
    "receipt_note": {"ar": "الكميات كما استلمها المخزن، والمقبول منها فقط هو ما يُحتسب.", "en": "Quantities as received by the warehouse; only the accepted quantity is counted."},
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


COUNTRY_AR = {"EG": "مصر", "SA": "المملكة العربية السعودية", "AE": "الإمارات", "QA": "قطر",
              "KW": "الكويت", "BH": "البحرين", "OM": "عُمان", "JO": "الأردن", "MA": "المغرب",
              "US": "الولايات المتحدة", "GB": "المملكة المتحدة", "DE": "ألمانيا", "CN": "الصين",
              "TR": "تركيا", "IN": "الهند"}

#: Incoterms stay in Latin on purpose: DAP, FOB and CIF are the terms on the shipping documents, and a
#: translated incoterm is a term the port does not recognise. Do not "fix" this into Arabic.
INCOTERMS_LATIN = frozenset({"EXW", "FCA", "FAS", "FOB", "CFR", "CIF", "CPT", "CIP", "DAP", "DPU", "DDP"})


def country_text(code: str | None, tenant) -> str:  # noqa: ANN001
    """The country in the tenant's language, from a lookup, never a machine translation at render time."""
    if not code:
        return ""
    if language(tenant) == "ar":
        return COUNTRY_AR.get((code or "").upper()[:2], code)
    return code


def payment_terms_text(value: str | None, tenant) -> str:  # noqa: ANN001
    """A structured payment term renders as prose; free text typed by a user is passed through."""
    if not value:
        return ""
    text = value.strip()
    match = re.fullmatch(r"(?i)net\s*(\d{1,3})", text)
    if match and language(tenant) == "ar":
        return f"صافي {match.group(1)} يوم"
    return text


def status_text(value: str, tenant) -> str:  # noqa: ANN001
    """A status code is data, but an English code inside an Arabic document is still English."""
    key = f"status_{(value or '').strip().lower()}"
    return LABELS[key][language(tenant)] if key in LABELS else (value or "")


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


def _measure(text: str, size: float) -> float:
    """The drawn width of a line, measured through the same shaper the page uses."""
    from app.services.pdf_fonts import layout

    return sum(width for _, _, width in layout(str(text), size))


def _table_widths(columns: list[str], rows: list[list[str]], usable: float,
                  padding: float = 17.2) -> list[float]:
    """Column widths that fit the page and fit their content.

    Every column gets what its widest cell needs plus padding. If that overflows the page, the columns
    are scaled down proportionally but never below a floor, and the description column absorbs the
    remainder — a money column keeps enough room for its widest amount, because that is the number a
    reader must be able to read in full.
    """
    count = max(len(columns), 1)
    if count == 1:
        return [usable]
    natural = []
    for index, name in enumerate(columns):
        widest = _measure(name, 7.5)
        for row in rows:
            if index < len(row):
                widest = max(widest, _measure(row[index], 8.5))
        natural.append(widest + padding)
    total = sum(natural)
    if total <= usable:
        # Give the spare room to the first (description) column.
        natural[0] += usable - total
        return natural
    # Too wide: the description column shrinks first (and wraps), the rest keep their measured width,
    # so a money column is never the column that gets squeezed.
    others = sum(natural[1:])
    floor = usable * 0.30
    first = usable - others
    if first >= floor:
        return [first] + natural[1:]
    if others + floor <= usable:
        return [floor] + natural[1:]
    scale = (usable - floor) / others
    return [floor] + [width * scale for width in natural[1:]]


def render_table_pdf(*, tenant, title_key: str, code: str, meta: list[tuple[str, str]],
                     columns: list[str], rows: list[list[str]], total: tuple[str, str] | None = None,
                     notes: list[str] | None = None) -> bytes:
    """A designed one-page document in the tenant's language.

    The band carries the identity, the party and the facts carry the context, the table carries the
    lines, and the total panel carries the number the reader is looking for. The invoice and the goods
    receipt are both built from this, so they share the vocabulary, the number format, the right-to-left
    handling and the look with the purchase order instead of growing their own.
    """
    import io

    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.pdfgen import canvas

    from app.services import pdf_brand as brand

    rtl = is_rtl(tenant)
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4)
    width, height = A4
    left, right = brand.MARGIN, width - brand.MARGIN
    usable = right - left

    pdf.setTitle(f"{label(title_key, tenant)} {code}")
    pdf.setAuthor("MANTIQ Technologies")
    pdf.setSubject(label(title_key, tenant))

    # The party, the status and the number are not rows in the fact list: the party is its own block,
    # the status is the chip in the band, and the number is already the band's own line. An empty value
    # is left out rather than printed as a label with nothing after it.
    party: tuple[str, str] | None = None
    chip = None
    facts: list[tuple[str, str]] = []
    party_keys = {label("supplier", tenant), label("supplier_label", tenant)}
    for name, value in meta:
        value = (value or "").strip()
        if not value:
            continue
        if name in party_keys and party is None:
            party = (name, value)
            continue
        if name == label("status", tenant):
            chip = value
            continue
        if value == (code or "").strip():
            continue
        facts.append((name, value))

    def page_footer() -> None:
        brand.footer(pdf, width, brand=label("brand", tenant), note=label("approval_note", tenant),
                     rtl=rtl)

    def page_break() -> float:
        # every page carries the same frame: the quiet header, and the closing line
        y = brand.continuation(pdf, width, height, brand=label("brand", tenant), code=code, rtl=rtl)
        page_footer()
        return y

    y = brand.band(pdf, width, height, brand=label("brand", tenant), title=label(title_key, tenant),
                   code=code, rtl=rtl, chip=chip)
    page_footer()

    # --- the frame: who the document is with, and the facts that make it checkable
    facts_width = usable * 0.46
    facts_x = left if rtl else right - facts_width
    party_width = usable - facts_width - brand.GUTTER
    party_x = right - party_width if rtl else left
    party_y = y
    if party is not None:
        # the label lines up with the first row of the facts panel, so the two blocks read as one band
        party_y = brand.party_block(pdf, party_x, y - 7.2 * mm, party_width, label=party[0],
                                    value=party[1], rtl=rtl)
    facts_y = brand.facts_block(pdf, facts_x, y, facts_width, facts, rtl=rtl)
    y = min(party_y, facts_y) - 9 * mm

    # --- the lines. Column widths are measured from the content, so the money column keeps room for
    # its widest amount instead of truncating the number the reader came for.
    widths = _table_widths(columns, rows, usable)
    if rtl:
        edges = [(right - sum(widths[:index + 1]), right - sum(widths[:index]))
                 for index in range(len(widths))]
    else:
        edges = [(left + sum(widths[:index]), left + sum(widths[:index + 1]))
                 for index in range(len(widths))]
    aligns = [("right" if rtl else "left") if index == 0 else ("left" if rtl else "right")
              for index in range(len(columns))]
    y = brand.table(pdf, y=y, columns=columns, rows=rows, edges=edges, aligns=aligns, rtl=rtl,
                    page_break=page_break)

    # --- the summary: the total, and the note that explains it. A short document should not leave the
    # total floating in the middle of the page: the block sits just above the footer when there is
    # room, and follows the table when there is not.
    y -= 8 * mm
    block_h, block_bottom = 23 * mm, 30 * mm
    if y - block_h < block_bottom:
        pdf.showPage()
        y = page_break()
    note_list = list(notes or [])
    if total is not None:
        total_width = usable * 0.52
        total_x = left if rtl else right - total_width
        note_width = usable - total_width - brand.GUTTER
        note_x = right - note_width if rtl else left
        brand.total_panel(pdf, total_x, y, total_width, label=total[0], amount=total[1], rtl=rtl)
        if note_list:
            brand.note_panel(pdf, note_x, y, note_width, note_list, rtl=rtl, min_height=23 * mm)
    elif note_list:
        brand.note_panel(pdf, left, y, usable, note_list, rtl=rtl, min_height=20 * mm)

    pdf.showPage()
    pdf.save()
    return buffer.getvalue()
