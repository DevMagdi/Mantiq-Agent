"""The gate is idempotent per document in both modes, not only the one that enforces.

`check_and_commit` always had the "same document submitting again is not a second commitment" guard.
The enforcement-off arm of `commit_document` wrote straight to the ledger without it, so the default
mode - the one every existing install runs - left a second COMMIT row when the same requisition was
submitted twice, or submitted and then handed to RFQ creation (both call the gate for the same
reference). `available` is derived from the ledger, so that permanently understates the envelope, and
a tenant that later turns enforcement on is refused against commitments nobody made. The ledger is
append-only with no per-duplicate reversal, so the repair would be manual entries.

These four tests pin the guard in both modes and both routes, because a fix that only covers the path
the bug was reported on would leave the other half to be found the same way again.
"""
from __future__ import annotations

from decimal import Decimal

from tenant_db import bound_session
from test_api_budget import _budget, _code_to_budget, _ledger, _requisition, _tenant

from app.db.models.entities import BudgetLedgerEntry
from app.services import budget as budget_service


async def _prepared(client, requester, monkeypatch, *, enforcement: bool) -> dict:
    from app.core.config import settings

    monkeypatch.setattr(settings, "budget_enforcement_enabled", enforcement, raising=False)
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        budget = await _budget(session, tenant, amount="100000")
        await session.commit()
        budget_id, category = budget.id, budget.category_code
    pr_id = await _requisition(client, requester, total="2000")
    await _code_to_budget(pr_id, category=category, total="2000")
    return {"budget_id": budget_id, "pr_id": pr_id, "category": category}


async def _commits(budget_id: str) -> list[BudgetLedgerEntry]:
    return [entry for entry in await _ledger(budget_id) if entry.kind == budget_service.COMMIT]


async def _committed(budget_id: str) -> Decimal:
    async with bound_session(slug="nile") as session:
        state = await budget_service.budget_state(session, (await _tenant(session)).id, budget_id)
    return Decimal(state["committed"])


async def _create_rfq(client, manager, buyer, pr_id) -> None:
    suppliers = (await client.get("/api/v1/suppliers", headers=manager["headers"],
                                  params={"page_size": 1})).json()["items"]
    created = await client.post("/api/v1/rfqs", headers=manager["headers"], json={
        "pr_id": pr_id, "supplier_ids": [suppliers[0]["id"]], "deadline_days": 7,
    })
    assert created.status_code == 201, created.text


async def test_submitting_twice_records_one_commitment_with_enforcement_off(client, requester,
                                                                           monkeypatch):
    fixture = await _prepared(client, requester, monkeypatch, enforcement=False)
    for _ in range(2):
        response = await client.post(f"/api/v1/requests/{fixture['pr_id']}/submit",
                                     headers=requester["headers"])
        assert response.status_code == 200, response.text
    assert len(await _commits(fixture["budget_id"])) == 1, [
        (entry.kind, entry.ref_type, entry.ref_id) for entry in await _ledger(fixture["budget_id"])]
    assert await _committed(fixture["budget_id"]) == Decimal("2000.0000")


async def test_submit_then_rfq_records_one_commitment_with_enforcement_off(client, requester, buyer,
                                                                          monkeypatch):
    fixture = await _prepared(client, requester, monkeypatch, enforcement=False)
    assert (await client.post(f"/api/v1/requests/{fixture['pr_id']}/submit",
                              headers=requester["headers"])).status_code == 200
    await _create_rfq(client, manager, buyer, fixture["pr_id"])
    assert len(await _commits(fixture["budget_id"])) == 1, [
        (entry.kind, entry.ref_type, entry.ref_id) for entry in await _ledger(fixture["budget_id"])]
    assert await _committed(fixture["budget_id"]) == Decimal("2000.0000")


async def test_submitting_twice_records_one_commitment_with_enforcement_on(client, requester,
                                                                          monkeypatch):
    fixture = await _prepared(client, requester, monkeypatch, enforcement=True)
    for _ in range(2):
        response = await client.post(f"/api/v1/requests/{fixture['pr_id']}/submit",
                                     headers=requester["headers"])
        assert response.status_code == 200, response.text
    assert len(await _commits(fixture["budget_id"])) == 1
    assert await _committed(fixture["budget_id"]) == Decimal("2000.0000")


async def test_submit_then_rfq_records_one_commitment_with_enforcement_on(client, requester, buyer,
                                                                         monkeypatch):
    fixture = await _prepared(client, requester, monkeypatch, enforcement=True)
    assert (await client.post(f"/api/v1/requests/{fixture['pr_id']}/submit",
                              headers=requester["headers"])).status_code == 200
    await _create_rfq(client, manager, buyer, fixture["pr_id"])
    assert len(await _commits(fixture["budget_id"])) == 1
    assert await _committed(fixture["budget_id"]) == Decimal("2000.0000")
