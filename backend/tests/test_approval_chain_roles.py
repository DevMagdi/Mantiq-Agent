"""The approval chain cannot be completed by one person.

The chain exists so that one role cannot approve its own spending. A test that walks the happy path
proves the chain can be finished; it does not prove it cannot be finished by the wrong person, which
is the entire reason there is a chain. This walks it and, at every step, tries to decide it as
somebody who does not hold that step's role - the attempt must be refused with APPROVAL_WRONG_ROLE,
and the step must still be pending afterwards.

Found the hard way: a first version of the dashboard-delta test decided every step as the manager and
the finance step answered 422. Nothing in the suite had ever proved the handover between steps.
"""
from __future__ import annotations

import uuid

import pytest

pytestmark = pytest.mark.asyncio

# Personas by the role the step demands, plus one that must never be able to decide it.
ROLE_PERSONA = {"procurement_manager": "manager", "finance_approver": "finance", "controller": "controller"}
WRONG_PERSONA = {"procurement_manager": "finance", "finance_approver": "manager", "controller": "manager"}


async def _chain_to_the_end(client, requester, buyer, manager, personas) -> list[dict]:
    """Take a requisition to a fully approved award, returning the steps as they were decided."""
    suppliers = (await client.get("/api/v1/suppliers", headers=manager["headers"],
                                  params={"page_size": 1})).json()["items"]
    created = await client.post("/api/v1/intake/text", headers=requester["headers"], json={
        "text": f"Need 4 t rebar 12mm, target 21000 EGP per ton. chain {uuid.uuid4().hex[:6]}",
        "title": "Chain roles",
    })
    assert created.status_code in {200, 201}, created.text
    pr_id = created.json()["id"]
    detail = (await client.get(f"/api/v1/requests/{pr_id}", headers=requester["headers"])).json()
    for question in detail.get("clarifications", []):
        if question.get("status") == "open":
            await client.post(f"/api/v1/requests/{pr_id}/clarifications/{question['id']}/answer",
                              headers=requester["headers"], json={"answer": "ASTM A615"})
    assert (await client.post(f"/api/v1/requests/{pr_id}/submit",
                              headers=requester["headers"])).status_code in {200, 201}

    rfq = await client.post("/api/v1/rfqs", headers=manager["headers"], json={
        "pr_id": pr_id, "supplier_ids": [suppliers[0]["id"]], "deadline_days": 7})
    assert rfq.status_code in {200, 201}, rfq.text
    rfq_id = rfq.json()["id"]
    assert (await client.post(f"/api/v1/rfqs/{rfq_id}/dispatch",
                              headers=manager["headers"], json={})).status_code in {200, 201}
    assert (await client.post(f"/api/v1/rfqs/{rfq_id}/simulate-reply", headers=manager["headers"], json={
        "supplier_id": suppliers[0]["id"], "unit_price": "21000", "lead_time_days": 10,
    })).status_code in {200, 201}
    rfq_detail = (await client.get(f"/api/v1/rfqs/{rfq_id}", headers=manager["headers"])).json()
    offer_ids = [row["id"] for row in rfq_detail.get("offers", [])] or [
        row.get("offer_id") for row in rfq_detail.get("suppliers", []) if row.get("offer_id")]
    started = await client.post(f"/api/v1/rfqs/{rfq_id}/request-approval",
                                headers=manager["headers"], json={"offer_ids": offer_ids})
    assert started.status_code in {200, 201}, started.text

    decided: list[dict] = []
    for _ in range(10):  # a chain is a handful of steps; the bound stops a loop that never ends
        pending = [row for row in (await client.get("/api/v1/approvals", headers=manager["headers"]))
                   .json()["items"] if row["rfq_id"] == rfq_id and row["status"] == "pending"]
        if not pending:
            break
        step = pending[0]
        role = step.get("approver_role") or ""

        wrong = personas.get(WRONG_PERSONA.get(role, ""))
        if wrong is not None:
            refused = await client.post(f"/api/v1/approvals/{step['id']}/decide",
                                        headers=wrong["headers"],
                                        json={"decision": "approve", "comment": "wrong role"})
            assert refused.status_code == 422, (
                f"step {step.get('step_no')} for {role} was decided by a persona that does not hold it: "
                f"{refused.status_code} {refused.text[:200]}")
            assert refused.json().get("code") == "approval_wrong_role", refused.text[:200]

            still = [row for row in (await client.get("/api/v1/approvals", headers=manager["headers"]))
                     .json()["items"] if row["id"] == step["id"]][0]
            assert still["status"] == "pending", "a refused decision moved the step anyway"

        right = personas.get(ROLE_PERSONA.get(role, ""))
        assert right is not None, f"no persona in this test holds {role}; the chain grew a step"
        approved = await client.post(f"/api/v1/approvals/{step['id']}/decide",
                                     headers=right["headers"],
                                     json={"decision": "approve", "comment": "right role"})
        if approved.status_code == 422 and "APPROVAL_SELF_APPROVAL" in approved.text:
            # The holder of the step is the person who sourced the award, so segregation of duties
            # bars him. The administrator sits above the layers and decides it instead.
            approved = await client.post(f"/api/v1/approvals/{step['id']}/decide",
                                         headers=personas["admin"]["headers"],
                                         json={"decision": "approve", "comment": "above the layers"})
        assert approved.status_code == 200, f"{role} could not decide its own step: {approved.text[:200]}"
        decided.append({"role": role, "step_no": step.get("step_no")})
    return decided


async def test_every_step_refuses_a_person_who_does_not_hold_its_role(client, requester, buyer, manager, finance, controller, admin) -> None:
    personas = {"manager": manager, "finance": finance, "controller": controller, "admin": admin}
    decided = await _chain_to_the_end(client, requester, buyer, manager, personas)
    assert decided, "the chain produced no steps to check"
    # The chain is only a control if it takes more than one person to complete it.
    assert len({step["role"] for step in decided}) >= 2, (
        f"every step of the chain was decidable by one role: {decided}")
