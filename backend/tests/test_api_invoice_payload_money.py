"""An invoice line the API cannot read must be a 422, never a zero in the ledger.

``invoicing.create_invoice`` parses the payload with ``parse_decimal(...) or Decimal("0")``. That parser
is deliberately forgiving (it reads "2500 kg" and Arabic-Indic digits), but text with no number in it
at all returns None, and ``or Decimal("0")`` then turns "n/a" into a zero: a line of zero quantity at
zero price, stored as a real invoice and three-way matched as 0. The payload now refuses a value it
cannot read, and a negative amount, before the service sees it.
"""
from __future__ import annotations

import uuid

import pytest

from tests.test_api_post_po import _seed_po


def _invoice(**overrides) -> dict:
    payload = {
        "number": "INV-TYPED-1",
        "lines": [{"line_no": 1, "description": "Rebar 12mm", "uom": "t",
                   "quantity": "10", "unit_price": "20500"}],
        "tax_amount": "0",
    }
    payload.update(overrides)
    return payload


async def test_an_unreadable_quantity_is_refused(client, finance):
    po_id = await _seed_po()
    response = await client.post(f"/api/v1/purchase-orders/{po_id}/invoices",
                                 headers=finance["headers"],
                                 json=_invoice(number="INV-TYPED-Q",
                                               lines=[{"quantity": "n/a", "unit_price": "20500"}]))
    assert response.status_code == 422, response.text


async def test_an_unreadable_total_is_refused_rather_than_stored_as_zero(client, finance):
    po_id = await _seed_po()
    response = await client.post(f"/api/v1/purchase-orders/{po_id}/invoices",
                                 headers=finance["headers"],
                                 json=_invoice(number="INV-TYPED-T", total="n/a"))
    assert response.status_code == 422, response.text


@pytest.mark.parametrize("field,value", [("tax_amount", "-1"), ("subtotal", "abc"), ("total", "-0.01")])
async def test_a_negative_or_unreadable_amount_is_refused(client, finance, field, value):
    po_id = await _seed_po()
    response = await client.post(f"/api/v1/purchase-orders/{po_id}/invoices",
                                 headers=finance["headers"],
                                 json=_invoice(number=f"INV-TYPED-{field}", **{field: value}))
    assert response.status_code == 422, response.text


async def test_a_readable_invoice_is_still_recorded(client, finance):
    po_id = await _seed_po()
    response = await client.post(f"/api/v1/purchase-orders/{po_id}/invoices",
                                 headers=finance["headers"],
                                 json=_invoice(number=f"INV-TYPED-{uuid.uuid4().hex[:8]}",
                                               tax_amount="1000"))
    assert response.status_code == 201, response.text
    assert response.json()["ok"] is True
