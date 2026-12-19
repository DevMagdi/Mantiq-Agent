"""Every bilingual string the product puts in front of a person, in one catalogue.

Two files used to hold these: `messages.py` for one-line client messages and `notifications.py` for
notification subject+body templates. Same shape, two renderers, two places to look when a translation
was missing, and a decision to make every time a string was added. The catalogue is one dict per shape
and the renderers are named after what they return:

* `message(key, language)` -> a sentence (an unknown key renders as itself, never as English prose);
* `notification(language, key, values, body)` -> `(subject, body)`.

The key is the contract in both cases. A message renders an unknown key as itself so a missing
translation is visible; a notification falls back to a readable sentence, because an email with no
subject is worse than a generic one.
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
    "portal.price_not_a_number": {
        "ar": "سعر البند ليس رقمًا. اكتب السعر بالأرقام فقط، مثل 450.00.",
        "en": "That line price is not a number. Type the price in digits, for example 450.00.",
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

TEMPLATES: dict[str, dict[str, tuple[str, str]]] = {
    "approval.pending": {
        "ar": ("طلب اعتماد بانتظارك",
               "لديك طلب اعتماد جديد بانتظار قرارك: {reference}.\nافتح النظام لمراجعته."),
        "en": ("An approval is waiting for you",
               "A new approval is waiting for your decision: {reference}.\nOpen the system to review it."),
    },
    "po.sent": {
        "ar": ("تم إرسال أمر شراء إلى المورد",
               "تم إرسال أمر الشراء {reference} إلى {supplier} على {recipient}."),
        "en": ("A purchase order was sent to the supplier",
               "Purchase order {reference} was sent to {supplier} at {recipient}."),
    },
    "budget.override": {
        "ar": ("اعتماد تجاوز الميزانية",
               "تم منح تجاوز للميزانية على {reference} بمبلغ {amount}. راجع سجل التجاوزات."),
        "en": ("A budget override was granted",
               "A budget override was granted on {reference} for {amount}. Review the override trail."),
    },
    "invoice.overdue": {
        "ar": ("فاتورة مورد متأخرة",
               "الفاتورة {reference} من {supplier} متأخرة عن تاريخ الاستحقاق."),
        "en": ("A supplier invoice is overdue",
               "Invoice {reference} from {supplier} is past its due date."),
    },
}

FALLBACK = {
    "ar": ("إشعار من منطق", "{body}"),
    "en": ("A notification from MANTIQ", "{body}"),
}


def message(key: str, language: str = "ar") -> str:
    """The sentence for a key in one language; an unknown key renders as the key itself."""
    entry = MESSAGES.get(key)
    if entry is None:
        return key
    return entry.get(language) or entry.get("en") or key


def notification(language: str, key: str, values: dict | None = None, body: str = "") -> tuple[str, str]:
    """(subject, body) for one notification in the requested language."""
    language = "ar" if (language or "").lower().startswith("ar") else "en"
    values = {k: ("" if v is None else str(v)) for k, v in (values or {}).items()}
    if key in TEMPLATES:
        subject, template = TEMPLATES[key][language]
        return subject, template.format(**values) if values else template
    subject, template = FALLBACK[language]
    return subject, template.format(body=body or values.get("body", ""))
