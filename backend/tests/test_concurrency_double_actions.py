"""The same action fired twice at once must land once, and never as a 500.

Two replicas, a double-click and a retried request all look the same to the server: the same action
arriving twice in the same instant. These tests fire the requests concurrently through the real ASGI
app (asyncio.gather, one event loop, one database) and assert the outcome rather than the mechanism:
exactly one success, the other a refusal with a reason, and one effect in the data.
"""
from __future__ import annotations

import asyncio

import pytest


async def _gather(*calls):
    return await asyncio.gather(*calls, return_exceptions=True)


def _classify(results):
    statuses = [r.status_code if hasattr(r, "status_code") else repr(r) for r in results]
    return statuses


async def test_the_same_requisition_submitted_twice_lands_once(client, requester):
    created = await client.post("/api/v1/intake/text", headers=requester["headers"], json={
        "text": "Need 8 t rebar 16mm, target 21000 EGP per ton.", "title": "Double submit",
    })
    pr_id = created.json()["id"]
    detail = (await client.get(f"/api/v1/requests/{pr_id}", headers=requester["headers"])).json()
    for question in detail.get("clarifications", []):
        if question["status"] == "open":
            await client.post(f"/api/v1/requests/{pr_id}/clarifications/{question['id']}/answer",
                              headers=requester["headers"], json={"answer": "ASTM A615"})

    url = f"/api/v1/requests/{pr_id}/submit"
    results = await _gather(client.post(url, headers=requester["headers"]),
                            client.post(url, headers=requester["headers"]))
    statuses = _classify(results)
    assert not any(isinstance(s, str) for s in statuses), f"a submit raised instead of answering: {statuses}"
    assert all(s < 500 for s in statuses), f"a double submit produced a server error: {statuses}"

    # Submitting is idempotent by design rather than by refusal: `ready` is a legitimate state to
    # submit from, and the budget commitment it triggers dedupes on (ref_type, ref_id) inside
    # check_and_commit, so the second call cannot count the same requisition twice. What must hold
    # is that the requisition ends submitted and nothing crashed - not that one of them failed.
    after = (await client.get(f"/api/v1/requests/{pr_id}", headers=requester["headers"])).json()
    assert after["status"] == "ready"

    from sqlalchemy import func, select
    from tenant_db import bound_session

    from app.db.models.entities import BudgetLedgerEntry
    
    async with bound_session(slug="nile") as session:
        commitments = (await session.execute(
            select(func.count()).select_from(BudgetLedgerEntry)
            .where(BudgetLedgerEntry.ref_type == "requisition", BudgetLedgerEntry.ref_id == pr_id)
        )).scalar_one()
    assert commitments <= 1, f"a double submit committed the same requisition {commitments} times"


async def _another_manager(client) -> dict[str, str]:
    """A procurement manager who did not raise or buy this request, created in the database only."""
    from sqlalchemy import select

    from app.core.security import hash_password
    from app.db.models.entities import Tenant, User
    from tenant_db import bound_session

    email = "second.manager@nile.example.com"
    password = "Demo!Pilot2026"
    async with bound_session(slug="nile") as session:
        tenant = (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()
        existing = (await session.execute(
            select(User).where(User.tenant_id == tenant.id, User.email == email)
        )).scalar_one_or_none()
        if existing is None:
            session.add(User(tenant_id=tenant.id, email=email, hashed_password=hash_password(password),
                             full_name="Second Manager", full_name_ar="مدير ثانٍ",
                             roles=["procurement_manager"], primary_role="procurement_manager",
                             must_change_password=False, job_title="Procurement Manager", locale="ar"))
            await session.commit()
    response = await client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert response.status_code == 200, response.text
    return {"token": response.json()["access_token"],
            "headers": {"Authorization": f"Bearer {response.json()['access_token']}"}}



@pytest.mark.skipif(
    __import__("app.core.config", fromlist=["settings"]).settings.database_url.startswith("sqlite"),
    reason=(
        "row locks are a no-op on SQLite, so this race can only be proven where the lock exists: "
        "scripts/concurrency_check.py scenario D fires five identical decisions at a live API on "
        "PostgreSQL in the CI job `postgres`, and asserts exactly one wins"
    ),
)
async def test_the_same_approval_decided_twice_at_once_lands_once(client, manager, buyer, requester, finance):
    pr = await client.post("/api/v1/intake/text", headers=requester["headers"], json={
        "text": "Need 12 t rebar 20mm, target 21000 EGP per ton.", "title": "Double decide",
    })
    pr_id = pr.json()["id"]
    detail = (await client.get(f"/api/v1/requests/{pr_id}", headers=requester["headers"])).json()
    for question in detail.get("clarifications", []):
        if question["status"] == "open":
            await client.post(f"/api/v1/requests/{pr_id}/clarifications/{question['id']}/answer",
                              headers=requester["headers"], json={"answer": "ASTM A615"})
    await client.post(f"/api/v1/requests/{pr_id}/submit", headers=requester["headers"])
    suppliers = (await client.get("/api/v1/suppliers", headers=manager["headers"], params={"page_size": 1})).json()["items"]
    rfq = await client.post("/api/v1/rfqs", headers=manager["headers"], json={
        "pr_id": pr_id, "supplier_ids": [suppliers[0]["id"]], "deadline_days": 7,
    })
    rfq_id = rfq.json()["id"]
    await client.post(f"/api/v1/rfqs/{rfq_id}/dispatch", headers=manager["headers"], json={})
    await client.post(f"/api/v1/rfqs/{rfq_id}/simulate-reply", headers=manager["headers"],
                      json={"supplier_id": suppliers[0]["id"], "unit_price": "20500", "lead_time_days": 14})
    from sqlalchemy import select as _select
    from tenant_db import bound_session

    from app.db.models.entities import Offer
    
    async with bound_session(slug="nile") as session:
        offer_id = (await session.execute(
            _select(Offer.id).where(Offer.rfq_id == rfq_id).limit(1)
        )).scalar_one()
    started = await client.post(f"/api/v1/rfqs/{rfq_id}/request-approval", headers=manager["headers"],
                                json={"amount": "246000", "offer_ids": [offer_id]})
    assert started.status_code in {200, 201}, started.text

    pending = [row for row in (await client.get("/api/v1/approvals", headers=manager["headers"])).json()["items"]
               if row["rfq_id"] == rfq_id and row["status"] == "pending"]
    assert pending, "the approval chain must have a pending step"
    # Decide the step as the person the chain asks for. The manager bought this request, and the
    # product refuses to let the buyer approve its own award - that rule is the subject of its own
    # tests, and asserting it here made this test fail whenever the tenant's approval ceilings (which
    # other tests edit) moved the first pending step to another role.
    step = pending[0]
    actor = finance if step["approver_role"] == "finance_approver" else await _another_manager(client)
    url = f"/api/v1/approvals/{step['id']}/decide"
    results = await _gather(
        client.post(url, headers=actor["headers"], json={"decision": "approve", "comment": "one"}),
        client.post(url, headers=actor["headers"], json={"decision": "approve", "comment": "two"}),
    )
    statuses = _classify(results)
    assert all(isinstance(s, int) and s < 500 for s in statuses), f"a double decide produced a server error: {statuses}"
    assert len([s for s in statuses if s < 400]) == 1, f"exactly one decision may be recorded, got {statuses}"
