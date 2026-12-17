"""The invoice and goods-receipt documents are downloadable, in the tenant's language.

`invoicing.invoice_document` and `receiving.receipt_document` existed with no route calling them, so
the product could show an invoice on screen and could not hand anyone the document. These tests fetch
the produced bytes over HTTP: a real PDF, the right file name, and the right language, which is the
tenant's own and not a request parameter.

The language assertion reads the PDF text with `pdftotext` when the binary is present, because
"different bytes" would also be true of a different font. Where it is absent the test still checks the
two renders differ and says so.
"""
from __future__ import annotations

import shutil
import subprocess
import tempfile
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from conftest import unique
from sqlalchemy import select
from tenant_db import bound_session

from app.db.models.entities import RFQ, AuditLog, PurchaseOrder, Supplier, Tenant

ARABIC_RANGE = range(0x0600, 0x0700)


async def _tenant() -> Tenant:
    async with bound_session(slug="nile") as session:
        return (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()


async def _seed_po() -> str:
    async with bound_session(slug="nile") as session:
        tenant = (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()
        rfq = (await session.execute(
            select(RFQ).where(RFQ.tenant_id == tenant.id).order_by(RFQ.created_at))).scalars().first()
        supplier = (await session.execute(
            select(Supplier).where(Supplier.tenant_id == tenant.id).order_by(Supplier.created_at)
        )).scalars().first()
        lines = [{"description": "Rebar 12mm B420D", "quantity": "100", "uom": "t",
                  "unit_price": "20500", "line_total": "2050000"}]
        po = PurchaseOrder(tenant_id=tenant.id, code=unique("PO-DOC"), rfq_id=rfq.id,
                           supplier_id=supplier.id, amount=Decimal("2050000"), currency="EGP",
                           status="issued", issued_at=datetime.now(UTC), lines=lines)
        session.add(po)
        await session.commit()
        return po.id


async def _receipt_and_invoice(client, manager, warehouse, finance) -> dict:
    po_id = await _seed_po()
    detail = (await client.get(f"/api/v1/purchase-orders/{po_id}", headers=manager["headers"])).json()
    await client.post(f"/api/v1/purchase-orders/{po_id}/ship", headers=manager["headers"],
                      params={"carrier": "Nile Logistics"})
    receipt = await client.post(f"/api/v1/purchase-orders/{po_id}/receipts", headers=warehouse["headers"],
                                json={"lines": [{"line_no": line["line_no"],
                                                 "received_qty": line["quantity"],
                                                 "accepted_qty": line["quantity"]}
                                                for line in detail["lines"]],
                                      "warehouse": "Cairo stores", "delivery_note_ref": unique("DN")})
    assert receipt.status_code == 201, receipt.text
    invoice = await client.post(f"/api/v1/purchase-orders/{po_id}/invoices", headers=finance["headers"],
                                json={"number": unique("INV-DOC"),
                                      "lines": [{"line_no": line["line_no"], "quantity": line["quantity"],
                                                 "unit_price": line["unit_price"]}
                                                for line in detail["lines"]],
                                      "due_date": (datetime.now(UTC) + timedelta(days=30)).isoformat()})
    assert invoice.status_code == 201, invoice.text
    return {"po_id": po_id, "receipt_id": receipt.json()["receipt_id"],
            "receipt_code": receipt.json()["code"], "invoice_id": invoice.json()["invoice_id"],
            "invoice_number": invoice.json()["number"]}


async def _set_locale(locale: str) -> None:
    async with bound_session(slug="nile") as session:
        tenant = (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()
        tenant.locale = locale
        await session.commit()


def _text_of(pdf: bytes) -> str | None:
    """The PDF's text, or None when poppler is not installed on this machine."""
    if not shutil.which("pdftotext"):
        return None
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as handle:
        handle.write(pdf)
        path = handle.name
    try:
        result = subprocess.run(["pdftotext", "-layout", path, "-"], capture_output=True, timeout=30)
        return result.stdout.decode("utf-8", errors="replace")
    finally:
        Path(path).unlink(missing_ok=True)


def _has_arabic(text: str) -> bool:
    return any(ord(char) in ARABIC_RANGE for char in text)


@pytest.mark.parametrize("kind", ["invoice", "receipt"])
async def test_the_document_downloads_as_a_pdf_named_after_the_record(client, manager, warehouse,
                                                                     finance, kind):
    ids = await _receipt_and_invoice(client, manager, warehouse, finance)
    path = (f"/api/v1/invoices/{ids['invoice_id']}/document" if kind == "invoice"
            else f"/api/v1/receipts/{ids['receipt_id']}/document")
    expected = ids["invoice_number"] if kind == "invoice" else ids["receipt_code"]

    response = await client.get(path, headers=manager["headers"])
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["content-disposition"] == f'attachment; filename="{expected}.pdf"'
    assert response.content.startswith(b"%PDF"), "the bytes must be a real PDF, not an HTML page"
    assert len(response.content) > 1500, "a one-page document is more than a header"

    async with bound_session(slug="nile") as session:
        tenant = (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()
        action = f"{kind}.document_downloaded" if kind == "invoice" else "receipt.document_downloaded"
        entry = (await session.execute(
            select(AuditLog).where(AuditLog.tenant_id == tenant.id, AuditLog.action == action,
                                   AuditLog.entity_id == (ids["invoice_id"] if kind == "invoice"
                                                          else ids["receipt_id"]))
        )).scalars().first()
    assert entry is not None, "downloading a document must leave a trail"


async def test_the_document_is_written_in_the_tenants_language(client, manager, warehouse, finance):
    ids = await _receipt_and_invoice(client, manager, warehouse, finance)
    path = f"/api/v1/invoices/{ids['invoice_id']}/document"

    await _set_locale("ar-EG")
    try:
        arabic = (await client.get(path, headers=manager["headers"])).content
        await _set_locale("en-GB")
        english = (await client.get(path, headers=manager["headers"])).content
    finally:
        await _set_locale("ar-EG")

    assert arabic != english, "the tenant language must reach the renderer"
    arabic_text, english_text = _text_of(arabic), _text_of(english)
    if arabic_text is None or english_text is None:  # pragma: no cover - environment without poppler
        print("pdftotext is not installed here: language checked by bytes only")
        return
    assert "Invoice" in english_text, english_text[:400]
    assert "Invoice" not in arabic_text, "an Arabic document must carry no English header"
    assert _has_arabic(arabic_text), arabic_text[:400]


async def test_another_tenants_documents_are_not_found(client, manager, warehouse, finance,
                                                       second_tenant):
    ids = await _receipt_and_invoice(client, manager, warehouse, finance)
    # The caller's own tenant still answers for its own record...
    assert (await client.get(f"/api/v1/invoices/{ids['invoice_id']}/document",
                             headers=manager["headers"])).status_code == 200
    # ...while an id from another tenant is a 404, not a 403 that would confirm it exists.
    other = await client.post("/api/v1/auth/login",
                              json={"email": "owner@isolation.example.com", "password": "Demo!Pilot2026"})
    if other.status_code == 200:
        headers = {"authorization": f"Bearer {other.json()['access_token']}"}
        assert (await client.get(f"/api/v1/invoices/{ids['invoice_id']}/document",
                                 headers=headers)).status_code == 404
        assert (await client.get(f"/api/v1/receipts/{ids['receipt_id']}/document",
                                 headers=headers)).status_code == 404


async def test_an_unknown_document_is_a_404_and_an_anonymous_call_is_401(client, manager):
    assert (await client.get("/api/v1/invoices/does-not-exist/document",
                             headers=manager["headers"])).status_code == 404
    assert (await client.get("/api/v1/receipts/does-not-exist/document",
                             headers=manager["headers"])).status_code == 404
    assert (await client.get("/api/v1/invoices/does-not-exist/document")).status_code == 401
