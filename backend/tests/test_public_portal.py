"""No-login supplier surfaces: signed links, expiry, untrusted input handling (FR-PORTAL-*)."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import select
from tenant_db import bound_session, tenant_id_for

from app.db.models.entities import RFQ, Supplier, WebFormToken


async def _form_token(client, manager) -> str:
    """The sourcing record is the manager's; the portal token is minted off it."""
    rfqs = await client.get("/api/v1/rfqs", headers=manager["headers"])
    open_rfqs = [row for row in rfqs.json()["items"] if row["status"] not in {"closed", "cancelled"}]
    # The tokens belong to the buyer's tenant: an unbound session sees none of them, which reads
    # exactly like "this RFQ has no form token" and turned every test in this file into a 404.
    async with bound_session(manager["user"]["tenant"]["id"]) as session:
        for rfq_row in open_rfqs:
            token = (await session.execute(
                select(WebFormToken).where(WebFormToken.rfq_id == rfq_row["id"]).limit(1)
            )).scalar_one_or_none()
            if token:
                return token.token
    return ""


async def test_public_form_requires_no_auth_and_shows_lines(client, buyer, manager) -> None:
    token = await _form_token(client, manager)
    assert token
    resp = await client.get(f"/api/v1/public/form/{token}")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["lines"] and body["rfq"]["code"]
    assert "unit_price" in body["fields"]
    assert "supplier" in body


async def test_public_form_submission_creates_offer_pending_review(client, buyer, manager) -> None:
    token = await _form_token(client, manager)
    resp = await client.post(f"/api/v1/public/form/{token}", json={
        "currency": "EGP",
        "lead_time_days": 7,
        "payment_terms": "Net 30",
        "lines": [{"description": "Rebar 12mm", "unit_price": "20,400", "quantity": "2500", "uom": "kg"}],
    })
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert body["extraction_id"] and body["offer_id"]
    assert body["needs_review"] is True
    # A public submission must never silently become a verified offer.
    extractions = await client.get("/api/v1/extractions", headers=manager["headers"])
    rows = [row for row in extractions.json()["items"] if row["id"] == body["extraction_id"]]
    assert rows and rows[0]["status"] in {"parsed", "needs_review"}


async def test_public_form_rejects_invalid_payloads(client, buyer, manager) -> None:
    token = await _form_token(client, manager)
    empty = await client.post(f"/api/v1/public/form/{token}", json={"lines": []})
    assert empty.status_code == 422
    bad_price = await client.post(f"/api/v1/public/form/{token}", json={
        "lines": [{"description": "X", "unit_price": "0", "quantity": "1"}]})
    assert bad_price.status_code == 422
    bad_currency = await client.post(f"/api/v1/public/form/{token}", json={
        "currency": "XYZ", "lines": [{"description": "X", "unit_price": "10", "quantity": "1"}]})
    assert bad_currency.status_code == 422


async def test_unknown_and_expired_tokens_are_rejected(client) -> None:
    unknown = await client.get("/api/v1/public/form/not-a-real-token")
    assert unknown.status_code == 404
    # The token is minted fresh for this run and removed afterwards. A prepared database outlives a
    # run, so a fixed value collided with the row the previous run left behind, and a leftover row on
    # an open RFQ is what `_form_token` hands the next run instead of a live link.
    expired_token = f"expired-{uuid4().hex}"
    async with bound_session(await tenant_id_for()) as session:
        token = (await session.execute(select(WebFormToken).limit(1))).scalar_one()
        expired = WebFormToken(tenant_id=token.tenant_id, rfq_id=token.rfq_id, supplier_id=token.supplier_id,
                               token=expired_token,
                               expires_at=datetime.now(UTC) - timedelta(days=1))
        session.add(expired)
        await session.commit()
    try:
        resp = await client.get(f"/api/v1/public/form/{expired_token}")
        assert resp.status_code == 422
        # The code is the contract; the sentence is rendered in the tenant's language.
        assert resp.json()["code"] == "portal.link_expired", resp.json()
    finally:
        async with bound_session(await tenant_id_for()) as session:
            row = (await session.execute(
                select(WebFormToken).where(WebFormToken.token == expired_token))).scalar_one_or_none()
            if row is not None:
                await session.delete(row)
                await session.commit()


async def test_closed_rfq_form_is_refused(client, buyer) -> None:
    """A link that outlives its RFQ must stop working, not quietly accept a quote.

    The seed binds form tokens to open RFQs only, so this test used to skip whenever that stayed
    true - which is always. A skipped test proves nothing, so the token is minted here instead: the
    case under test is exactly a token whose RFQ has closed.
    """
    async with bound_session(await tenant_id_for()) as session:
        rfq = (await session.execute(select(RFQ).where(RFQ.status == "closed"))).scalars().first()
        assert rfq is not None, "the demo seed must ship a closed RFQ for this test"
        supplier = (await session.execute(select(Supplier).where(Supplier.tenant_id == rfq.tenant_id))).scalars().first()
        assert supplier is not None
        token = WebFormToken(
            tenant_id=rfq.tenant_id, rfq_id=rfq.id, supplier_id=supplier.id,
            token=f"closed-rfq-{uuid4().hex}", expires_at=datetime.now(UTC) + timedelta(days=7),
        )
        session.add(token)
        await session.commit()
        value = token.token
    resp = await client.get(f"/api/v1/public/form/{value}")
    assert resp.status_code in (409, 422), resp.text


async def test_supplier_portal_link_and_profile(client, manager) -> None:
    suppliers = await client.get("/api/v1/suppliers", headers=manager["headers"])
    supplier_id = suppliers.json()["items"][0]["id"]
    link = await client.post(f"/api/v1/suppliers/{supplier_id}/portal-link", headers=manager["headers"])
    assert link.status_code == 200, link.text
    token = link.json()["url"].rstrip("/").split("/")[-1]
    view = await client.get(f"/api/v1/public/supplier/{token}")
    assert view.status_code == 200
    assert view.json()["supplier"]["name"]
    # Contact details are masked for the public page.
    for contact in view.json()["contacts"]:
        assert "***" in contact["email"] or not contact["email"]
    submitted = await client.post(f"/api/v1/public/supplier/{token}", json={
        "categories": ["STEEL"], "website": "https://updated.example.com"})
    assert submitted.status_code == 200
    assert submitted.json()["pending_review"] is True
