"""Validation of an ETA Invoice v1.0 document against the published requirements.

What this checks: the required elements are present, their shapes are right, and the arithmetic
identities hold. It does **not** check the signature — a document with no `signatures` element passes
here; `submit` is what refuses an unsigned document. What it cannot prove: that a tax registration number, an activity code,
a GS1/EGS item code or an eSeal certificate is one the ETA will accept — those are checked by the
ETA's own validators (see /document-validation-rules/) against registers this machine cannot read.
The distinction is reported honestly: `error` blocks a submission, `warning` does not.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation

from app.services.eta import spec
from app.services.eta.errors import Issue

#: The only tolerance the ETA publishes: "All the above calculations are subject to (± 0.5)
#: tolerance" on https://sdk.invoicing.eta.gov.eg/main-calculations/. That page is receipt-scoped,
#: but it is the ETA's stated arithmetic tolerance and its validator applies it; a stricter check
#: here would refuse documents the ETA accepts.
TOLERANCE = Decimal("0.5")


def _dec(value: object) -> Decimal | None:
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool) or value is None:
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def _close(left: Decimal | None, right: Decimal | None) -> bool:
    if left is None or right is None:
        return False
    return abs(left - right) <= TOLERANCE


def _text(value: object) -> str:
    return str(value or "").strip()


def _address_issues(party: dict, label: str, issues: list[Issue]) -> None:
    address = party.get("address") or {}
    if not isinstance(address, dict):
        issues.append(Issue(f"{label.upper()}_ADDRESS", f"{label}.address",
                            "an address structure is required"))
        return
    if _text(address.get("country")) != "EG" and _text(party.get("type")) == spec.PARTY_BUSINESS:
        issues.append(Issue(f"{label.upper()}_COUNTRY", f"{label}.address.country",
                            "must be EG for a business in Egypt"))
    for key in ("governate", "regionCity", "street", "buildingNumber"):
        if not _text(address.get(key)):
            issues.append(Issue(f"{label.upper()}_ADDRESS_{key.upper()}", f"{label}.address.{key}",
                                f"is required for a business address ({key})"))


def validate_invoice(document: dict, *, now: datetime | None = None) -> list[Issue]:
    """Every finding, in document order. An empty list means the document passed offline checks."""
    issues: list[Issue] = []
    if not isinstance(document, dict):
        return [Issue("DOCUMENT", "", "the document is not an object")]

    issuer = document.get("issuer") or {}
    receiver = document.get("receiver") or {}

    # --- issuer -----------------------------------------------------------------
    if _text(issuer.get("type")) not in (spec.PARTY_BUSINESS, spec.PARTY_PERSON, spec.PARTY_FOREIGN):
        issues.append(Issue("ISSUER_TYPE", "issuer.type", "must be B, P or F"))
    if not _text(issuer.get("id")):
        issues.append(Issue("ISSUER_ID", "issuer.id",
                            "the issuer's tax registration number is required; the supplier record "
                            "has no VAT/tax registration number"))
    if not _text(issuer.get("name")):
        issues.append(Issue("ISSUER_NAME", "issuer.name", "the issuer's registered name is required"))
    branch_id = spec.pick(issuer.get("address") or {}, spec.WIRE_BRANCH_ID,
                          spec.PROSE_BRANCH_ID)
    if _text(issuer.get("type")) == spec.PARTY_BUSINESS and not _text(branch_id):
        issues.append(Issue("ISSUER_BRANCH_ID", f"issuer.address.{spec.WIRE_BRANCH_ID}",
                            "mandatory when the issuer is a business in Egypt"))
    _address_issues(issuer, "issuer", issues)

    # --- receiver ---------------------------------------------------------------
    if _text(receiver.get("type")) not in (spec.PARTY_BUSINESS, spec.PARTY_PERSON, spec.PARTY_FOREIGN):
        issues.append(Issue("RECEIVER_TYPE", "receiver.type", "must be B, P or F"))
    if not _text(receiver.get("id")):
        issues.append(Issue("RECEIVER_ID", "receiver.id", "the receiver's registration number is required"))
    if not _text(receiver.get("name")):
        issues.append(Issue("RECEIVER_NAME", "receiver.name", "the receiver's name is required"))
    if _text(issuer.get("id")) and _text(issuer.get("id")) == _text(receiver.get("id")):
        issues.append(Issue("SAME_PARTIES", "receiver.id",
                            "receiver and issuer cannot be the same party"))
    _address_issues(receiver, "receiver", issues)

    # --- document ---------------------------------------------------------------
    if _text(document.get("documentType")).upper() != spec.DOCUMENT_TYPE_VALUE:
        issues.append(Issue("DOCUMENT_TYPE", "documentType",
                            "must be 'I' for an invoice (the collection's wire value; the prose "
                            "page prints it as 'i')"))
    if _text(document.get("documentTypeVersion")) != spec.DOCUMENT_TYPE_VERSION:
        issues.append(Issue("DOCUMENT_TYPE_VERSION", "documentTypeVersion", "must be '1.0'"))
    issued_text = _text(document.get("dateTimeIssued"))
    if not issued_text:
        issues.append(Issue("DATE_TIME_ISSUED", "dateTimeIssued", "the issue date and time is required"))
    else:
        try:
            issued = datetime.fromisoformat(issued_text.replace("Z", "+00:00"))
            if issued.tzinfo is None:
                issues.append(Issue("DATE_TIME_ISSUED_UTC", "dateTimeIssued",
                                    "must carry a timezone and be supplied in UTC"))
            else:
                reference = (now or datetime.now(UTC))
                if issued.astimezone(UTC) > reference + timedelta(minutes=2):
                    issues.append(Issue("DATE_TIME_FUTURE", "dateTimeIssued",
                                        "the issue date and time cannot be in the future"))
        except ValueError:
            issues.append(Issue("DATE_TIME_FORMAT", "dateTimeIssued",
                                "is not an ISO-8601 date and time"))
    if not _text(document.get("taxpayerActivityCode")):
        issues.append(Issue("ACTIVITY_CODE", "taxpayerActivityCode",
                            "the issuer's tax activity code is required"))
    if not _text(spec.pick(document, spec.WIRE_INTERNAL_ID, spec.PROSE_INTERNAL_ID)):
        issues.append(Issue("INTERNAL_ID", spec.WIRE_INTERNAL_ID,
                            "an internal document id is required to map the ETA document back to this one"))

    # --- lines ------------------------------------------------------------------
    lines = document.get("invoiceLines")
    if not isinstance(lines, list) or not lines:
        issues.append(Issue("LINES_REQUIRED", "invoiceLines", "at least one invoice line is required"))
        lines = []

    total_sales = Decimal("0")
    total_discount = Decimal("0")
    total_items_discount = Decimal("0")
    total_lines = Decimal("0")
    tax_from_lines: dict[str, Decimal] = {}
    for index, line in enumerate(lines, start=1):
        field = f"invoiceLines[{index}]"
        if not isinstance(line, dict):
            issues.append(Issue("LINE_STRUCTURE", field, "is not an object"))
            continue
        if not _text(line.get("description")):
            issues.append(Issue("LINE_DESCRIPTION", f"{field}.description", "is required"))
        if _text(line.get("itemType")) not in spec.ITEM_TYPES:
            issues.append(Issue("LINE_ITEM_TYPE", f"{field}.itemType",
                                "must be GS1 or EGS; register the product code with the ETA first"))
        if not _text(line.get("itemCode")):
            issues.append(Issue("LINE_ITEM_CODE", f"{field}.itemCode",
                                "a GS1 or EGS code is required; this line has no registered code"))
        if not _text(line.get("unitType")):
            issues.append(Issue("LINE_UNIT_TYPE", f"{field}.unitType",
                                "an ETA unit-type code is required; the purchase unit could not be "
                                "mapped to one"))
        quantity = _dec(line.get("quantity"))
        if quantity is None or quantity <= 0:
            issues.append(Issue("LINE_QUANTITY", f"{field}.quantity", "must be greater than zero"))
        unit_value = line.get("unitValue") or {}
        if not isinstance(unit_value, dict):
            issues.append(Issue("LINE_UNIT_VALUE", f"{field}.unitValue", "is required"))
            unit_value = {}
        currency = _text(unit_value.get("currencySold")).upper()
        if len(currency) != 3:
            issues.append(Issue("LINE_CURRENCY", f"{field}.unitValue.currencySold",
                                "an ISO 4217 currency code is required"))
        amount_egp = _dec(unit_value.get("amountEGP"))
        if amount_egp is None:
            issues.append(Issue("LINE_AMOUNT_EGP", f"{field}.unitValue.amountEGP", "is required"))
        if currency == "EGP" and _dec(unit_value.get("amountSold")) is not None:
            issues.append(Issue("LINE_AMOUNT_SOLD_UNEXPECTED", f"{field}.unitValue.amountSold",
                                "must have no value when the currency sold is EGP"))
        if currency and currency != "EGP":
            if _dec(unit_value.get("amountSold")) is None:
                issues.append(Issue("LINE_AMOUNT_SOLD", f"{field}.unitValue.amountSold",
                                    "is mandatory when the currency sold is not EGP"))
            if _dec(unit_value.get("currencyExchangeRate")) is None:
                issues.append(Issue("LINE_EXCHANGE_RATE", f"{field}.unitValue.currencyExchangeRate",
                                    "is mandatory when the currency sold is not EGP"))

        sales_total = _dec(line.get("salesTotal"))
        if quantity is not None and amount_egp is not None and sales_total is not None:
            if not _close(sales_total, quantity * amount_egp):
                issues.append(Issue("LINE_SALES_TOTAL", f"{field}.salesTotal",
                                    "must equal quantity times unitValue.amountEGP"))
        discount = line.get("discount") or {}
        discount_amount = _dec(discount.get("amount")) if isinstance(discount, dict) else None
        if discount_amount is None:
            discount_amount = Decimal("0")
        discount_rate = _dec(discount.get("rate")) if isinstance(discount, dict) else None
        if discount_rate is not None and sales_total is not None:
            if not _close(discount_amount, discount_rate / Decimal(100) * sales_total):
                issues.append(Issue("LINE_DISCOUNT", f"{field}.discount.amount",
                                    "must equal the discount rate applied to the line sales total"))
        net_total = _dec(line.get("netTotal"))
        if net_total is not None and sales_total is not None:
            if not _close(net_total, sales_total - discount_amount):
                issues.append(Issue("LINE_NET_TOTAL", f"{field}.netTotal",
                                    "must equal salesTotal minus the discount amount"))

        taxable = line.get("taxableItems") or []
        seen: set[str] = set()
        tax_sum = Decimal("0")
        withholding = Decimal("0")
        taxable_fees = Decimal("0")
        if not isinstance(taxable, list):
            issues.append(Issue("LINE_TAX_STRUCTURE", f"{field}.taxableItems", "is not a list"))
            taxable = []
        for tax_index, tax in enumerate(taxable, start=1):
            tax_field = f"{field}.taxableItems[{tax_index}]"
            if not isinstance(tax, dict):
                issues.append(Issue("LINE_TAX_STRUCTURE", tax_field, "is not an object"))
                continue
            tax_type = _text(tax.get("taxType")).upper()
            if tax_type not in spec.TAX_TYPES:
                issues.append(Issue("LINE_TAX_TYPE", f"{tax_field}.taxType",
                                    "must be one of T1..T20"))
                continue
            if tax_type in seen:
                issues.append(Issue("LINE_TAX_DUPLICATE", f"{tax_field}.taxType",
                                    "a tax type may appear only once per line"))
            seen.add(tax_type)
            rate = _dec(tax.get("rate"))
            amount = _dec(tax.get("amount"))
            if rate is not None and (rate < 0 or rate > 999):
                issues.append(Issue("LINE_TAX_RATE", f"{tax_field}.rate", "must be between 0 and 999"))
            if tax_type in ("T3", "T6") and rate not in (None, Decimal("0")):
                issues.append(Issue("LINE_TAX_FIXED_RATE", f"{tax_field}.rate",
                                    "a fixed-amount tax must have rate 0"))
            if amount is None:
                issues.append(Issue("LINE_TAX_AMOUNT", f"{tax_field}.amount", "is required"))
            elif rate is not None and net_total is not None and tax_type not in ("T3", "T6"):
                if not _close(amount, rate / Decimal(100) * net_total):
                    issues.append(Issue("LINE_TAX_CALCULATION", f"{tax_field}.amount",
                                        "must equal the rate applied to the line net total"))
            if amount is not None:
                tax_sum += amount
                tax_from_lines[tax_type] = tax_from_lines.get(tax_type, Decimal("0")) + amount
                if tax_type == "T4":
                    withholding += amount
                if tax_type in spec.TAXABLE_FEE_TYPES:
                    taxable_fees += amount
        fees = _dec(line.get("totalTaxableFees")) or Decimal("0")
        if taxable_fees and not _close(fees, taxable_fees):
            issues.append(Issue("LINE_TAXABLE_FEES", f"{field}.totalTaxableFees",
                                "must equal the sum of the taxable fee items on the line"))
        items_discount = _dec(line.get("itemsDiscount")) or Decimal("0")
        line_total = _dec(line.get("total"))
        if line_total is not None and net_total is not None:
            # Every tax once, withholding subtracted (T4), fees already inside `tax_sum`.
            expected = net_total + tax_sum - withholding - withholding - items_discount
            if not _close(line_total, expected):
                issues.append(Issue("LINE_TOTAL", f"{field}.total",
                                    "must equal netTotal + taxes + fees - itemsDiscount"))
        if sales_total is not None:
            total_sales += sales_total
        total_discount += discount_amount
        total_items_discount += items_discount
        if line_total is not None:
            total_lines += line_total

    # --- invoice totals ---------------------------------------------------------
    declared_sales = _dec(document.get("totalSalesAmount"))
    if declared_sales is None or not _close(declared_sales, total_sales):
        issues.append(Issue("TOTAL_SALES", "totalSalesAmount",
                            "must equal the sum of the line sales totals"))
    declared_discount = _dec(document.get("totalDiscountAmount"))
    if declared_discount is None or not _close(declared_discount, total_discount):
        issues.append(Issue("TOTAL_DISCOUNT", "totalDiscountAmount",
                            "must equal the sum of the line discount amounts"))
    declared_items_discount = _dec(document.get("totalItemsDiscountAmount"))
    if declared_items_discount is None or not _close(declared_items_discount, total_items_discount):
        issues.append(Issue("TOTAL_ITEMS_DISCOUNT", "totalItemsDiscountAmount",
                            "must equal the sum of the line item discounts"))
    net_amount = _dec(document.get("netAmount"))
    if net_amount is None or not _close(net_amount, total_sales - total_discount):
        issues.append(Issue("NET_AMOUNT", "netAmount",
                            "must equal totalSalesAmount minus totalDiscountAmount"))

    tax_totals = document.get("taxTotals")
    declared_taxes: dict[str, Decimal] = {}
    if tax_totals is None:
        tax_totals = []
    if not isinstance(tax_totals, list):
        issues.append(Issue("TAX_TOTALS_STRUCTURE", "taxTotals", "is not a list"))
        tax_totals = []
    for index, total in enumerate(tax_totals, start=1):
        field = f"taxTotals[{index}]"
        if not isinstance(total, dict):
            issues.append(Issue("TAX_TOTALS_STRUCTURE", field, "is not an object"))
            continue
        tax_type = _text(total.get("taxType")).upper()
        amount = _dec(total.get("amount"))
        if tax_type not in spec.TAX_TYPES:
            issues.append(Issue("TAX_TOTAL_TYPE", f"{field}.taxType", "must be one of T1..T20"))
            continue
        if tax_type in declared_taxes:
            issues.append(Issue("TAX_TOTAL_DUPLICATE", f"{field}.taxType",
                                "a tax type may appear only once in taxTotals"))
        if amount is None:
            issues.append(Issue("TAX_TOTAL_AMOUNT", f"{field}.amount", "is required"))
            continue
        declared_taxes[tax_type] = amount
    for tax_type, amount in tax_from_lines.items():
        if tax_type not in declared_taxes:
            issues.append(Issue("TAX_TOTAL_MISSING", f"taxTotals.{tax_type}",
                                "the lines carry this tax but taxTotals does not"))
        elif not _close(declared_taxes[tax_type], amount):
            issues.append(Issue("TAX_TOTAL_SUM", f"taxTotals.{tax_type}",
                                "must equal the sum of this tax across the lines"))

    extra_discount = _dec(document.get("extraDiscountAmount")) or Decimal("0")
    total_amount = _dec(document.get("totalAmount"))
    if total_amount is None:
        issues.append(Issue("TOTAL_AMOUNT", "totalAmount", "is required"))
    else:
        if not _close(total_amount, total_lines - extra_discount):
            issues.append(Issue("TOTAL_AMOUNT_SUM", "totalAmount",
                                "must equal the sum of the line totals minus the extra discount"))
        if net_amount is not None:
            declared_withholding = declared_taxes.get("T4", Decimal("0"))
            expected = (net_amount + sum(declared_taxes.values(), Decimal("0"))
                        - declared_withholding - declared_withholding
                        - total_items_discount - extra_discount)
            if not _close(total_amount, expected):
                issues.append(Issue("TOTAL_AMOUNT_NET", "totalAmount",
                                    "must equal netAmount + taxTotals - item discounts - extra discount"))
    return issues


def errors(issues: list[Issue]) -> list[Issue]:
    return [issue for issue in issues if issue.severity == "error"]
