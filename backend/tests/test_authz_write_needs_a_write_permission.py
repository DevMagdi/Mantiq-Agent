"""A read permission must never be enough to perform a write.

Four routes used to be guarded by a read permission alone, so a role that is read-only in that area
could start an approval chain, re-run a three-way match, seal an auditor package or write a
recommendation. Each case uses a role that holds the read permission and lacks the write one, and an
id that does not exist: a 403 proves the permission check runs before anything is loaded, and a 404
would prove it does not.
"""
from __future__ import annotations

import uuid

MISSING = str(uuid.uuid4())


async def test_an_auditor_cannot_write_through_a_read_permission(client, auditor, warehouse):
    """A read permission is not a write permission: the audit gate reads and never moves money."""
    for path, body in [
        (f"/api/v1/rfqs/{MISSING}/request-approval", {"amount": "1000"}),
        (f"/api/v1/rfqs/{MISSING}/recommend", {}),
    ]:
        resp = await client.post(path, headers=auditor["headers"], json=body)
        assert resp.status_code == 403, f"{path} must refuse the auditor, got {resp.status_code}: {resp.text[:200]}"
    # The stores hold no invoice permission at all, so the write is refused before the record is read.
    resp = await client.post(f"/api/v1/invoices/{MISSING}/match", headers=warehouse["headers"], json={})
    assert resp.status_code == 403, f"the stores must not match invoices, got {resp.status_code}"


async def test_a_buyer_cannot_seal_an_auditor_package(client, buyer, manager):
    """The buyer holds audit_package:read (viewing) and not audit_package:review (the package gate)."""
    resp = await client.post(f"/api/v1/purchase-orders/{MISSING}/audit-package",
                             headers=buyer["headers"], json={"accepted_by": "x"})
    assert resp.status_code == 403, f"expected 403, got {resp.status_code}: {resp.text[:200]}"


async def test_the_write_roles_still_get_past_the_permission_check(client, manager):
    """The change must not lock out the roles that do this work: they reach the lookup, not a 403."""
    resp = await client.post(f"/api/v1/rfqs/{MISSING}/request-approval",
                             headers=manager["headers"], json={"amount": "1000"})
    assert resp.status_code in {404, 422}, f"a permitted role should pass the permission check: {resp.status_code}"


async def test_a_requester_can_still_normalise_their_own_request_line(client, requester, buyer):
    """pr:verify must not lock the requester out of fixing their own request.

    The normalisation endpoint is reachable by two different jobs: the requester editing their own
    line (pr:update) and a buyer confirming extracted data (pr:verify). Requiring both broke the
    first one, which the intake suite caught.
    """
    created = await client.post("/api/v1/intake/text", headers=requester["headers"], json={
        "text": "Need 5 t rebar 12mm, target 21000 EGP per ton.", "title": "Normalise me",
    })
    pr_id = created.json()["id"]
    detail = (await client.get(f"/api/v1/requests/{pr_id}", headers=requester["headers"])).json()
    line_id = detail["lines"][0]["id"]
    resp = await client.post(f"/api/v1/requests/{pr_id}/lines/{line_id}/normalize",
                             headers=requester["headers"],
                             json={"taxonomy_code": "30102400"})
    assert resp.status_code == 200, resp.text
