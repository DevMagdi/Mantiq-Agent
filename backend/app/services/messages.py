"""Client-facing messages, by stable key and language.

An error message that reaches a customer is content, not a log line: it is written once here, in both
languages, and rendered at the edge in the language of the tenant it is about. The key is the contract —
an unknown key renders as itself, never as English prose, so a missing translation is visible instead of
silently English.
"""
from __future__ import annotations

MESSAGES: dict[str, dict[str, str]] = {
    "portal.link_invalid": {
        "ar": "رابط عرض السعر غير صالح.",
        "en": "This quotation link is not valid.",
    },
    "portal.link_expired": {
        "ar": "انتهت صلاحية رابط عرض السعر.",
        "en": "This quotation link has expired.",
    },
    "portal.link_unavailable": {
        "ar": "رابط عرض السعر لم يعد متاحًا.",
        "en": "This quotation link is no longer available.",
    },
    "portal.rfq_closed": {
        "ar": "طلب عرض السعر مغلق.",
        "en": "This request for quotation is closed.",
    },
    "portal.currency_unsupported": {
        "ar": "العملة غير مدعومة.",
        "en": "Unsupported currency.",
    },
    "portal.no_priced_lines": {
        "ar": "أرسل بندًا واحدًا على الأقل بسعر.",
        "en": "Submit at least one priced line.",
    },
    "portal.no_positive_price": {
        "ar": "يجب أن يكون لبند واحد على الأقل سعر موجب.",
        "en": "At least one line must have a positive unit price.",
    },
    "portal.profile_invalid": {
        "ar": "رابط بوابة المورد غير صالح.",
        "en": "This portal link is not valid.",
    },
    "po_send_subject": {
        "ar": "أمر شراء {code}",
        "en": "Purchase order {code}",
    },
    "po_send_body": {
        "ar": "تحية طيبة،\n\nمرفق أمر الشراء {code} من {tenant}. يرجى تأكيد الاستلام.\n\nمع التقدير،\n{tenant}",
        "en": "Dear supplier,\n\nAttached is purchase order {code} from {tenant}. Please confirm receipt.\n\nBest regards,\n{tenant}",
    },
    "invoice.void_needs_reason": {
        "ar": "إلغاء الفاتورة يحتاج سببًا.",
        "en": "Voiding an invoice needs a reason.",
    },
    "invoice.void_paid": {
        "ar": "هذه الفاتورة عليها مدفوعات. اعكس المدفوعات قبل إلغائها.",
        "en": "This invoice has payments against it. Reverse the payments before voiding it.",
    },
}


def render(key: str, language: str = "ar") -> str:
    """The sentence for a key in one language; an unknown key renders as the key itself."""
    entry = MESSAGES.get(key)
    if entry is None:
        return key
    return entry.get(language) or entry.get("en") or key
