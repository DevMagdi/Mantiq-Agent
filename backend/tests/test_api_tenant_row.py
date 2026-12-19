"""One tenant-scoped fetch rule, proven on the helper and on the routes that use it.

Every route that takes an id from the path needs the same three things: the row exists, it belongs to
the caller's tenant, and a foreign id answers 404 rather than 403 so the response is not an existence
oracle. That rule was hand-written in twelve modules. It now lives in `app.api.deps.tenant_row`, and
these tests hold the rule from both ends: the helper on its own, and the routes that call it.
"""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from conftest import DEMO_PASSWORD, unique
from sqlalchemy import select
from tenant_db import bound_session, tenant_id_for

from app.api.deps import tenant_row
from app.core.errors import NotFound
from app.db.models.entities import RFQ, PurchaseOrder, Supplier, Tenant, User

PO_MESSAGE = "Purchase order not found."


async def _nile_tenant_id() -> str:
    return await tenant_id_for("nile")


async def _seed_po() -> str:
    """A purchase order in the Nile tenant, so a foreign caller has something real to be refused."""
    async with bound_session(slug="nile") as session:
        tenant = (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()
        rfq = (await session.execute(
            select(RFQ).where(RFQ.tenant_id == tenant.id).order_by(RFQ.created_at)
        )).scalars().first()
        supplier = (await session.execute(
            select(Supplier).where(Supplier.tenant_id == tenant.id).order_by(Supplier.created_at)
        )).scalars().first()
        po = PurchaseOrder(
            tenant_id=tenant.id, code=unique("PO-STRUCT"), rfq_id=rfq.id, supplier_id=supplier.id,
            amount=Decimal("1500"), currency="EGP", status="issued", issued_at=datetime.now(UTC),
            lines=[{"description": "Structural review line", "quantity": "1", "uom": "ea",
                    "unit_price": "1500", "line_total": "1500"}],
        )
        session.add(po)
        await session.commit()
        return po.id


async def _second_tenant_headers(client) -> dict:
    login = await client.post("/api/v1/auth/login",
                              json={"email": "owner@isolation.example.com", "password": DEMO_PASSWORD})
    assert login.status_code == 200, login.text
    return {"authorization": f"Bearer {login.json()['access_token']}"}


# ------------------------------------------------------------------ the helper
async def test_the_row_is_returned_to_its_own_tenant():
    po_id = await _seed_po()
    tenant_id = await _nile_tenant_id()
    async with bound_session(slug="nile") as session:
        row = await tenant_row(session, PurchaseOrder, po_id, tenant_id=tenant_id, message=PO_MESSAGE)
        assert row.id == po_id


async def test_a_foreign_tenant_gets_not_found_not_forbidden():
    po_id = await _seed_po()
    async with bound_session(slug="nile") as session:
        with pytest.raises(NotFound) as excinfo:
            await tenant_row(session, PurchaseOrder, po_id, tenant_id="isolation-co",
                             message=PO_MESSAGE)
        assert str(excinfo.value) == PO_MESSAGE


async def test_a_missing_row_and_a_foreign_row_answer_the_same_way():
    """No existence oracle: the two refusals must be indistinguishable."""
    po_id = await _seed_po()
    async with bound_session(slug="nile") as session:
        foreign = pytest.raises(NotFound)
        with foreign as foreign_info:
            await tenant_row(session, PurchaseOrder, po_id, tenant_id="isolation-co",
                             message=PO_MESSAGE)
        with pytest.raises(NotFound) as missing_info:
            await tenant_row(session, PurchaseOrder, unique("does-not-exist"), tenant_id="isolation-co",
                             message=PO_MESSAGE)
    assert str(foreign_info.value) == str(missing_info.value)


@pytest.mark.parametrize("row_id", [
    "", "not-a-uuid", "0", "x" * 300, "' OR '1'='1", "00000000-0000-0000-0000-000000000000",
])
async def test_a_malformed_id_is_not_found_and_never_a_server_error(row_id):
    async with bound_session(slug="nile") as session:
        with pytest.raises(NotFound):
            await tenant_row(session, PurchaseOrder, row_id, tenant_id="isolation-co",
                             message=PO_MESSAGE)


# ------------------------------------------------------------------ the routes that use it
async def test_a_second_tenants_admin_reads_the_first_tenants_po_as_404(client, second_tenant):
    po_id = await _seed_po()
    headers = await _second_tenant_headers(client)
    resp = await client.get(f"/api/v1/purchase-orders/{po_id}", headers=headers)
    assert resp.status_code == 404, resp.text
    assert resp.json().get("detail") == PO_MESSAGE


async def test_the_owner_still_reads_its_own_po(client, buyer, manager):
    po_id = await _seed_po()
    resp = await client.get(f"/api/v1/purchase-orders/{po_id}", headers=manager["headers"])
    assert resp.status_code == 200, resp.text
    assert resp.json()["id"] == po_id


@pytest.mark.parametrize("route", [
    "/api/v1/purchase-orders/{id}",
    "/api/v1/purchase-orders/{id}/timeline",
    "/api/v1/budgets/{id}",
    "/api/v1/rfqs/{id}",
])
async def test_a_malformed_id_on_a_tenant_scoped_route_is_404(client, buyer, manager, route):
    resp = await client.get(route.format(id="not-a-uuid"), headers=manager["headers"])
    assert resp.status_code == 404, resp.text


async def test_two_simultaneous_reads_of_a_foreign_row_both_answer_404(client, second_tenant):
    """Double-fire: the refusal must not depend on a single request's state."""
    po_id = await _seed_po()
    headers = await _second_tenant_headers(client)
    responses = await asyncio.gather(
        client.get(f"/api/v1/purchase-orders/{po_id}", headers=headers),
        client.get(f"/api/v1/purchase-orders/{po_id}", headers=headers),
    )
    assert [r.status_code for r in responses] == [404, 404]


async def test_a_role_taken_away_mid_flow_stops_the_read(client, buyer, manager):
    """The permission is re-read per request; a revoked role must not still reach the row."""
    po_id = await _seed_po()
    assert (await client.get(f"/api/v1/purchase-orders/{po_id}",
                             headers=manager["headers"])).status_code == 200
    async with bound_session(slug="nile") as session:
        user = (await session.execute(
            select(User).where(User.email == "buyer@nile.example.com")
        )).scalar_one()
        original = list(user.roles or [])
        user.roles = []
        await session.commit()
    try:
        # The row is read by the account whose role was just taken away, not by someone else.
        resp = await client.get(f"/api/v1/purchase-orders/{po_id}", headers=buyer["headers"])
        assert resp.status_code == 403, resp.text
    finally:
        async with bound_session(slug="nile") as session:
            user = (await session.execute(
                select(User).where(User.email == "buyer@nile.example.com")
            )).scalar_one()
            user.roles = original
            await session.commit()
