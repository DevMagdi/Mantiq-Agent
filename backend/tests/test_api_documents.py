"""The invoice and goods-receipt documents are downloadable, in the tenant's language.

`invoicing.invoice_document` and `receiving.receipt_document` existed with no route calling them, so
the product could show an invoice on screen and could not hand anyone the document. These tests fetch
the produced bytes over HTTP: a real PDF, the right file name, and the right language, which is the
tenant's own and not a request parameter.

The language is checked twice, in two tests. The bytes must differ between the Arabic and the English
render, and the Arabic document's text must carry no English header: "different bytes" would also be
true of a different font, so the byte comparison alone cannot say the header was translated. Both run
everywhere. The text is read with `pdftotext` when poppler is installed and, where it is not, out of
the PDF itself, which is what the CI image has: a test that returns quietly when the tool is missing
is a test that passes without looking.
"""
from __future__ import annotations

import base64
import re
import shutil
import subprocess
import tempfile
import zlib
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


def _text_of(pdf: bytes) -> str:
    """The document's text: through `pdftotext` when poppler is here, read here when it is not.

    `pdftotext` reads every glyph run, Arabic included, so it is used when it is installed. It is not
    installed on the CI image, and the repository's count gate fails the production-shape job on any
    skip, so the fallback reads the document rather than skipping it: the text its Latin font draws,
    and the title the renderer took from the tenant's own label. Those are the facts the assertions
    need - the header word in the tenant's language, and its absence from the Arabic document. What
    the fallback cannot do is read a run of Arabic glyphs, so the Arabic-presence check reads the
    title, which carries the same label.
    """
    if shutil.which("pdftotext"):
        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as handle:
            handle.write(pdf)
            path = handle.name
        try:
            result = subprocess.run(["pdftotext", "-layout", path, "-"], capture_output=True,
                                    timeout=30)
            return result.stdout.decode("utf-8", errors="replace")
        finally:
            Path(path).unlink(missing_ok=True)
    return f"{_drawn_text(pdf)} {_document_title(pdf)}"


def _decode_stream(head: bytes, raw: bytes) -> bytes:
    """Undo the filters reportlab puts on a stream: ASCII85 first, then deflate."""
    data = raw
    if b"/ASCII85Decode" in head:
        body = data.strip()
        if body.endswith(b"~>"):
            body = body[:-2]
        data = base64.a85decode(body, adobe=False)
    if b"/FlateDecode" in head:
        data = zlib.decompressobj().decompress(data)
    return data


def _drawn_text(pdf: bytes) -> str:
    """The text the document draws in its Latin font, which is stored literally.

    Arabic runs are written as glyph codes in an embedded subset font and are not readable here; that
    is what `pdftotext` is for, and what the title check stands in for.
    """
    pieces: list[str] = []
    position = 0
    while True:
        start = pdf.find(b"stream", position)
        if start < 0:
            break
        head = pdf[max(0, start - 300):start]
        body = start + len(b"stream")
        if pdf[body:body + 2] == b"\r\n":
            body += 2
        elif pdf[body:body + 1] in {b"\n", b"\r"}:
            body += 1
        end = pdf.find(b"endstream", body)
        if end < 0:
            break
        try:
            data = _decode_stream(head, pdf[body:end])
        except Exception:  # noqa: BLE001 - a stream that will not decode carries no text to assert on
            data = b""
        if b"BT" in data:
            pieces.append(data.decode("latin-1", "replace"))
        position = end + len(b"endstream")
    return " ".join(pieces)


def _document_title(pdf: bytes) -> str:
    """The title the renderer set on the document, from the same label it draws in the band."""
    found = re.search(rb"/Title\s*\(((?:[^()\\]|\\.)*)\)", pdf)
    if not found:
        return ""
    raw = _unescaped(found.group(1))
    if raw.startswith(b"\xfe\xff"):
        return raw[2:].decode("utf-16-be", "replace")
    return raw.decode("latin-1", "replace")


def _unescaped(raw: bytes) -> bytes:
    """A PDF literal string with its backslash escapes resolved, octal ones included."""
    out = bytearray()
    index = 0
    while index < len(raw):
        char = raw[index:index + 1]
        if char != b"\\":
            out += char
            index += 1
            continue
        octal = re.match(rb"[0-7]{1,3}", raw[index + 1:])
        if octal:
            out.append(int(octal.group(0), 8) & 0xFF)
            index += 1 + len(octal.group(0))
            continue
        nxt = raw[index + 1:index + 2]
        out += {b"n": b"\n", b"r": b"\r", b"t": b"\t", b"b": b"\b", b"f": b"\f"}.get(nxt, nxt)
        index += 2
    return bytes(out)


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


async def _renders_in_both_languages(client, manager, warehouse, finance) -> tuple[bytes, bytes]:
    """The same invoice downloaded with the tenant set to Arabic and then to English."""
    ids = await _receipt_and_invoice(client, manager, warehouse, finance)
    path = f"/api/v1/invoices/{ids['invoice_id']}/document"

    await _set_locale("ar-EG")
    try:
        arabic = (await client.get(path, headers=manager["headers"])).content
        await _set_locale("en-GB")
        english = (await client.get(path, headers=manager["headers"])).content
    finally:
        await _set_locale("ar-EG")
    return arabic, english


async def test_the_document_is_written_in_the_tenants_language(client, manager, warehouse, finance):
    """The renderer follows the tenant's language, not a request parameter: the bytes differ."""
    arabic, english = await _renders_in_both_languages(client, manager, warehouse, finance)
    assert arabic != english, "the tenant language must reach the renderer"


async def test_the_arabic_document_has_no_english_header(client, manager, warehouse, finance):
    """The same fact read out of the PDF's text: the header is translated, not merely re-rendered."""
    arabic, english = await _renders_in_both_languages(client, manager, warehouse, finance)
    if not shutil.which("pdftotext"):
        assert _drawn_text(arabic).strip(), (
            "the fallback reader found no drawn text; 'no English header' would then be proven by the "
            "document title alone"
        )
    arabic_text, english_text = _text_of(arabic), _text_of(english)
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
