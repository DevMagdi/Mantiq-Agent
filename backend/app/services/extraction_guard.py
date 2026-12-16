"""Source grounding for extracted numbers, currencies and offer structure (FR-EX-2/3).

The model may corroborate a number; it may never invent one. Every numeric field it returns has to
be traceable to the supplier's own text *in the right context*: a price has to sit next to a
currency or a price word, a quantity next to a quantity word or a unit of measure. Plain presence
is not enough — a signature block carries a phone number, and "100" from that phone number became a
quantity while a hallucinated 10.50 became an offer (the local-model bench reproduced both).

Nothing here calls a model, a database or the network: it is pure text in, decision out, so the
rules are unit-testable and the same code runs in the pipeline and in the tests.
"""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

from app.services import numbers

# --- number grounding ---------------------------------------------------------------------
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_THOUSAND_SUFFIX = re.compile(r"(\d+(?:[.,]\d+)?)\s*([kKmM])(?![0-9A-Za-z\u0600-\u06FF])")

#: A price has to be recognisable as money: a currency, a price word, or a per-unit phrase.
PRICE_CONTEXT = re.compile(
    r"(?:EGP|USD|SAR|AED|KWD|QAR|EUR|GBP|CNY|TRY|INR|جنيه|ريال|درهم|دولار|يورو|ج\.م|جم|[$€£]"
    r"|price|سعر|unit\s*price|total|amount|إجمالي|per\s+(?:ton|tonne|kg|unit|piece|pc|pcs|m|liter|litre)"
    r"|/\s*(?:ton|tonne|kg|unit|pc|pcs|m|liter|litre)|للطن|للوحدة|للقطعة|للكيلو|للمتر|للتر)",
    re.IGNORECASE,
)

#: A quantity has to be recognisable as a count or a measure.
QUANTITY_CONTEXT = re.compile(
    r"(?:qty|quantity|الكمية|tonnes?|tons?|طن|أطنان|اطنان|kg|kgs|كيلو|kilogram|pcs|piece|pieces?"
    r"|قطعة|قطع|units?|وحدة|litres?|liters?|لتر|bags?|شيكارة|rolls?|لفة|drums?|برميل|bundles?)",
    re.IGNORECASE,
)

_AMBIGUOUS_CURRENCY_WORDS = {"le", "sr", "try"}  # ordinary English words, not currencies here


def _normalized(text: str) -> str:
    """Arabic-Indic digits and separators become ASCII so one set of regexes sees every reply."""
    return numbers.normalize_digits(text or "").replace("\u066c", ",").replace("\u066b", ".")


def _to_decimal(raw: str) -> Decimal | None:
    try:
        return Decimal(raw)
    except (InvalidOperation, ValueError):
        return None


def _numbers_with_spans(text: str) -> list[tuple[Decimal, int, int]]:
    found: list[tuple[Decimal, int, int]] = []
    for match in _NUMBER.finditer(text):
        token = match.group(0).strip(".,")
        if not token:
            continue
        candidates = {token, token.replace(",", "")}
        if "," in token and "." not in token:
            head, _, tail = token.rpartition(",")
            if len(tail) <= 2:  # "20,4" is a decimal comma in some locales
                candidates.add(f"{head.replace(',', '')}.{tail}")
        for candidate in candidates:
            value = _to_decimal(candidate)
            if value is not None:
                found.append((value, match.start(), match.end()))
    for match in _THOUSAND_SUFFIX.finditer(text):
        value = _to_decimal(match.group(1).replace(",", ""))
        if value is not None:
            scale = 1000 if match.group(2).lower() == "k" else 1_000_000
            found.append((value * scale, match.start(), match.end()))
    return found


def source_numbers(text: str) -> set[Decimal]:
    """Every number the text actually contains, in the ways suppliers write one."""
    return {value for value, _start, _end in _numbers_with_spans(_normalized(text))}


def number_in_source(value, text: str) -> bool:
    """True when `value` appears anywhere in `text` (thousands separators, k/m, Arabic digits)."""
    target = _to_decimal(str(value))
    return target is not None and target in source_numbers(text)


def number_in_context(value, text: str, context: re.Pattern[str], window: int = 40) -> bool:
    """True when `value` appears in `text` inside `window` characters of a `context` word."""
    target = _to_decimal(str(value))
    if target is None:
        return False
    haystack = _normalized(text)
    for candidate, start, end in _numbers_with_spans(haystack):
        if candidate != target:
            continue
        if context.search(haystack[max(0, start - window): min(len(haystack), end + window)]):
            return True
    return False


def price_is_grounded(value, text: str) -> bool:
    return number_in_context(value, text, PRICE_CONTEXT)


def quantity_is_grounded(value, text: str) -> bool:
    return number_in_context(value, text, QUANTITY_CONTEXT)


# --- currency ----------------------------------------------------------------------------
def currencies_mentioned(text: str) -> list[str]:
    """Every ISO currency the text names, in the order it first appears."""
    haystack = numbers.normalize_digits(text or "").lower()
    hits: list[tuple[int, str]] = []
    for token, iso in numbers.CURRENCY_SYMBOLS.items():
        token_l = token.lower()
        if token_l in _AMBIGUOUS_CURRENCY_WORDS:
            continue
        pattern = (rf"\b{re.escape(token_l)}\b" if token_l.isascii() and token_l.isalpha()
                   else re.escape(token_l))
        for match in re.finditer(pattern, haystack):
            hits.append((match.start(), iso))
    for iso in numbers.CURRENCY_DECIMALS:
        for match in re.finditer(rf"\b{iso.lower()}\b", haystack):
            hits.append((match.start(), iso))
    ordered: list[str] = []
    for _position, iso in sorted(hits):
        if iso not in ordered:
            ordered.append(iso)
    return ordered


# --- offer structure ---------------------------------------------------------------------
_CURRENCY_TOKEN = (r"(?:EGP|USD|SAR|AED|KWD|QAR|EUR|GBP|CNY|TRY|INR"
                   r"|جنيه|ريال|درهم|دولار|يورو|ج\.م|جم)")
_PRICE_MENTION = re.compile(
    rf"([\d][\d,\.]*)\s*{_CURRENCY_TOKEN}|{_CURRENCY_TOKEN}\s*([\d][\d,\.]*)", re.IGNORECASE
)
_LEAD_TIME = re.compile(r"(\d+)\s*(day|days|week|weeks|يوم|أيام|أسبوع|اسبوع)", re.IGNORECASE)
_OFFER_MARKER = re.compile(r"(?:option\s*[A-Za-z0-9]|alternative|offer\s*[A-Za-z0-9]|بديل|خيار|عرض)",
                           re.IGNORECASE)


def _sentence_tail(text: str, start: int, limit: int) -> str:
    """The rest of the sentence starting at `start`, capped at `limit` characters."""
    tail = text[start:start + limit]
    for stop in (".", "\n", "؛", ";"):
        index = tail.find(stop)
        if index != -1:
            tail = tail[:index]
    return tail


def distinct_offers(text: str, *, tail_limit: int = 60) -> list[dict]:
    """Offer-shaped price mentions in document order.

    A mention counts as an offer when it carries its own lead time in the same sentence, or when an
    offer marker (Option A, Alternative, عرض, خيار, بديل) introduces it. A parenthetical conversion
    such as "(about 21,000 EGP at today's rate)" is deliberately not an offer.
    """
    haystack = _normalized(text)
    offers: list[dict] = []
    for match in _PRICE_MENTION.finditer(haystack):
        raw = match.group(1) or match.group(2) or ""
        value = _to_decimal(raw.replace(",", ""))
        if value is None or value <= 0:
            continue
        lead = _LEAD_TIME.search(_sentence_tail(haystack, match.end(), tail_limit))
        marker = _OFFER_MARKER.search(haystack[max(0, match.start() - 40): match.start()])
        if not lead and not marker:
            continue
        lead_days = None
        if lead:
            amount = int(lead.group(1))
            lead_days = amount * 7 if lead.group(2).lower() in {"week", "weeks", "أسبوع", "اسبوع"} else amount
        offers.append({
            "unit_price": value,
            "currency": numbers.detect_currency(match.group(0), ""),
            "lead_time_days": lead_days,
            "span": " ".join(match.group(0).split()),
        })
    unique: list[dict] = []
    seen: set[Decimal] = set()
    for offer in offers:
        if offer["unit_price"] in seen:
            continue
        seen.add(offer["unit_price"])
        unique.append(offer)
    return unique
