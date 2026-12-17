#!/usr/bin/env python3
"""The frontend/API contract, proved against a running API instead of against a stub.

The backend suite and the frontend suite never meet: each side mocks the other. That is how a
screen came to post `api_key: ""` and delete a tenant's key while both suites stayed green.

This script drives the real API the way the screens do, in the order a person would, and fails on
the first contract break. It is deliberately small: it is a smoke test, not a second e2e suite.

    python scripts/contract_smoke.py --base-url http://127.0.0.1:8000
"""
from __future__ import annotations

import argparse
import sys
import uuid

import httpx

PASSWORD = "Demo!Pilot2026"
ADMIN = "admin@pilot.procureai"
BUYER = "buyer@nile.example.com"
REQUESTER = "requester@nile.example.com"
MANAGER = "manager@nile.example.com"

failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"  {'PASS' if ok else 'FAIL'}  {name}{'' if ok else '  -> ' + detail}")
    if not ok:
        failures.append(name)


def login(client: httpx.Client, email: str) -> dict[str, str]:
    resp = client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    if resp.status_code != 200:
        raise SystemExit(f"sign-in failed for {email}: {resp.status_code} {resp.text[:200]}")
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def page_of_every_list(client: httpx.Client, headers: dict[str, str]) -> None:
    """Every list screen's endpoint answers with a page, not a 404 and not a 500."""
    endpoints = [
        "/api/v1/requests", "/api/v1/rfqs", "/api/v1/suppliers", "/api/v1/purchase-orders",
        "/api/v1/approvals", "/api/v1/budgets", "/api/v1/extractions", "/api/v1/inbox",
        "/api/v1/audit", "/api/v1/users", "/api/v1/plants",
        "/api/v1/categories", "/api/v1/templates", "/api/v1/analytics/kpis", "/api/v1/dashboard",
        "/api/v1/settings", "/api/v1/integrations", "/api/v1/llm-config", "/api/v1/api-keys",
        "/api/v1/retention", "/api/v1/meta/capabilities",
    ]
    for path in endpoints:
        resp = client.get(path, headers=headers)
        check(f"GET {path}", resp.status_code == 200, f"{resp.status_code} {resp.text[:120]}")


def llm_key_survives_a_save_without_it(client: httpx.Client, headers: dict[str, str]) -> None:
    """A save that does not retype the key must keep it, whether the field is empty or absent."""
    base = {"provider": "anthropic", "model": "claude-sonnet-4-5", "base_url": "",
            "is_self_hosted": False, "monthly_token_budget": 1000000}
    first = client.put("/api/v1/llm-config", headers=headers, json={**base, "api_key": "sk-smoke-key"})
    check("PUT /llm-config stores a key", first.status_code == 200 and first.json().get("has_key") is True,
          first.text[:200])
    second = client.put("/api/v1/llm-config", headers=headers, json={**base, "api_key": ""})
    check("PUT /llm-config without a key keeps it",
          second.status_code == 200 and second.json().get("has_key") is True, second.text[:200])
    # The settings screen no longer posts an empty string at all: it omits the field when nobody
    # retyped the key. Both shapes have to keep the stored key, or the fix depends on which one the
    # browser happens to send.
    omitted = client.put("/api/v1/llm-config", headers=headers, json=base)
    check("PUT /llm-config with no api_key field keeps it",
          omitted.status_code == 200 and omitted.json().get("has_key") is True, omitted.text[:200])
    listed = client.get("/api/v1/llm-config", headers=headers).json()["items"]
    check("GET /llm-config still reports a stored key", any(row["has_key"] for row in listed),
          str(listed)[:200])


def api_key_lifecycle(client: httpx.Client, headers: dict[str, str]) -> None:
    created = client.post("/api/v1/api-keys", headers=headers,
                          json={"name": f"smoke-{uuid.uuid4().hex[:6]}", "scopes": []})
    check("POST /api-keys", created.status_code in {200, 201}, created.text[:200])
    body = created.json()
    check("a new key is reported as not honoured yet", body.get("honoured") is False, str(body)[:200])
    revoked = client.delete(f"/api/v1/api-keys/{body['id']}", headers=headers)
    check("DELETE /api-keys/{id}", revoked.status_code == 200, revoked.text[:200])


def approval_decision_end_to_end(client: httpx.Client) -> None:
    """One approval decided through the API, the way the approvals screen decides it."""
    requester = login(client, REQUESTER)
    buyer = login(client, BUYER)
    manager = login(client, MANAGER)

    created = client.post("/api/v1/intake/text", headers=requester, json={
        "text": f"Need 6 t rebar 12mm, target 21000 EGP per ton. smoke {uuid.uuid4().hex[:6]}",
        "title": "Contract smoke",
    })
    check("POST /intake/text", created.status_code in {200, 201}, created.text[:200])
    pr_id = created.json()["id"]
    detail = client.get(f"/api/v1/requests/{pr_id}", headers=requester).json()
    for question in detail.get("clarifications", []):
        if question["status"] == "open":
            client.post(f"/api/v1/requests/{pr_id}/clarifications/{question['id']}/answer",
                        headers=requester, json={"answer": "ASTM A615"})
    submitted = client.post(f"/api/v1/requests/{pr_id}/submit", headers=requester)
    check("POST /requests/{id}/submit", submitted.status_code in {200, 201}, submitted.text[:200])

    suppliers = client.get("/api/v1/suppliers", headers=buyer, params={"page_size": 1}).json()["items"]
    rfq = client.post("/api/v1/rfqs", headers=buyer, json={
        "pr_id": pr_id, "supplier_ids": [suppliers[0]["id"]], "deadline_days": 7,
    })
    check("POST /rfqs", rfq.status_code in {200, 201}, rfq.text[:200])
    rfq_id = rfq.json()["id"]
    check("POST /rfqs/{id}/dispatch",
          client.post(f"/api/v1/rfqs/{rfq_id}/dispatch", headers=buyer, json={}).status_code in {200, 201})
    check("POST /rfqs/{id}/simulate-reply", client.post(
        f"/api/v1/rfqs/{rfq_id}/simulate-reply", headers=buyer,
        json={"supplier_id": suppliers[0]["id"], "unit_price": "20500", "lead_time_days": 14},
    ).status_code in {200, 201})

    detail = client.get(f"/api/v1/rfqs/{rfq_id}", headers=buyer).json()
    offer_ids = [row["id"] for row in detail.get("offers", [])] or [
        row.get("offer_id") for row in detail.get("suppliers", []) if row.get("offer_id")
    ]
    started = client.post(f"/api/v1/rfqs/{rfq_id}/request-approval", headers=manager,
                          json={"amount": "123000", "offer_ids": offer_ids})
    check("POST /rfqs/{id}/request-approval", started.status_code in {200, 201}, started.text[:200])

    pending = [row for row in client.get("/api/v1/approvals", headers=manager).json()["items"]
               if row["rfq_id"] == rfq_id and row["status"] == "pending"]
    check("the approval inbox shows the pending step", bool(pending), "no pending step after request")
    if pending:
        decided = client.post(f"/api/v1/approvals/{pending[0]['id']}/decide", headers=manager,
                              json={"decision": "approve", "comment": "contract smoke"})
        check("POST /approvals/{id}/decide", decided.status_code == 200, decided.text[:200])


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    args = parser.parse_args()

    with httpx.Client(base_url=args.base_url, timeout=30.0) as client:
        print("health")
        check("GET /health", client.get("/health").status_code == 200)

        print("sign in")
        admin = login(client, ADMIN)
        me = client.get("/api/v1/auth/me", headers=admin)
        body = me.json() if me.status_code == 200 else {}
        email = (body.get("user") or body).get("email")
        check("GET /auth/me", me.status_code == 200 and email == ADMIN, me.text[:200])

        print("every list screen answers")
        page_of_every_list(client, admin)

        print("LLM key survives a save without it")
        llm_key_survives_a_save_without_it(client, admin)

        print("API key lifecycle")
        api_key_lifecycle(client, admin)

        print("one approval decided end to end")
        approval_decision_end_to_end(client)

    print()
    if failures:
        print(f"{len(failures)} contract check(s) failed: {', '.join(failures)}")
        return 1
    print("contract smoke: all checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
