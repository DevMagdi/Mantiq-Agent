"""The public (no-login) routes must bind the token's tenant before they read anything.

A supplier holds a link and no account, so the token in the URL is the whole authorisation and the
tenant that issued it is the tenant the request belongs to. Nothing about a request's session says
which tenant that is: `get_session_dep` hands the route a session with no tenant bound.

The policies on `web_form_token` and `supplier_portal_token` match no row in that state - which is
what makes the tables safe - so the token lookup found nothing and every public route answered 404
for a perfectly valid link. It only ever showed on the production shape: the SQLite harness has no
policies at all, so the same lookup found the row and the suite stayed green while the deployed
product served 404 to every supplier.

The fix is the shape migration 0033 established for the inbound WhatsApp webhook: a SECURITY DEFINER
function that answers "which tenant owns this token" and nothing else (migration 0036), then that
tenant is bound on the request's session before any other read.

The first two tests are the ones that keep the claim honest: they assert the connection really is the
least-privilege role, and that the token tables really are invisible without a binding. Without them
a run on an owner connection would pass and prove nothing, which is how this stayed invisible.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select, text

from app.db.models.entities import RFQ, Supplier, Tenant, WebFormToken
from app.db.session import SessionLocal, tenant_session
from app.services import portal


async def _tenant() -> Tenant:
    """The seeded tenant. `tenant` is readable without a binding on purpose (bootstrap and sign-in
    need it), so this works on both backends."""
    async with SessionLocal() as session:
        return (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()


async def _form_token(rfq_id: str, supplier_id: str) -> str:
    tenant = await _tenant()
    async with tenant_session(tenant.id) as session:
        row = await portal.form_token_for(session, tenant.id, rfq_id, supplier_id, days=7)
        await session.commit()
        return row.token


async def _dispatched_rfq(client, buyer, manager, requester, *, title: str) -> tuple[str, str]:
    """An RFQ in the state a supplier's link is issued for.

    The same walk as `conftest.rfq_fixture`, but every direct write runs on a session bound to the
    tenant. The fixture in `conftest` does its last write on an unbound session, which the policies
    refuse, so a test that needs the production shape cannot borrow it.
    """
    from app.db.models.entities import RFQSupplier

    pr = await client.post("/api/v1/intake/text", headers=requester["headers"], json={
        "text": "Need 20 t rebar 16mm, target 21000 EGP per ton.", "title": title,
    })
    assert pr.status_code in {200, 201}, pr.text
    pr_id = pr.json()["id"]
    detail = (await client.get(f"/api/v1/requests/{pr_id}", headers=requester["headers"])).json()
    for question in detail.get("clarifications", []):
        if question["status"] == "open":
            await client.post(f"/api/v1/requests/{pr_id}/clarifications/{question['id']}/answer",
                              headers=requester["headers"], json={"answer": "ASTM A615 grade 60"})
    submitted = await client.post(f"/api/v1/requests/{pr_id}/submit", headers=requester["headers"])
    assert submitted.status_code in {200, 201}, submitted.text

    supplier = (await client.get("/api/v1/suppliers", headers=manager["headers"],
                                 params={"page_size": 1})).json()["items"][0]
    created = await client.post("/api/v1/rfqs", headers=manager["headers"], json={
        "pr_id": pr_id, "supplier_ids": [supplier["id"]], "deadline_days": 7, "title": title,
    })
    assert created.status_code in {200, 201}, created.text
    rfq_id = created.json()["id"]
    async with tenant_session((await _tenant()).id) as session:
        row = (await session.execute(select(RFQ).where(RFQ.id == rfq_id))).scalar_one()
        row.status = "sent"
        for invitation in (await session.execute(
                select(RFQSupplier).where(RFQSupplier.rfq_id == rfq_id))).scalars().all():
            invitation.status = "sent"
            invitation.sent_at = row.sent_at
        await session.commit()
    return rfq_id, supplier["id"]


# ------------------------------------------------------------------ the shape the proofs need
@pytest.mark.rls_shape
async def test_the_connection_really_is_the_least_privileged_role():
    async with SessionLocal() as session:
        user, bypass, superuser = (await session.execute(text(
            "SELECT current_user, (SELECT rolbypassrls FROM pg_roles WHERE rolname = current_user), "
            "(SELECT rolsuper FROM pg_roles WHERE rolname = current_user)"
        ))).one()
    assert user == "procureai_login", (
        f"these tests must run as the least-privilege login role, not {user}"
    )
    assert not bypass and not superuser, f"{user} bypasses row-level security"


@pytest.mark.rls_shape
async def test_an_unbound_session_cannot_read_the_token_tables():
    """The failure the fix removes, stated directly: no binding, no row - for a token that exists."""
    tenant = await _tenant()
    async with tenant_session(tenant.id) as session:
        existing = (await session.execute(select(WebFormToken.token).limit(1))).scalar_one_or_none()
    if existing is None:
        async with tenant_session(tenant.id) as session:
            supplier = (await session.execute(
                select(Supplier).where(Supplier.tenant_id == tenant.id))).scalars().first()
            rfq = (await session.execute(
                select(RFQ).where(RFQ.tenant_id == tenant.id))).scalars().first()
            assert supplier is not None and rfq is not None
            existing = (await portal.form_token_for(session, tenant.id, rfq.id, supplier.id)).token
            await session.commit()
    async with SessionLocal() as session:
        unbound = (await session.execute(
            select(func.count()).select_from(WebFormToken).where(WebFormToken.token == existing)
        )).scalar_one()
    assert unbound == 0, "an unbound session read a token row; the policies are not in force"


# ------------------------------------------------------------------ the lookup itself
@pytest.mark.rls_shape
async def test_the_lookup_function_answers_the_tenant_and_nothing_else():
    """One text value out: the tenant id. Not the row, not the RFQ, not the supplier."""
    tenant = await _tenant()
    async with tenant_session(tenant.id) as session:
        rfq = (await session.execute(select(RFQ).where(RFQ.tenant_id == tenant.id))).scalars().first()
        supplier = (await session.execute(
            select(Supplier).where(Supplier.tenant_id == tenant.id))).scalars().first()
        token = (await portal.form_token_for(session, tenant.id, rfq.id, supplier.id)).token
        await session.commit()

    async with SessionLocal() as session:
        # Asked with no tenant bound: exactly the state a public request arrives in.
        assert (await session.execute(
            select(text("current_setting('app.tenant_id', true)")))).scalar_one() == ""
        answered = (await session.execute(
            select(func.portal_tenant_for_token("form", token)))).scalar_one()
        assert answered == tenant.id
        # An unknown token, the wrong token space, and the empty string all answer nothing rather
        # than falling back to a default tenant.
        assert (await session.execute(
            select(func.portal_tenant_for_token("form", "not-a-real-token")))).scalar_one() is None
        assert (await session.execute(
            select(func.portal_tenant_for_token("supplier", token)))).scalar_one() is None
        assert (await session.execute(
            select(func.portal_tenant_for_token("form", "")))).scalar_one() is None


# ------------------------------------------------------------------ the routes themselves
async def test_a_valid_form_token_renders_and_accepts_a_quote(client, buyer, manager, requester):
    rfq_id, supplier_id = await _dispatched_rfq(client, buyer, manager, requester, title="Public form binding")
    token = await _form_token(rfq_id, supplier_id)

    view = await client.get(f"/api/v1/public/form/{token}")
    assert view.status_code == 200, view.text
    body = view.json()
    assert body["rfq"]["code"].startswith("RFQ-")
    assert body["lines"], "the form must render the RFQ's lines"

    submitted = await client.post(f"/api/v1/public/form/{token}", json={
        "currency": body["rfq"]["currency"], "lead_time_days": 14, "validity_days": 30,
        "lines": [{
            "description": body["lines"][0]["description"], "quantity": body["lines"][0]["quantity"],
            "uom": body["lines"][0]["uom"], "unit_price": "20950",
        }],
    })
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["ok"] is True
    assert submitted.json()["extraction_id"]


async def test_unknown_expired_and_closed_tokens_stay_distinguishable(client, buyer, manager, requester):
    """All three are refused, and a caller who holds the token can tell which one it hit."""
    unknown = await client.get("/api/v1/public/form/not-a-real-token")
    assert unknown.status_code == 404
    assert unknown.json()["code"] == "portal.link_invalid"

    rfq_id, supplier_id = await _dispatched_rfq(client, buyer, manager, requester, title="Portal refusals")
    token = await _form_token(rfq_id, supplier_id)

    async with tenant_session((await _tenant()).id) as session:
        row = (await session.execute(select(WebFormToken).where(WebFormToken.token == token))).scalar_one()
        row.expires_at = datetime.now(UTC) - timedelta(hours=1)
        await session.commit()
    expired = await client.get(f"/api/v1/public/form/{token}")
    assert expired.status_code in {400, 409, 422}, expired.text
    assert expired.json()["code"] == "portal.link_expired"

    async with tenant_session((await _tenant()).id) as session:
        row = (await session.execute(select(WebFormToken).where(WebFormToken.token == token))).scalar_one()
        row.expires_at = datetime.now(UTC) + timedelta(days=7)
        rfq = (await session.execute(select(RFQ).where(RFQ.id == rfq_id))).scalar_one()
        rfq.status = "closed"
        await session.commit()
    closed = await client.get(f"/api/v1/public/form/{token}")
    assert closed.status_code in {400, 409, 422}, closed.text
    assert closed.json()["code"] == "portal.rfq_closed"

    assert len({unknown.json()["code"], expired.json()["code"], closed.json()["code"]}) == 3


async def test_a_valid_supplier_portal_token_renders_and_masks_contacts(client):
    tenant = await _tenant()
    async with tenant_session(tenant.id) as session:
        supplier = (await session.execute(
            select(Supplier).where(Supplier.tenant_id == tenant.id))).scalars().first()
        link = await portal.create_portal_token(session, tenant, supplier.id, purpose="profile")
        await session.commit()
    token = link.rsplit("/", 1)[-1]

    view = await client.get(f"/api/v1/public/supplier/{token}")
    assert view.status_code == 200, view.text
    body = view.json()
    assert body["supplier"]["name"]
    assert body["requested"] == "profile"
    for contact in body["contacts"]:
        assert contact["email"] == "" or "***" in contact["email"]
        assert contact["phone"] == "" or contact["phone"].startswith("***")

    submitted = await client.post(f"/api/v1/public/supplier/{token}", json={
        "categories": ["STEEL"], "website": "https://example.com",
    })
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["pending_review"] is True
