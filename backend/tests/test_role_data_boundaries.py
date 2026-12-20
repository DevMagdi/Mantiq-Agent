"""The API keeps supplier identity and prices from the roles below procurement.

A screen that hides a number while the API still serves it is not a boundary. These tests call the
endpoints with each role's own token and assert on the payload, so the guard has to be in the
response, not in the React component.
"""
from __future__ import annotations

import json

import pytest

#: Roles that must never receive supplier identity: no names, no addresses, no quotes.
WITHOUT_SUPPLIER_DIRECTORY = ("buyer", "requester", "warehouse", "controller")


async def test_the_supplier_directory_is_refused(client, manager, buyer, requester, warehouse, controller):
    for role, session in (
        ("buyer", buyer), ("requester", requester), ("warehouse", warehouse), ("controller", controller),
    ):
        response = await client.get("/api/v1/suppliers?q=steel", headers=session["headers"])
        assert response.status_code == 403, f"{role} was served the supplier directory"

    allowed = await client.get("/api/v1/suppliers?q=steel", headers=manager["headers"])
    assert allowed.status_code == 200, "the procurement manager must still see suppliers"


async def test_a_purchase_order_carries_no_money_and_no_supplier_for_the_warehouse(client, warehouse, manager):
    # The order this test reads must be one that carries a supplier. The suite shares one database,
    # and other tests create bare orders (a cancellation needs no supplier) whose supplier id points
    # at nothing - reading "the first order" borrowed one of those and proved nothing.
    listed = await client.get("/api/v1/purchase-orders?page_size=50", headers=manager["headers"])
    assert listed.status_code == 200
    items = [row for row in listed.json()["items"] if row.get("supplier_name")]
    if not items:
        pytest.skip("no purchase order with a supplier is seeded")
    po_id = items[0]["id"]

    # The same order, to the role whose job it is: the numbers are all there.
    full = (await client.get(f"/api/v1/purchase-orders/{po_id}", headers=manager["headers"])).json()
    assert full["amount"] is not None
    assert full["supplier"] and full["supplier"]["name"]
    assert any(line["unit_price"] is not None for line in full["lines"])

    seen = await client.get(f"/api/v1/purchase-orders/{po_id}", headers=warehouse["headers"])
    assert seen.status_code == 200, "the warehouse needs the order to receive against"
    body = seen.json()
    assert body["amount"] is None, "the warehouse was served what the order costs"
    assert body["supplier"] is None, "the warehouse was served the supplier's identity"
    assert body["invoices"] == [], "the warehouse was served the supplier's invoices"
    for line in body["lines"]:
        assert line["unit_price"] is None and line["line_total"] is None, line
    # The printable copy is the same document as the prices, so it leaves with them. It used to stay
    # in the payload for every role: the fields were null and the whole order, priced, sat in an
    # HTML string beside them.
    assert body["document_html"] is None, "the printable order still carries the prices"

    # And nothing nested anywhere else in the payload carries the figure either.
    blob = json.dumps(body, ensure_ascii=False)
    assert full["amount"] not in blob, "a nested field still served the order's amount"
    for line in full["lines"]:
        if line["unit_price"] and line["unit_price"] not in ("0.0000",):
            assert line["unit_price"] not in blob, f"a nested field still served a unit price: {line}"


async def test_an_rfq_names_no_supplier_to_the_controller(client, controller, manager):
    listed = await client.get("/api/v1/rfqs?page_size=1", headers=manager["headers"])
    assert listed.status_code == 200
    items = listed.json()["items"]
    if not items:
        pytest.skip("no RFQ seeded")
    rfq_id = items[0]["id"]

    # The controller reads the RFQ to approve it - and gets no supplier record with it.
    seen = await client.get(f"/api/v1/rfqs/{rfq_id}", headers=controller["headers"])
    assert seen.status_code == 200, "the controller approves these; he must be able to open one"
    body = seen.json()
    assert body["suppliers"] == [], "the controller was served the invited suppliers"
    assert body["offers"] == [], "the controller was served the suppliers' quotes"
    assert body["messages"] == [], "the controller was served the supplier correspondence"
    assert body["lines"], "the RFQ itself, its lines and its target price stay"

    # The manager sees the whole record, which is what makes the assertions above meaningful.
    full = (await client.get(f"/api/v1/rfqs/{rfq_id}", headers=manager["headers"])).json()
    assert full["suppliers"], "the manager, whose record this is, is served the invitations"


async def test_the_buyer_cannot_open_an_rfq_at_all(client, buyer, manager):
    listed = await client.get("/api/v1/rfqs?page_size=1", headers=manager["headers"])
    items = listed.json().get("items", [])
    if not items:
        pytest.skip("no RFQ seeded")
    refused = await client.get(f"/api/v1/rfqs/{items[0]['id']}", headers=buyer["headers"])
    assert refused.status_code == 403, "the buyer / requester must not reach the sourcing record"


async def test_the_dashboard_names_no_supplier_below_procurement(client, manager, buyer, requester, warehouse, controller):
    """The dashboard's spend cut names suppliers; the roles below procurement get the totals only."""
    # The warehouse, the buyer and the requester have no report:read at all: the dashboard is not
    # their screen, so the request never reaches the payload.
    for role, session in (("buyer", buyer), ("requester", requester), ("warehouse", warehouse)):
        refused = await client.get("/api/v1/dashboard", headers=session["headers"])
        assert refused.status_code == 403, f"{role} was served the dashboard"

    # The controller reads spend - it is his job - and the supplier cut of it is empty.
    payload = (await client.get("/api/v1/dashboard", headers=controller["headers"])).json()
    assert payload["spend"]["by_supplier"] == [], "the controller was served the spend-by-supplier cut"
    assert payload["spend"]["by_category"], "the category cut stays; it names no supplier"
    assert "by_supplier" in payload["spend"], "the shape of the payload does not change by role"

    full = (await client.get("/api/v1/dashboard", headers=manager["headers"])).json()
    assert full["spend"]["by_supplier"], "procurement still sees who the spend went to"
