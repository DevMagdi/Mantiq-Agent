"""A shipment status is its own permission: the storekeeper ships, but never edits the order.

Marking a shipment as shipped used to sit behind `po:update`, which also closes an order. The
warehouse holds neither `po:update` nor the right to touch the order's own fields, so the person who
watches the lorry leave could not record it and the delivery stayed at "issued".

`shipment:update` covers the shipment status and nothing else. These tests prove both halves: the
storekeeper can ship, and every other purchase-order action stays closed to that role.
"""
from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from conftest import unique
from sqlalchemy import select
from tenant_db import bound_session

from app.core.rbac import ROLE_PERMISSIONS, permissions_for
from app.db.models.entities import RFQ, PurchaseOrder, Supplier, Tenant


async def _issued_po() -> str:
    async with bound_session(slug="nile") as session:
        tenant = (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()
        rfq = (await session.execute(
            select(RFQ).where(RFQ.tenant_id == tenant.id).order_by(RFQ.created_at)
        )).scalars().first()
        supplier = (await session.execute(
            select(Supplier).where(Supplier.tenant_id == tenant.id).order_by(Supplier.created_at)
        )).scalars().first()
        po = PurchaseOrder(tenant_id=tenant.id, code=unique("PO-SHIP"), rfq_id=rfq.id,
                           supplier_id=supplier.id, amount=Decimal("500000"), currency="EGP",
                           status="issued", issued_at=datetime.now(UTC),
                           lines=[{"description": "Rebar 16mm", "quantity": "20", "uom": "t",
                                   "unit_price": "25000", "line_total": "500000"}])
        session.add(po)
        await session.commit()
        return po.id


# --------------------------------------------------------------------- the matrix itself
def test_the_storekeeper_holds_the_shipment_permission_and_not_the_order_permission():
    warehouse = ROLE_PERMISSIONS["warehouse"]
    assert "shipment:update" in warehouse
    assert "po:update" not in warehouse, "po:update also closes an order: it is not the shipment right"


def test_the_roles_that_could_already_ship_still_can():
    for role in ("procurement_manager", "admin", "superadmin"):
        assert "shipment:update" in permissions_for([role]), role


def test_the_roles_that_never_ship_do_not_gain_it():
    for role in ("buyer", "finance_approver", "controller"):
        assert "shipment:update" not in permissions_for([role]), role


# --------------------------------------------------------------------- over HTTP
async def test_the_storekeeper_can_mark_a_shipment_shipped(client, warehouse):
    po_id = await _issued_po()
    shipped = await client.post(f"/api/v1/purchase-orders/{po_id}/ship", headers=warehouse["headers"],
                                params={"carrier": "Nile Logistics"})
    assert shipped.status_code == 200, shipped.text
    assert shipped.json()["ok"] is True


async def test_the_storekeeper_still_cannot_close_the_order(client, warehouse):
    po_id = await _issued_po()
    closed = await client.post(f"/api/v1/purchase-orders/{po_id}/close", headers=warehouse["headers"])
    assert closed.status_code == 403, closed.text
    assert closed.json()["required_permission"] == "po:update"


async def test_the_storekeeper_still_cannot_send_or_cancel_the_order(client, warehouse):
    po_id = await _issued_po()
    for path in (f"/api/v1/purchase-orders/{po_id}/send", f"/api/v1/purchase-orders/{po_id}/cancel"):
        refused = await client.post(path, headers=warehouse["headers"], json={"reason": "x"})
        assert refused.status_code == 403, f"{path} was not refused: {refused.status_code}"


async def test_the_storekeeper_still_cannot_export_the_order_or_see_its_money(client, warehouse):
    po_id = await _issued_po()
    export = await client.post(f"/api/v1/purchase-orders/{po_id}/export-erp", headers=warehouse["headers"])
    assert export.status_code == 403, export.text
    detail = await client.get(f"/api/v1/purchase-orders/{po_id}", headers=warehouse["headers"])
    assert detail.status_code == 200
    assert detail.json()["amount"] is None, "the shipment right must not open the order's money"


async def test_the_manager_ships_through_the_same_permission(client, manager):
    po_id = await _issued_po()
    shipped = await client.post(f"/api/v1/purchase-orders/{po_id}/ship", headers=manager["headers"],
                                params={"carrier": "Nile Logistics"})
    assert shipped.status_code == 200, shipped.text


async def test_a_buyer_cannot_ship(client, buyer):
    po_id = await _issued_po()
    refused = await client.post(f"/api/v1/purchase-orders/{po_id}/ship", headers=buyer["headers"])
    assert refused.status_code == 403, refused.text
