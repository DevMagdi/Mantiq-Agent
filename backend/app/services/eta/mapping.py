"""The ETA Invoice v1.0 document, built from this repository's own purchase and invoice data.

Field names, structure and the meaning of each amount are taken from the published Invoice v1.0
page (https://sdk.invoicing.eta.gov.eg/documents/invoice-v1-0/). Nothing here is named after another
country's e-invoicing schema.

Two directions exist, and the difference matters for who may sign:

* ``IssuerRole.SUPPLIER`` — the recorded invoice is the supplier's document. The supplier is the
  issuer, this tenant is the receiver. That is what the repository's invoice actually is (see
  ``POST /purchase-orders/{id}/invoices``), and the payload can be built and validated, but this
  tenant cannot sign or submit it: the seal and the ETA client credentials belong to the supplier.
* ``IssuerRole.TENANT`` — the tenant is the seller. Only then is the tenant the issuer, and only
  then does submission make sense. No route in this build produces such a document from a purchase
  invoice, because a purchase invoice is not a sale.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum

from app.services.eta import spec


class IssuerRole(StrEnum):
    SUPPLIER = "supplier"
    TENANT = "tenant"


def _q(value: Decimal | int | str | None, places: int = spec.MONEY_PLACES) -> Decimal:
    if value is None:
        return Decimal("0").quantize(Decimal(1).scaleb(-places))
    if not isinstance(value, Decimal):
        value = Decimal(str(value))
    return value.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)


def utc_text(moment: datetime) -> str:
    """The ETA wants UTC: "Time to be supplied in UTC timezone"."""
    if moment.tzinfo is None:
        raise ValueError("an issue date must carry a timezone; the ETA requires UTC")
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class Party:
    """Issuer or receiver. ``type`` is B (business in Egypt), P (person) or F (foreigner)."""

    type: str
    id: str
    name: str
    country: str = "EG"
    governate: str = ""
    region_city: str = ""
    street: str = ""
    building_number: str = ""
    postal_code: str = ""
    floor: str = ""
    room: str = ""
    landmark: str = ""
    additional_information: str = ""
    branch_id: str = ""

    def as_document(self, *, issuer: bool) -> dict:
        address: dict = {}
        if issuer and self.branch_id:
            address[spec.WIRE_BRANCH_ID] = self.branch_id
        address["country"] = self.country
        for key, value in (
            ("governate", self.governate), ("regionCity", self.region_city),
            ("street", self.street), ("buildingNumber", self.building_number),
            ("postalCode", self.postal_code), ("floor", self.floor), ("room", self.room),
            ("landmark", self.landmark), ("additionalInformation", self.additional_information),
        ):
            if value:
                address[key] = value
        return {"type": self.type, "id": self.id, "name": self.name, "address": address}


@dataclass(frozen=True)
class EtaTax:
    """One taxable item on a line: T1..T20, a rate, and optionally a fixed amount."""

    tax_type: str
    rate: Decimal | None = None
    amount: Decimal | None = None
    sub_type: str = ""


@dataclass(frozen=True)
class EtaLine:
    description: str
    item_type: str
    item_code: str
    unit_type: str
    quantity: Decimal
    unit_price: Decimal
    currency: str = "EGP"
    amount_sold: Decimal | None = None
    exchange_rate: Decimal | None = None
    discount_rate: Decimal | None = None
    discount_amount: Decimal | None = None
    items_discount: Decimal = Decimal("0")
    taxes: tuple[EtaTax, ...] = ()
    internal_code: str = ""
    value_difference: Decimal = Decimal("0")


@dataclass
class LineTotals:
    sales_total: Decimal
    discount_amount: Decimal
    net_total: Decimal
    tax_amounts: dict[str, Decimal] = field(default_factory=dict)
    fees_total: Decimal = Decimal("0")
    line_total: Decimal = Decimal("0")


def line_totals(line: EtaLine) -> LineTotals:
    """The line's own arithmetic, following the Invoice v1.0 field definitions."""
    sales_total = _q(Decimal(line.quantity) * Decimal(line.unit_price))
    if line.discount_amount is not None:
        discount = _q(line.discount_amount)
    elif line.discount_rate is not None:
        discount = _q(Decimal(line.discount_rate) / Decimal(100) * sales_total)
    else:
        discount = _q(0)
    net_total = _q(sales_total - discount)
    amounts: dict[str, Decimal] = {}
    for tax in line.taxes:
        if tax.amount is not None:
            amount = _q(tax.amount)
        elif tax.rate is not None:
            amount = _q(Decimal(tax.rate) / Decimal(100) * net_total)
        else:
            amount = _q(0)
        amounts[tax.tax_type] = _q(amounts.get(tax.tax_type, Decimal("0")) + amount)
    # The ETA's published line total adds every tax once and subtracts withholding tax (T4); the
    # taxable-fee types (T5-T12) are part of that sum, not a second term. Adding a separate fees
    # term counted them twice and made any fee-bearing line impossible to both build and validate.
    fees = _q(sum((amount for tax_type, amount in amounts.items()
                   if tax_type in spec.TAXABLE_FEE_TYPES), Decimal("0")))
    withholding = amounts.get("T4", Decimal("0"))
    line_total = _q(net_total + sum(amounts.values(), Decimal("0")) - withholding
                    - withholding - _q(line.items_discount))
    return LineTotals(sales_total=sales_total, discount_amount=discount, net_total=net_total,
                      tax_amounts=amounts, fees_total=fees, line_total=line_total)


def _line_document(line: EtaLine, totals: LineTotals) -> dict:
    unit_value: dict = {"currencySold": line.currency or "EGP", "amountEGP": _q(line.unit_price)}
    if (line.currency or "EGP").upper() != "EGP":
        if line.amount_sold is not None:
            unit_value["amountSold"] = _q(line.amount_sold)
        if line.exchange_rate is not None:
            unit_value["currencyExchangeRate"] = _q(line.exchange_rate)
    document: dict = {
        "description": line.description,
        "itemType": line.item_type,
        "itemCode": line.item_code,
        "unitType": line.unit_type,
        "quantity": _q(line.quantity),
        "unitValue": unit_value,
        "salesTotal": totals.sales_total,
        "total": totals.line_total,
        "valueDifference": _q(line.value_difference),
        "totalTaxableFees": totals.fees_total,
        "netTotal": totals.net_total,
        "itemsDiscount": _q(line.items_discount),
    }
    if line.discount_rate is not None or (line.discount_amount or Decimal("0")) != 0:
        document["discount"] = {}
        if line.discount_rate is not None:
            document["discount"]["rate"] = _q(line.discount_rate)
        document["discount"]["amount"] = totals.discount_amount
    if line.taxes:
        items = []
        for tax in line.taxes:
            item: dict = {"taxType": tax.tax_type}
            if tax.sub_type:
                item["subType"] = tax.sub_type
            if tax.rate is not None:
                item["rate"] = _q(tax.rate)
            if tax.amount is not None:
                amount = _q(tax.amount)
            elif tax.rate is not None:
                amount = _q(Decimal(tax.rate) / Decimal(100) * totals.net_total)
            else:
                amount = _q(0)
            # `amount` is the tax computed for this line, not an optional echo: the ETA's structure
            # carries it on every taxable item and its validator recomputes it from the rate.
            item["amount"] = amount
            items.append(item)
        document["taxableItems"] = items
    if line.internal_code:
        document["internalCode"] = line.internal_code
    return document


def build_invoice(*, issuer: Party, receiver: Party, internal_id: str, issued_at: datetime,
                  activity_code: str, lines: list[EtaLine],
                  purchase_order_reference: str = "", extra_discount_amount: Decimal = Decimal("0"),
                  service_delivery_date: str = "") -> dict:
    """One Invoice v1.0 document, without a signature section.

    The caller supplies parties that are true of the document. This function does not decide who
    the issuer is; that decision is made where the document's source is known.
    """
    if not lines:
        raise ValueError("an ETA invoice needs at least one invoice line")
    computed = [(line, line_totals(line)) for line in lines]
    tax_totals: dict[str, Decimal] = {}
    for _line, totals in computed:
        for tax_type, amount in totals.tax_amounts.items():
            tax_totals[tax_type] = _q(tax_totals.get(tax_type, Decimal("0")) + amount)

    total_sales = _q(sum((totals.sales_total for _l, totals in computed), Decimal("0")))
    total_discount = _q(sum((totals.discount_amount for _l, totals in computed), Decimal("0")))
    total_items_discount = _q(sum((_q(line.items_discount) for line, _t in computed), Decimal("0")))
    net_amount = _q(total_sales - total_discount)
    line_sum = _q(sum((totals.line_total for _l, totals in computed), Decimal("0")))
    extra_discount = _q(extra_discount_amount)

    document: dict = {
        "issuer": issuer.as_document(issuer=True),
        "receiver": receiver.as_document(issuer=False),
        "documentType": spec.DOCUMENT_TYPE_VALUE,
        "documentTypeVersion": spec.DOCUMENT_TYPE_VERSION,
        "dateTimeIssued": utc_text(issued_at),
        "taxpayerActivityCode": activity_code,
        spec.WIRE_INTERNAL_ID: internal_id,
    }
    if purchase_order_reference:
        document["purchaseOrderReference"] = purchase_order_reference
    document["invoiceLines"] = [_line_document(line, totals) for line, totals in computed]
    document["totalSalesAmount"] = total_sales
    document["totalDiscountAmount"] = total_discount
    document["netAmount"] = net_amount
    document["taxTotals"] = [{"taxType": tax_type, "amount": amount}
                             for tax_type, amount in tax_totals.items()]
    document["extraDiscountAmount"] = extra_discount
    document["totalItemsDiscountAmount"] = total_items_discount
    document["totalAmount"] = _q(line_sum - extra_discount)
    if service_delivery_date:
        document["serviceDeliveryDate"] = service_delivery_date
    return document


#: The repository's unit vocabulary mapped to the ETA's unit-type codes. Every pair here was checked
#: against the published table (https://sdk.invoicing.eta.gov.eg/codes/unit-types/): EA is "each",
#: PF "Pallet", DRM "DRUM", TNE "Tonne". There is no metre code in that table (only KMT/CMT/MMT/DMT),
#: so `m` is deliberately absent: an unmapped unit leaves `unitType` empty and validation refuses it,
#: which is better than sending a code the ETA's code validator will reject.
UNIT_CODES: dict[str, str] = {
    "pcs": "EA", "piece": "EA", "unit": "EA", "ea": "EA",
    "kg": "KGM", "g": "GRM",
    "t": "TNE", "ton": "TNE", "tonne": "TNE",
    "l": "LTR", "litre": "LTR", "liter": "LTR",
    "m2": "MTK", "m3": "MTQ",
    "box": "BOX", "bag": "BG", "bottle": "BO", "roll": "RO", "set": "SET",
    "drum": "DRM", "pallet": "PF", "hour": "HUR", "day": "DAY", "month": "MON",
}


def unit_code(uom: str) -> str:
    return UNIT_CODES.get((uom or "").strip().lower(), "")


def supplier_party(supplier) -> Party:
    """The supplier as an ETA party: its tax registration number is the issuer id."""
    return Party(
        type=spec.PARTY_BUSINESS,
        id=(getattr(supplier, "vat_id", "") or "").strip(),
        name=(getattr(supplier, "legal_name", "") or getattr(supplier, "name", "") or "").strip(),
        country=(getattr(supplier, "country", "") or "EG").upper()[:2],
        governate=(getattr(supplier, "governate", "") or "").strip(),
        region_city=(getattr(supplier, "city", "") or "").strip(),
        street=(getattr(supplier, "address", "") or "").strip(),
        building_number=(getattr(supplier, "building_number", "") or "").strip(),
        postal_code=(getattr(supplier, "postal_code", "") or "").strip(),
    )


def tenant_party(*, taxpayer_id: str, name: str, branch_id: str = "", governate: str = "",
                 region_city: str = "", street: str = "", building_number: str = "",
                 postal_code: str = "") -> Party:
    return Party(type=spec.PARTY_BUSINESS, id=taxpayer_id.strip(), name=name.strip(),
                 branch_id=branch_id.strip(), governate=governate.strip(),
                 region_city=region_city.strip(), street=street.strip(),
                 building_number=building_number.strip(), postal_code=postal_code.strip())


def _allocate_tax(total: Decimal, weights: list[Decimal]) -> list[Decimal]:
    """Split an invoice-level tax over the lines in proportion to their net totals.

    The repository records one tax amount per invoice, while the ETA's document carries tax per
    line. The split is deterministic and the last line absorbs the rounding remainder, so the parts
    always add back to the recorded total — which is what validation then checks.
    """
    if not weights:
        return []
    base = sum(weights, Decimal("0"))
    if base <= 0:
        return [_q(0) for _ in weights]
    parts: list[Decimal] = []
    allocated = Decimal("0")
    for index, weight in enumerate(weights):
        if index == len(weights) - 1:
            parts.append(_q(total - allocated))
        else:
            part = _q(total * weight / base)
            allocated += part
            parts.append(part)
    return parts


def invoice_from_procurement(*, invoice, po, supplier, receiver: Party, issuer_role: IssuerRole,
                             activity_code: str, item_codes: dict[int, dict] | None = None,
                             issued_at: datetime | None = None,
                             vat_rate: Decimal | None = None) -> dict:
    """Map one recorded supplier invoice (and its purchase order) to an ETA Invoice v1.0 document.

    ``item_codes`` maps a line number to ``{"item_type": "EGS"|"GS1", "item_code": "..."}``. The ETA
    requires a registered code per line and this repository holds UNSPSC classifications, not EGS
    codes, so the codes are supplied by the caller and their absence is reported by validation
    rather than filled with a placeholder.
    """
    item_codes = item_codes or {}
    raw_lines = list(invoice.lines or [])
    if not raw_lines:
        raise ValueError("the invoice has no lines to invoice")
    weights = [_q(Decimal(str(raw.get("quantity") or 0)) * Decimal(str(raw.get("unit_price") or 0)))
               for raw in raw_lines]
    tax_total = _q(getattr(invoice, "tax_amount", 0) or 0)
    rate: Decimal | None = None
    tax_parts: list[Decimal] = [_q(0) for _ in raw_lines]
    if tax_total > 0:
        # The rate is statutory, not arithmetic: deriving it from the recorded total produced rates
        # like 14.00114% on a filed tax document. The caller states the rate; the amounts are computed
        # from it, and a recorded tax that does not reconcile with it is refused rather than rounded
        # into agreement.
        if vat_rate is None:
            raise ValueError(
                "this invoice records tax but no VAT rate was supplied; the rate is a statutory "
                "figure and is not derived from the amounts")
        rate = _q(vat_rate, 2)
        if rate < 0 or rate > 100:
            raise ValueError("the VAT rate must be between 0 and 100")
        if Decimal(str(vat_rate)).as_tuple().exponent < -2:
            raise ValueError("a VAT rate has at most two decimal places")
        tax_parts = [_q(rate / Decimal(100) * weight) for weight in weights]
        computed = _q(sum(tax_parts, Decimal("0")))
        if abs(computed - tax_total) > Decimal("0.5"):
            raise ValueError(
                f"the invoice records tax of {tax_total} but {rate}% of its lines is {computed}; "
                "the recorded tax and the statutory rate do not reconcile")

    lines: list[EtaLine] = []
    for index, raw in enumerate(raw_lines):
        line_no = int(raw.get("line_no") or index + 1)
        code = item_codes.get(line_no) or {}
        taxes: tuple[EtaTax, ...] = ()
        if tax_total > 0 and tax_parts and tax_parts[index] > 0:
            taxes = (EtaTax(tax_type="T1", rate=rate, amount=tax_parts[index]),)
        lines.append(EtaLine(
            description=str(raw.get("description") or "")[:400],
            item_type=str(code.get("item_type") or ""),
            item_code=str(code.get("item_code") or ""),
            unit_type=unit_code(str(raw.get("uom") or "")),
            quantity=Decimal(str(raw.get("quantity") or 0)),
            unit_price=Decimal(str(raw.get("unit_price") or 0)),
            currency=(invoice.currency or "EGP").upper()[:3],
            taxes=taxes,
        ))

    if issuer_role is IssuerRole.TENANT:
        issuer = receiver  # the caller passes the tenant party as `receiver` in this direction
        actual_receiver = supplier_party(supplier)
    else:
        issuer = supplier_party(supplier)
        actual_receiver = receiver

    return build_invoice(
        issuer=issuer,
        receiver=actual_receiver,
        internal_id=str(invoice.number),
        issued_at=issued_at or invoice.invoice_date or invoice.created_at,
        activity_code=activity_code,
        lines=lines,
        purchase_order_reference=str(getattr(po, "code", "") or ""),
    )
