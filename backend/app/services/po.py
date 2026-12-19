"""Purchase order documents (PDF/Excel) and ERP hand-off (FR-CMP-5)."""
from __future__ import annotations

import io
import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.base import registry
from app.db.models.entities import (
    RFQ,
    Approval,
    Offer,
    OfferLine,
    PurchaseOrder,
    PurchaseRequisition,
    Supplier,
    Tenant,
)
from app.services import numbers, p2p
from app.services.audit import audit
from app.services.common import next_code, notify

log = logging.getLogger("procureai.po")


async def create_po_for_offer(session: AsyncSession, tenant: Tenant, rfq: RFQ, offer: Offer, *,
                              created_by: str | None, share: Decimal = Decimal("1"),
                              award_approval: Approval | None = None) -> PurchaseOrder:
    supplier = (await session.execute(select(Supplier).where(Supplier.id == offer.supplier_id))).scalar_one()
    lines = list((await session.execute(
        select(OfferLine).where(OfferLine.offer_id == offer.id).order_by(OfferLine.created_at)
    )).scalars().all())
    po_lines = []
    for line in lines:
        quantity = (line.quantity or Decimal("0")) * share
        po_lines.append({
            "description": line.description or "Quoted item",
            "quantity": numbers.plain(quantity),
            "uom": line.uom,
            "unit_price": str(line.unit_price),
            "line_total": str(numbers.money(line.unit_price * quantity)),
            "rfq_line_id": line.rfq_line_id,
        })
    amount = numbers.money(sum((Decimal(item["line_total"]) for item in po_lines), Decimal("0")))
    # The lead time the supplier quoted is the delivery promise the order is placed on, so it becomes
    # the baseline OTIF is measured against. A quote with no lead time leaves the order unmeasured
    # rather than assumed on time.
    promised_at = (datetime.now(UTC) + timedelta(days=int(offer.lead_time_days))
                   if offer.lead_time_days else None)
    po = PurchaseOrder(
        tenant_id=tenant.id, code=await next_code(session, PurchaseOrder, tenant.id, "PO"),
        rfq_id=rfq.id, supplier_id=supplier.id, offer_id=offer.id, amount=amount,
        award_approval_id=(award_approval.id if award_approval is not None else None),
        currency=offer.currency, status="issued", issued_at=datetime.now(UTC), lines=po_lines,
        erp_status="not_exported", promised_at=promised_at,
        promised_source="offer_lead_time" if promised_at else "",
    )
    session.add(po)
    await session.flush()
    po.document_html = render_po_html(tenant, rfq, supplier, po)
    session.add(po)
    await session.flush()
    # The issue of a purchase order is a status transition of its own and must be in the trail.
    await audit(session, tenant_id=tenant.id, action="po.issued", actor_id=created_by,
                entity_type="purchase_order", entity_id=po.id,
                after={"code": po.code, "amount": str(amount), "currency": po.currency,
                       "supplier_id": supplier.id, "rfq_id": rfq.id, "share": str(share)})
    await notify(session, tenant_id=tenant.id, user_id=rfq.buyer_id, kind="po_created",
                 title=f"PO {po.code} issued to {supplier.name}",
                 title_ar=f"تم إصدار أمر شراء {po.code} للمورد {supplier.name}",
                 link=f"/purchase-orders/{po.id}")
    await p2p.touch(session, tenant.id, po, actor_id=created_by, source="po_issued")
    await _harden_budget(session, tenant, rfq, po, created_by=created_by)
    return po


async def _harden_budget(session: AsyncSession, tenant: Tenant, rfq: RFQ, po: PurchaseOrder, *,
                         created_by: str | None) -> None:
    """A PO hardens the commitment: the requisition's reservation becomes a PO commitment.

    Through the same gate as the requisition itself (`budget.commit_document`), so an order is never
    issued with its money held by nothing. With enforcement off for the tenant nothing is refused and
    the movement is recorded; with it on, the refusal is the structured one - the envelope, the
    numbers and the remedies - and the one way past it is the grant the need itself was approved on,
    up to the ceiling that grant named.
    """
    from app.services import budget as budget_service

    pr = (await session.execute(
        select(PurchaseRequisition).where(PurchaseRequisition.id == rfq.pr_id)
    )).scalar_one_or_none() if rfq.pr_id else None
    if not pr:
        # An order with no requisition behind it has no scope to charge, so nothing can check it. It
        # used to return here, which made "no requisition" a way to issue an order no budget ever saw.
        state = budget_service.enforcement_state(tenant)
        if state["enforced"]:
            raise budget_service.BudgetRefused(
                f"Order {po.code} has no requisition behind it, so it is charged to no budget. "
                f"Budget enforcement is on for tenant {tenant.slug}.",
                code="budget_uncoded",
                detail={"mode": state["mode"], "source": state["source"],
                        "document": f"order {po.code}", "remedies": [
                            {"action": "issue_from_requisition", "permission": "rfq:create",
                             "note": "an order is charged through the requisition it comes from"}]},
            )
        return
    budget = await budget_service.resolve_for(session, tenant, cost_center_id=pr.cost_center_id,
                                              category_code=pr.category_code)
    try:
        decision = await budget_service.commit_document(
            session, tenant, ref_type="purchase_order", ref_id=po.id, amount=po.amount,
            currency=po.currency, cost_center_id=pr.cost_center_id,
            category_code=pr.category_code, actor_type="user", actor_id=created_by,
            reason=f"PO {po.code}", label=f"order {po.code}",
        )
    except budget_service.BudgetRefused as refused:
        # The one way past an over-cap refusal is the grant the requisition was approved on, and only
        # up to the ceiling that grant named. Any other refusal stands as it was raised.
        if refused.code != "budget_exceeded" or budget is None:
            raise
        inherited = await budget_service.find_override(session, tenant, budget,
                                                       ref_type="requisition", ref_id=pr.id)
        if not inherited:
            raise
        granted = numbers.parse_decimal(inherited["amount"]) or Decimal("0")
        granted_rate = await budget_service.get_fx_rate(
            session, inherited["currency"], budget.currency, tenant_id=tenant.id)
        ceiling = numbers.money(granted * granted_rate)
        rate = await budget_service.get_fx_rate(session, po.currency, budget.currency,
                                               tenant_id=tenant.id)
        if ceiling < numbers.money(po.amount * rate):
            needed = numbers.money(po.amount * rate)
            raise budget_service.BudgetRefused(
                f"Order {po.code} for {po.amount} {po.currency} exceeds the grant on requisition "
                f"{pr.code} ({ceiling} {budget.currency}) by {numbers.money(needed - ceiling)}: it "
                "needs its own grant.",
                code="budget_exceeded",
                detail={**refused.detail, "document": f"order {po.code}",
                        "grant_ceiling": str(ceiling), "grant_source": f"requisition {pr.code}",
                        "shortfall": str(numbers.money(needed - ceiling))},
            ) from refused
        decision = await budget_service.override_commit(
            session, tenant, budget, amount=po.amount, ref_type="purchase_order",
            ref_id=po.id, currency=po.currency, actor_id=inherited["granted_by"],
            reason=f"within the requisition grant ({granted} {inherited['currency']}): "
                   f"{inherited['reason']}",
        )
    # The reservation on the requisition is now carried by the order, not both. What is released is
    # what the ledger says the requisition still holds, not the estimate as it reads now: the estimate
    # can have been edited since the commitment was made, and releasing the wrong number leaves either
    # a reservation nobody will ever use or a hole in the envelope.
    try:
        await budget_service.release_document(session, tenant, cost_center_id=pr.cost_center_id,
                                              category_code=pr.category_code,
                                              ref_type="requisition", ref_id=pr.id,
                                              reason=f"hardened into {po.code}")
    except budget_service.BudgetError:
        log.warning("could not release requisition %s reservation on budget %s", pr.id,
                    budget.id if budget else pr.id)
    await audit(session, tenant_id=tenant.id, action="budget.po_committed", actor_id=created_by,
                entity_type="budget", entity_id=budget.id if budget else po.id,
                after={"po_id": po.id, "decision": budget_service.jsonable(decision),
                       "mode": decision.get("mode"),
                       "inherited_grant": decision.get("overridden", False)})


def render_po_html(tenant: Tenant, rfq: RFQ, supplier: Supplier, po: PurchaseOrder) -> str:
    """The order as printable HTML, written entirely in the tenant's language."""
    from app.services import documents

    def L(key: str) -> str:
        return documents.label(key, tenant)

    arabic = documents.is_rtl(tenant)
    supplier_name = (getattr(supplier, "name_ar", None) if arabic else None) or supplier.name
    place = ", ".join(part for part in (
        (getattr(supplier, "city_ar", None) if arabic else None) or getattr(supplier, "city", None),
        documents.country_text(getattr(supplier, "country", None), tenant)) if part)
    rows = "".join(
        f"<tr><td>{line['description']}</td><td style='text-align:end'>{line['quantity']} {line['uom']}</td>"
        f"<td style='text-align:end'>{documents.money(line['unit_price'], tenant, po.currency)}</td>"
        f"<td style='text-align:end'>{documents.money(line['line_total'], tenant, po.currency)}</td></tr>"
        for line in po.lines
    )
    return f"""<!doctype html><html lang="{documents.language(tenant)}" dir="{'rtl' if arabic else 'ltr'}">
<head><meta charset="utf-8">
<title>{po.code}</title>
<style>
 body{{font-family:'IBM Plex Sans Arabic',Arial,sans-serif;color:#16283f;margin:32px}}
 .brand{{letter-spacing:.14em;font-weight:700;color:#16283f}}
 .gold{{color:#a8841a}}
 table{{width:100%;border-collapse:collapse;margin-top:24px}}
 th,td{{border-bottom:1px solid #d9dce2;padding:10px;font-size:13px}}
 th{{text-align:start;color:#7a8494;font-weight:600}}
 .totals{{margin-top:16px;font-size:16px;font-weight:700}}
 .muted{{color:#7a8494;font-size:12px}}
</style></head><body>
<div class="brand">{L("brand")}</div>
<h1 style="font-size:22px">{L("purchase_order")} — <span class="gold">{po.code}</span></h1>
<p class="muted">{L("tenant_label")}: {tenant.name} · {L("rfq_label")}: {rfq.code} ·
 {L("issued")}: {po.issued_at.strftime('%Y-%m-%d') if po.issued_at else ''}</p>
<p><strong>{L("supplier_label")}:</strong> {supplier_name}{f" · {place}" if place else ""}</p>
<p><strong>{L("delivery_label")}:</strong> {rfq.incoterm} —
 {rfq.delivery_location or L("buyer_premises")} · <strong>{L("payment_label")}:</strong>
 {documents.payment_terms_text(rfq.payment_terms, tenant)}</p>
<table><thead><tr><th>{L("description")}</th><th style="text-align:end">{L("quantity")}</th>
<th style="text-align:end">{L("unit_price")}</th><th style="text-align:end">{L("line_total")}</th>
</tr></thead>
<tbody>{rows}</tbody></table>
<p class="totals">{L("total")}: <span class="gold">{documents.money(po.amount, tenant, po.currency)}</span></p>
<p class="muted">{L("tax_note")} {L("approval_note")}</p>
</body></html>"""


class _DefaultTenant:
    """What a document uses when the caller holds only the PO row: Arabic, the product's first language."""

    def __init__(self, currency: str) -> None:
        self.locale = "ar"
        self.currency = currency
        self.name = ""


def po_pdf(html: str, po: PurchaseOrder, *, tenant=None, rfq=None, supplier=None) -> bytes:
    """Render the purchase order as a designed page (ReportLab; no external binary needed).

    The page carries the Mantiq identity: the navy band with the mark and the document's own number,
    the supplier at the reading start, the order's facts at the end, the lines table and the total in
    the one place the eye goes first. `services.pdf_brand` holds the palette and the geometry, both
    taken from mantiq.solutions rather than invented here.

    Arabic needs more than a font: the letters must be shaped and the line must read right-to-left.
    `services.pdf_fonts` bundles Noto Naskh Arabic and shapes through HarfBuzz, so an Arabic line is
    drawn with that face; Latin-only text keeps Helvetica.

    The description column and each numeric column are anchored independently on purpose. Shaping a
    mixed Arabic/ASCII string as one run would reverse the ASCII digits with it (HarfBuzz shapes one
    direction per buffer), which is how Arabic PDFs end up with mirrored prices.

    ``tenant``/``rfq``/``supplier`` are optional so the many callers that only hold a PO row still get
    a correct document; when they are absent the facts block is simply shorter, never invented.
    """
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.pdfgen import canvas

    from app.services import documents
    from app.services import pdf_brand as brand
    from app.services.numbers import parse_decimal, plain

    # Every string on the page comes from the document vocabulary, in the tenant's language. A PO with
    # no tenant still renders (Arabic, the product's first language), never a half-translated page.
    doc_tenant = tenant or _DefaultTenant(po.currency)

    def L(key: str) -> str:
        return documents.label(key, doc_tenant)

    def amount(value) -> str:
        """One amount format: the shared formatter, fed the same parse the screen uses."""
        parsed = parse_decimal(value)
        return documents.money(parsed, doc_tenant, po.currency) if parsed is not None else str(value)

    rtl = documents.is_rtl(doc_tenant)
    issued = getattr(po, "issued_at", None)
    issued_text = issued.strftime("%Y-%m-%d") if issued else ""
    status = getattr(po, "status", None)

    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4)
    width, height = A4
    left, right = brand.MARGIN, width - brand.MARGIN
    usable = right - left

    pdf.setTitle(f"{L('purchase_order')} {po.code}")
    pdf.setAuthor("Mantiq Technologies")
    pdf.setSubject(L("purchase_order"))

    def page_footer() -> None:
        brand.footer(pdf, width, brand=L("brand"), note=L("approval_note"), rtl=rtl)

    def page_break() -> float:
        # every page carries the same frame: the quiet header, and the closing line
        y = brand.continuation(pdf, width, height, brand=L("brand"), code=po.code, rtl=rtl)
        page_footer()
        return y

    y = brand.band(pdf, width, height, brand=L("brand"), title=L("purchase_order"), code=po.code,
                   rtl=rtl, chip=documents.status_text(status, doc_tenant) if status else None)
    page_footer()

    # ---------------------------------------------------------------- the frame
    facts: list[tuple[str, str]] = []
    if tenant is not None and getattr(tenant, "name", None):
        facts.append((L("tenant_label"), tenant.name))
    if issued_text:
        facts.append((L("issued"), issued_text))
    if rfq is not None and getattr(rfq, "code", None):
        facts.append((L("rfq_label"), rfq.code))
    # The incoterm is deliberately not translated: it is the term on the shipping documents.
    incoterm = getattr(rfq, "incoterm", None) if rfq is not None else None
    delivery = getattr(rfq, "delivery_location", None) if rfq is not None else None
    if incoterm or delivery:
        facts.append((L("delivery_label"),
                      " — ".join(part for part in (incoterm, delivery or L("buyer_premises"))
                                 if part)))
    payment = documents.payment_terms_text(
        getattr(rfq, "payment_terms", None) if rfq is not None else None, doc_tenant)
    if payment:
        facts.append((L("payment_label"), payment))

    facts_width = usable * 0.46
    facts_x = left if rtl else right - facts_width
    party_width = usable - facts_width - brand.GUTTER
    party_x = right - party_width if rtl else left
    party_y = y
    if supplier is not None and getattr(supplier, "name", None):
        # One name, not the same name twice: the Arabic name when the document is Arabic and the row
        # actually carries one, otherwise the name it has.
        name = (getattr(supplier, "name_ar", None) if rtl else None) or supplier.name
        city = (getattr(supplier, "city_ar", None) if rtl else None) or getattr(supplier, "city", None)
        country = documents.country_text(getattr(supplier, "country", None), doc_tenant)
        place = ", ".join(part for part in (city, country) if part)
        # the label lines up with the first row of the facts panel, so the two blocks read as one band
        party_y = brand.party_block(pdf, party_x, y - 7.2 * mm, party_width,
                                    label=L("supplier_label"), value=name,
                                    detail=place or None, rtl=rtl)
    facts_y = brand.facts_block(pdf, facts_x, y, facts_width, facts, rtl=rtl)
    y = min(party_y, facts_y) - 9 * mm

    # ---------------------------------------------------------------- the lines
    columns = [L("description"), L("quantity"), L("unit_price"), L("line_total")]
    rows: list[list[str]] = []
    for line in po.lines:
        quantity = parse_decimal(line.get("quantity"))
        qty_text = (f"{plain(quantity)} {line.get('uom', '')}".strip()
                    if quantity is not None else str(line.get("quantity")))
        # One amount format across the documents: every amount on the page, line totals included, goes
        # through documents.money, so the PO and the invoice cannot print the same figure two ways.
        rows.append([str(line.get("description", "")), qty_text,
                     amount(line.get("unit_price")), amount(line.get("line_total"))])
    widths = documents._table_widths(columns, rows, usable)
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

    # ---------------------------------------------------------------- the total and the small print
    y -= 8 * mm
    block_h, block_bottom = 23 * mm, 30 * mm
    if y - block_h < block_bottom:
        pdf.showPage()
        y = page_break()
    total_width = usable * 0.52
    total_x = left if rtl else right - total_width
    note_width = usable - total_width - brand.GUTTER
    note_x = right - note_width if rtl else left
    brand.total_panel(pdf, total_x, y, total_width, label=L("total"),
                      amount=amount(po.amount), rtl=rtl)
    brand.note_panel(pdf, note_x, y, note_width, [L("tax_note")], rtl=rtl, min_height=23 * mm)

    pdf.showPage()
    pdf.save()
    return buffer.getvalue()


def po_excel(po: PurchaseOrder, tenant: Tenant | None = None) -> bytes:
    """The order as a spreadsheet, in the tenant's language, right-to-left when that language is Arabic.

    Headers, the total and the number format come from `app.services.documents`, so the sheet reads
    the same way as the PDF and the screen. English is not lost: an English tenant gets English
    headers and a left-to-right sheet.
    """
    import openpyxl

    from app.services import documents

    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = po.code
    documents.prepare_sheet(sheet, tenant, widths=[46, 12, 10, 16, 16])
    heading = documents.title("purchase_order", tenant, po.code) if tenant else f"Purchase Order {po.code}"
    sheet.append([heading, "", "", "", ""])
    if tenant is not None:
        sheet.append([documents.label("supplier", tenant), po.supplier_id, "", "", ""])
        sheet.append([documents.label("date", tenant), documents.date(po.issued_at, tenant), "", "", ""])
    sheet.append([documents.label("description", tenant), documents.label("quantity", tenant),
                  documents.label("uom", tenant), documents.label("unit_price", tenant),
                  documents.label("line_total", tenant)])
    for line in po.lines:
        sheet.append([line["description"], line["quantity"], line["uom"],
                      documents.money(line["unit_price"], tenant, po.currency) if tenant
                      else line["unit_price"],
                      documents.money(line["line_total"], tenant, po.currency) if tenant
                      else line["line_total"]])
    sheet.append([documents.label("total", tenant), "", "", "",
                  documents.money(po.amount, tenant, po.currency) if tenant else str(po.amount)])
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


async def export_to_erp(session: AsyncSession, tenant: Tenant, po: PurchaseOrder) -> dict:
    if po.status == "cancelled":
        # Pushing a cancelled order would create a live order in the ERP for a commitment this
        # platform has already given back: released here, counted there.
        return {"ok": False, "error": (f"Purchase order {po.code} was cancelled and cannot be pushed "
                                      "to the ERP.")}
    connector = registry.resolve("erp")
    payload = {"code": po.code, "rfq_code": "", "currency": po.currency, "amount": str(po.amount),
               "lines": po.lines, "supplier_id": po.supplier_id}
    result = await connector.export_purchase_order(payload)
    po.erp_status = "exported" if result.ok else "failed"
    po.document_html = f"{po.document_html}\n<!-- erp: {result.reference or result.error} -->"
    await session.flush()
    return {"ok": result.ok, "reference": result.reference, "error": result.error}
