"""The inbound e-mail webhook is authenticated, and its tenant comes from the address.

``POST /inbound/email`` had no signature check at all and picked the tenant from an ``x-tenant-slug``
header, so anyone who could reach the URL could inject a supplier reply — and therefore an offer at a
price of their choosing — into any tenant's pipeline. The session it opened was never bound to a tenant
either, so under row-level security it would have read nothing and written nothing while answering 200.

Now: an HMAC over the body when ``INBOUND_EMAIL_SECRET`` is set (and a refusal in a strict deployment
when it is not), the tenant from the ``rfq+<slug>@`` recipient address rather than a header, and the
session bound to that tenant before the first query.
"""
from __future__ import annotations

import hashlib
import hmac

from app.core.config import settings
from app.db.models.entities import ChannelMessage, Tenant  # noqa: F401  (schema reference)


def _sign(body: bytes, secret: str) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def _payload(to: str) -> dict:
    return {"message_id": "inbound-fixture-1", "from": "sales@supplier.example",
            "to": to, "subject": "RFQ reply", "body": "Unit price 21000 EGP per ton, lead time 14 days."}


async def test_an_unsigned_email_webhook_is_refused_when_a_secret_is_set(client, monkeypatch):
    monkeypatch.setattr(settings, "inbound_email_secret", "relay-secret")
    response = await client.post("/api/v1/inbound/email",
                                 json=_payload("rfq+nile@inbound.example.com"))
    assert response.status_code == 401, response.text


async def test_a_wrongly_signed_email_webhook_is_refused(client, monkeypatch):
    monkeypatch.setattr(settings, "inbound_email_secret", "relay-secret")
    response = await client.post("/api/v1/inbound/email", json=_payload("rfq+nile@inbound.example.com"),
                                 headers={"x-inbound-signature": "sha256=" + "0" * 64})
    assert response.status_code == 401, response.text


async def test_a_correctly_signed_email_webhook_is_processed(client, monkeypatch):
    monkeypatch.setattr(settings, "inbound_email_secret", "relay-secret")
    import json

    body = json.dumps(_payload("rfq+nile@inbound.example.com")).encode()
    response = await client.post("/api/v1/inbound/email", content=body,
                                 headers={"content-type": "application/json",
                                          "x-inbound-signature": _sign(body, "relay-secret")})
    assert response.status_code == 200, response.text
    assert response.json()["processed"] == 1


async def test_the_tenant_comes_from_the_recipient_address_not_a_header(client, monkeypatch):
    """A header cannot move the message: the address does, and the row lands in that tenant."""
    monkeypatch.setattr(settings, "inbound_email_secret", "")
    # The address names a real tenant and the header names one that does not. If the header were
    # consulted the answer would be 404; the address wins, so the message is accepted.
    response = await client.post("/api/v1/inbound/email",
                                 json=_payload("rfq+nile@inbound.example.com"),
                                 headers={"x-tenant-slug": "does-not-exist"})
    assert response.status_code == 200, response.text
    assert response.json()["processed"] == 1

    # And the header on its own cannot invent a tenant.
    header_only = await client.post("/api/v1/inbound/email", json=_payload("someone@example.com"),
                                    headers={"x-tenant-slug": "does-not-exist"})
    assert header_only.status_code == 404, header_only.text


async def test_an_unknown_recipient_is_a_404_not_a_guess(client, monkeypatch):
    """No address the platform recognises and no tenant that exists: refuse, never invent one."""
    monkeypatch.setattr(settings, "inbound_email_secret", "")
    response = await client.post("/api/v1/inbound/email", json=_payload("someone@example.com"),
                                 headers={"x-tenant-slug": "no-such-tenant"})
    assert response.status_code == 404, response.text
