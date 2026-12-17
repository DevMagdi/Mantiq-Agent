"""A budget's ledger queries carry the tenant, and an override is revoked on its own envelope.

Two related holes in the budget surface:

* ``_sums`` (the batched committed/consumed derivation behind the list and the detail) filtered by
  ``budget_id`` alone, as did the ledger count on the detail. Every other query in the module carries
  ``tenant_id``; these relied on row-level security, which the SQLite fallback does not have and
  ``TENANT_RLS_ENABLED=false`` removes on PostgreSQL.
* ``POST /budgets/{a}/overrides/{override}/revoke`` read the budget from the path and then revoked
  ``override_id`` with no check that it belonged to that budget, so the path parameter was decoration.
"""
from __future__ import annotations

import uuid
from decimal import Decimal

from tenant_db import bound_session

from app.api.v1.budget import _sums
from app.db.models.entities import Tenant

PERIOD = {"period_start": "2026-01-01T00:00:00Z", "period_end": "2026-12-31T00:00:00Z"}


async def _budget(client, actor, *, amount: str = "500000") -> dict:
    response = await client.post("/api/v1/budgets", headers=actor["headers"], json={
        "name": f"Envelope {uuid.uuid4().hex[:6]}", "amount": amount, "currency": "EGP",
        "cost_center_id": f"cc-{uuid.uuid4().hex[:8]}", **PERIOD,
    })
    assert response.status_code == 201, response.text
    return response.json()


async def _grant(client, actor, budget_id: str) -> dict:
    response = await client.post(f"/api/v1/budgets/{budget_id}/overrides", headers=actor["headers"],
                                 json={"ref_type": "requisition", "ref_id": f"pr-{uuid.uuid4().hex[:8]}",
                                       "amount": "10000",
                                       "reason": "Board-approved exception for the Q4 shutdown order"})
    assert response.status_code == 201, response.text
    return response.json()


async def test_an_override_cannot_be_revoked_through_another_budget(client, admin):
    owner = await _budget(client, admin)
    other = await _budget(client, admin)
    override = await _grant(client, admin, owner["id"])

    wrong = await client.post(
        f"/api/v1/budgets/{other['id']}/overrides/{override['override_id']}/revoke",
        headers=admin["headers"], json={"reason": "not mine"})
    assert wrong.status_code == 404, wrong.text

    right = await client.post(
        f"/api/v1/budgets/{owner['id']}/overrides/{override['override_id']}/revoke",
        headers=admin["headers"], json={"reason": "no longer needed"})
    assert right.status_code == 200, right.text


async def test_the_ledger_derivation_is_scoped_to_the_tenant(client, admin):
    budget = await _budget(client, admin)
    async with bound_session(slug="nile") as session:
        tenant = (await session.execute(select_tenant())).scalar_one()
        mine = await _sums(session, tenant.id, [budget["id"]])
        somebody_else = await _sums(session, "00000000-0000-0000-0000-000000000000", [budget["id"]])
    assert set(mine) == {budget["id"]}
    assert somebody_else[budget["id"]]["commit"] == Decimal("0")


def select_tenant():
    from sqlalchemy import select

    return select(Tenant).where(Tenant.slug == "nile")
