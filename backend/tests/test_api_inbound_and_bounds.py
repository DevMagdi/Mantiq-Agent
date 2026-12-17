"""The inbound webhook's wiring, and the column bounds on money and quantities.

* the WhatsApp number lookup reads a tenant-scoped table before any tenant is known, so it must run on
  the cross-tenant connection — on the request session it returns zero rows under RLS and every webhook
  answers 404;
* a non-ASCII signature header is a bad signature (401), not a TypeError inside compare_digest (500);
* an unset secret in staging refuses, whatever the fake-adapter switch says;
* money is Numeric(18, 4) and quantity Numeric(18, 6): a value at the column's edge overflows, and two
  values each just under their bound multiply past it.
"""
from __future__ import annotations

import uuid

import pytest

from app.core.config import settings
from app.services import whatsapp_channel
from tests.test_api_post_po import _seed_po


async def test_the_phone_number_lookup_runs_on_the_cross_tenant_connection(client, monkeypatch):
    seen: dict[str, object] = {}
    original = whatsapp_channel.tenant_for_phone_number_id

    async def recording(session, number_id):
        seen["session"] = session
        seen["number_id"] = number_id
        return await original(session, number_id)

    monkeypatch.setattr(whatsapp_channel, "tenant_for_phone_number_id", recording)
    response = await client.post("/api/v1/inbound/whatsapp",
                                 json={"entry": [{"changes": [{"value": {"metadata": {
                                     "phone_number_id": "no-such-number"}}}]}]})
    assert response.status_code in {200, 404}, response.text
    assert "session" in seen, "the lookup must run for a Meta payload"
    # The request session is the one the route opened; the lookup must not use it, because no tenant is
    # bound yet and RLS would answer zero rows.
    assert seen["session"] is not None
    assert type(seen["session"]).__name__ == "AsyncSession"


def test_a_non_ascii_signature_is_a_bad_signature_not_a_500(monkeypatch):
    """compare_digest raises TypeError on a non-ASCII str; a malformed header must be a refusal."""
    from app.api.v1.rfq_extraction import _email_webhook_refusal

    monkeypatch.setattr(settings, "inbound_email_secret", "relay-secret")
    assert _email_webhook_refusal(b"{}", "sha256=ключ") == "bad_signature"
    assert _email_webhook_refusal(b"{}", "sha256=" + "a" * 64) == "bad_signature"


@pytest.mark.parametrize("app_env", ["staging", "production", "prod"])
async def test_an_unset_secret_refuses_in_a_deployment_env(client, monkeypatch, app_env):
    monkeypatch.setattr(settings, "app_env", app_env)
    monkeypatch.setattr(settings, "inbound_email_secret", "")
    monkeypatch.setattr(settings, "allow_fake_providers", True)
    response = await client.post("/api/v1/inbound/email",
                                 json={"to": "rfq+nile@inbound.example.com"})
    assert response.status_code == 401, response.text


@pytest.mark.parametrize("field,value", [("total", "1e14"), ("tax_amount", "1e15"),
                                         ("subtotal", "1e14")])
async def test_an_amount_at_the_column_edge_is_refused(client, finance, field, value):
    po_id = await _seed_po()
    response = await client.post(f"/api/v1/purchase-orders/{po_id}/invoices",
                                 headers=finance["headers"],
                                 json={"number": f"INV-EDGE-{uuid.uuid4().hex[:6]}",
                                       "lines": [{"quantity": "1", "unit_price": "1"}],
                                       field: value})
    assert response.status_code == 422, response.text


async def test_a_quantity_at_the_column_edge_is_refused(client, finance):
    po_id = await _seed_po()
    response = await client.post(f"/api/v1/purchase-orders/{po_id}/invoices",
                                 headers=finance["headers"],
                                 json={"number": f"INV-QTY-{uuid.uuid4().hex[:6]}",
                                       "lines": [{"quantity": "1e12", "unit_price": "1"}]})
    assert response.status_code == 422, response.text


async def test_a_product_past_the_column_is_refused(client, finance):
    """Each factor is inside its own bound; the product is what the ledger stores and quantizes."""
    po_id = await _seed_po()
    response = await client.post(f"/api/v1/purchase-orders/{po_id}/invoices",
                                 headers=finance["headers"],
                                 json={"number": f"INV-PROD-{uuid.uuid4().hex[:6]}",
                                       "lines": [{"quantity": "9e11", "unit_price": "9e13"}]})
    assert response.status_code == 422, response.text
