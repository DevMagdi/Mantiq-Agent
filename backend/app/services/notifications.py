"""Notification text in both languages.

The outbox used to send whatever English string the caller happened to write, so an Arabic tenant got an
English email. Every notification now renders from a template per language, and the tenant's own language
decides which one is sent. Keys are the notification types the app raises; an unknown key still produces a
readable message instead of an empty one.
"""
from __future__ import annotations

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


def render(language: str, key: str, values: dict | None = None, body: str = "") -> tuple[str, str]:
    """(subject, body) for one notification in the requested language."""
    language = "ar" if (language or "").lower().startswith("ar") else "en"
    values = {k: ("" if v is None else str(v)) for k, v in (values or {}).items()}
    if key in TEMPLATES:
        subject, template = TEMPLATES[key][language]
        return subject, template.format(**values) if values else template
    subject, template = FALLBACK[language]
    return subject, template.format(body=body or values.get("body", ""))
