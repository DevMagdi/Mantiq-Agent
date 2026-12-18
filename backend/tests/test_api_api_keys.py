"""API keys: a minted key is accepted on a real path, scoped, and dead the moment it is revoked.

The control this replaces existed in name only - a key could be created and no request path accepted
one, and the create response said so in a note. These tests hold the three things that make a key a
control rather than a string in a table:

* a request carrying a valid key reaches a real endpoint and reads only its tenant's rows;
* a key without the scope is refused with 403 and names the scope it lacks, while a key that is
  unknown, revoked or absent is refused with 401 - the difference matters, because one sends an
  integrator to their permissions and the other to their credentials;
* revocation is not cached. The key that worked on one request is refused on the next one, in the same
  process, because a cached context outliving the row is how a revoked key keeps working.
"""
from __future__ import annotations

from sqlalchemy import select
from tenant_db import bound_session

from app.db.models.entities import ApiKey, Tenant

KEY_HEADER = "X-API-Key"


async def _mint(client, admin, *, scopes: list[str], name: str = "erp integration") -> dict:
    response = await client.post("/api/v1/api-keys", headers=admin["headers"],
                                 json={"name": name, "scopes": scopes})
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["honoured"] is True, body
    return body


def _auth(key: str) -> dict:
    return {KEY_HEADER: key}


async def test_a_valid_key_reads_its_scope_and_is_refused_a_scope_it_lacks(client, admin):
    minted = await _mint(client, admin, scopes=["po:read"])

    who = await client.get("/api/v1/machine/whoami", headers=_auth(minted["api_key"]))
    assert who.status_code == 200, who.text
    assert who.json()["tenant"]["slug"] == "nile", who.text
    assert who.json()["key"]["scopes"] == ["po:read"], who.text

    orders = await client.get("/api/v1/machine/purchase-orders", headers=_auth(minted["api_key"]))
    assert orders.status_code == 200, orders.text
    assert orders.json()["count"] == len(orders.json()["items"])

    refused = await client.get("/api/v1/machine/budgets", headers=_auth(minted["api_key"]))
    assert refused.status_code == 403, refused.text
    assert refused.json()["required_scope"] == "budget:read", refused.text


async def test_a_revoked_key_is_refused_on_the_very_next_request(client, admin):
    minted = await _mint(client, admin, scopes=["po:read"], name="to be revoked")
    key = minted["api_key"]
    assert (await client.get("/api/v1/machine/whoami", headers=_auth(key))).status_code == 200

    revoked = await client.delete(f"/api/v1/api-keys/{minted['id']}", headers=admin["headers"])
    assert revoked.status_code == 200, revoked.text

    # Same process, same connection pool, next request: no cache to outlive the row.
    after = await client.get("/api/v1/machine/whoami", headers=_auth(key))
    assert after.status_code == 401, after.text
    assert after.json()["code"] == "unauthorized", after.text

    async with bound_session(slug="nile") as session:
        row = (await session.execute(select(ApiKey).where(ApiKey.id == minted["id"]))).scalar_one()
    assert row.revoked_at is not None


async def test_no_key_and_an_unknown_key_are_both_refused_without_saying_which(client):
    absent = await client.get("/api/v1/machine/whoami")
    assert absent.status_code == 401, absent.text

    unknown = await client.get("/api/v1/machine/whoami", headers=_auth("pk_not-a-real-key"))
    assert unknown.status_code == 401, unknown.text
    # One message for unknown and revoked: which of the two would tell a guessed key it once existed.
    assert unknown.json()["detail"] == absent.json()["detail"] or "not valid" in unknown.json()["detail"]


async def test_a_key_cannot_be_minted_with_a_scope_that_writes(client, admin):
    refused = await client.post("/api/v1/api-keys", headers=admin["headers"],
                                json={"name": "too much", "scopes": ["approval:decide"]})
    assert refused.status_code == 422, refused.text
    body = refused.json()
    assert body["code"] == "api_key_scope_refused", body
    assert body["not_grantable"] == ["approval:decide"], body

    nonsense = await client.post("/api/v1/api-keys", headers=admin["headers"],
                                 json={"name": "nonsense", "scopes": ["read"]})
    assert nonsense.status_code == 422, nonsense.text
    assert nonsense.json()["unknown_scopes"] == ["read"], nonsense.text


async def test_a_key_reads_its_own_tenant_and_ignores_a_tenant_header(client, admin):
    minted = await _mint(client, admin, scopes=["po:read", "budget:read"], name="tenant proof")
    headers = {**_auth(minted["api_key"]), "X-Tenant-Slug": "someone-else"}
    who = await client.get("/api/v1/machine/whoami", headers=headers)
    assert who.status_code == 200, who.text
    assert who.json()["tenant"]["slug"] == "nile", who.text
    async with bound_session(slug="nile") as session:
        tenant = (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()
    assert who.json()["tenant"]["id"] == tenant.id, who.text


async def test_the_key_surface_reports_the_tenant_s_budget_enforcement_state(client, admin):
    """An integration has to be able to see whether this tenant refuses anything, not guess it."""
    minted = await _mint(client, admin, scopes=["budget:read"], name="budget reader")
    who = (await client.get("/api/v1/machine/whoami", headers=_auth(minted["api_key"]))).json()
    state = who["budget_enforcement"]
    assert state["mode"] in {"off", "enforce"}, state
    assert state["source"] in {"tenant", "deployment_default"}, state
    assert state["effect"] in {"records_only", "refuses_over_cap"}, state
    assert state["enforced"] is (state["mode"] == "enforce"), state


async def test_a_key_reaches_the_machine_surface_and_no_other_route(client, admin, buyer):
    """A key authenticates `/api/v1/machine/*` only: everything else still needs a session.

    This is the "cannot reach a write or an admin permission" half, stated as behaviour rather than
    as a comment: the same valid key presented to an admin route and to a write route is refused,
    because those routes never look at `X-API-Key` and a key is not a user with permissions.
    """
    minted = await _mint(client, admin, scopes=["po:read", "pr:read"], name="read only")

    admin_route = await client.get("/api/v1/api-keys", headers=_auth(minted["api_key"]))
    assert admin_route.status_code == 401, admin_route.text

    write_route = await client.post("/api/v1/intake/text", headers=_auth(minted["api_key"]),
                                    json={"text": "10 t rebar 16mm"})
    assert write_route.status_code == 401, write_route.text

    # The session-authenticated routes are unaffected: the key changed nothing about them.
    assert (await client.get("/api/v1/api-keys", headers=admin["headers"])).status_code == 200


async def test_a_key_minted_with_no_scopes_authenticates_nothing(client, admin):
    """`scopes: []` is a request for a key that may do nothing, and that is what it gets.

    It is stored empty, reported `honoured: false`, and every request carrying it is refused. The
    alternative - quietly granting the default read scope - is the silent grant this branch removes
    everywhere else, and it would leave a client believing it had asked for nothing.
    """
    created = await client.post("/api/v1/api-keys", headers=admin["headers"],
                                json={"name": "no scopes", "scopes": []})
    assert created.status_code == 201, created.text
    assert created.json()["honoured"] is False, created.text
    refused = await client.get("/api/v1/machine/whoami", headers=_auth(created.json()["api_key"]))
    assert refused.status_code == 403, (
        "a valid key with no honoured scope is a permissions problem, not a credential one")
