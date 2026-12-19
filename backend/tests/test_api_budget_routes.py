"""The budget HTTP surface: envelopes, derived state, the ledger drill-down and requisition coding.

These are route-level tests on the real app object (real routers, real RBAC, real services) against
the harness database. They prove the contract the screens depend on:

* money crosses the wire as decimal strings and the derived numbers come from the ledger;
* a refusal is never a bare 409 — it carries a stable ``code`` the Arabic UI translates, plus the
  budget, the amount requested and what is available;
* the list's batched state equals the service's own derivation, so the two cannot drift;
* the coding step sets a requisition's cost centre and category, resolves the envelope it charges,
  and refuses to re-code a document that is already committed;
* permissions and tenancy hold: a requester reads scope options but not budgets, a buyer reads but
  cannot create an envelope, and another tenant's budget is a 404.
"""
from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy import select
from tenant_db import bound_session

from app.db.models.entities import (
    AuditLog,
    Budget,
    Category,
    CostCenter,
    PurchaseRequisition,
    Tenant,
)
from app.services import budget as budget_service

PERIOD = {"period_start": "2026-01-01T00:00:00Z", "period_end": "2026-12-31T00:00:00Z"}


async def _tenant(session) -> Tenant:
    return (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()


def _scope() -> dict:
    """A unique cost centre per test: two envelopes cannot overlap on the same scope and period."""
    return {"cost_center_id": f"cc-{uuid.uuid4().hex[:8]}"}


async def _create(client, actor, *, amount: str = "100000", currency: str = "EGP", **overrides) -> dict:
    payload = {
        "name": "Steel envelope", "name_ar": "مظروف الصلب",
        "amount": amount, "currency": currency, **PERIOD, **_scope(), **overrides,
    }
    response = await client.post("/api/v1/budgets", headers=actor["headers"], json=payload)
    assert response.status_code == 201, response.text
    return response.json()


async def _requisition(client, requester, *, title: str = "Budget coding fixture") -> str:
    created = await client.post("/api/v1/intake/text", headers=requester["headers"], json={
        "text": "Need 10 t rebar 16mm, target 20500 EGP per ton.", "title": title,
    })
    assert created.status_code == 201, created.text
    pr_id = created.json()["id"]
    detail = (await client.get(f"/api/v1/requests/{pr_id}", headers=requester["headers"])).json()
    for question in detail.get("clarifications", []):
        if question["status"] == "open":
            await client.post(
                f"/api/v1/requests/{pr_id}/clarifications/{question['id']}/answer",
                headers=requester["headers"], json={"answer": "ASTM A615"},
            )
    return pr_id


async def _set_estimate(pr_id: str, amount: str) -> None:
    """The intake fixture leaves the estimate at zero; a commitment needs something to commit."""
    async with bound_session(slug="nile") as session:
        pr = (await session.execute(
            select(PurchaseRequisition).where(PurchaseRequisition.id == pr_id))).scalar_one()
        pr.total_estimate = Decimal(amount)
        await session.commit()


async def _cost_center(tenant_id: str) -> CostCenter:
    async with bound_session(slug="nile") as session:
        centre = CostCenter(tenant_id=tenant_id, code=f"CC{uuid.uuid4().hex[:6]}".upper(),
                            name="Fabrication", name_ar="التصنيع", is_active=True)
        session.add(centre)
        await session.commit()
        return centre


async def _category(tenant_id: str) -> Category:
    async with bound_session(slug="nile") as session:
        category = Category(tenant_id=tenant_id, code=f"CAT-{uuid.uuid4().hex[:6]}",
                            name="Rebar", name_ar="حديد التسليح")
        session.add(category)
        await session.commit()
        return category


# ------------------------------------------------------------------ reads
async def test_a_new_envelope_reports_its_cap_and_an_empty_ledger(client, manager):
    created = await _create(client, manager, amount="250000")
    assert created["state"]["cap"] == "250000.0000"
    assert created["state"]["committed"] == "0.0000"
    assert created["state"]["consumed"] == "0.0000"
    assert created["state"]["available"] == "250000.0000"
    assert created["state"]["pct_used"] == 0.0
    assert created["status"] == "active"
    # Decimal strings, never floats: JSON has no exact decimal and the UI parses these.
    for field in ("amount",):
        assert isinstance(created[field], str)

    # Filter by the envelope's own code: the unfiltered first page is ordered by period then code, so
    # it stops containing a just-created row once the tenant holds more than one page of envelopes.
    listed = (await client.get("/api/v1/budgets", headers=manager["headers"],
                               params={"q": created["code"]})).json()
    row = next(item for item in listed["items"] if item["id"] == created["id"])
    assert row["code"] == created["code"]
    assert row["state"]["available"] == "250000.0000"

    detail = await client.get(f"/api/v1/budgets/{created['id']}", headers=manager["headers"])
    assert detail.status_code == 200
    assert detail.json()["ledger_entries"] == 0
    state = (await client.get(f"/api/v1/budgets/{created['id']}/state",
                              headers=manager["headers"])).json()
    assert state["cap"] == "250000.0000"
    assert state["enforcement_enabled"] is False, "the feature ships off by default"


async def test_the_list_state_equals_the_service_derivation(client, manager):
    created = await _create(client, manager, amount="10000")
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        budget = (await session.execute(
            select(Budget).where(Budget.id == created["id"]))).scalar_one()
        await budget_service.commit(session, tenant, budget, amount=Decimal("3000"),
                                    ref_type="requisition", ref_id=f"pr-{uuid.uuid4().hex[:6]}")
        await budget_service.consume(session, tenant, budget, amount=Decimal("1200"),
                                     ref_type="invoice", ref_id=f"inv-{uuid.uuid4().hex[:6]}")
        await session.commit()
        service_state = await budget_service.budget_state(session, tenant.id, budget.id)

    detail = (await client.get(f"/api/v1/budgets/{created['id']}", headers=manager["headers"])).json()
    listed = (await client.get("/api/v1/budgets?page_size=200", headers=manager["headers"])).json()
    row = next(item for item in listed["items"] if item["id"] == created["id"])
    for view in (detail["state"], row["state"]):
        assert Decimal(view["committed"]) == Decimal(service_state["committed"])
        assert Decimal(view["consumed"]) == Decimal(service_state["consumed"])
        assert Decimal(view["available"]) == Decimal(service_state["available"])
        # `committed` is the *outstanding* commitment (consumption nets out of it), so the share of
        # the cap that has ever been committed is committed + consumed = 3000 of 10000.
        assert view["pct_used"] == pytest.approx(30.0)
        assert view["pct_consumed"] == pytest.approx(12.0)
        assert view["over_cap"] is False


# ------------------------------------------------------------------ refusals
async def test_an_overlapping_envelope_is_refused_with_a_translatable_code(client, manager):
    scope = _scope()
    await _create(client, manager, **scope)
    response = await client.post("/api/v1/budgets", headers=manager["headers"], json={
        "name": "Second envelope", "name_ar": "مظروف ثانٍ", "amount": "5000", "currency": "EGP",
        **PERIOD, **scope,
    })
    assert response.status_code == 422, response.text
    body = response.json()
    assert body["code"] == "budget_overlap"
    assert "already covers that scope" in body["detail"]


async def test_a_backwards_period_is_refused(client, manager):
    response = await client.post("/api/v1/budgets", headers=manager["headers"], json={
        "name": "Backwards", "name_ar": "معكوس", "amount": "1000", "currency": "EGP",
        "period_start": "2026-12-31T00:00:00Z", "period_end": "2026-01-01T00:00:00Z", **_scope(),
    })
    assert response.status_code == 422
    assert response.json()["code"] == "budget_invalid_period"


async def test_a_negative_cap_is_refused_on_create_and_on_update(client, manager):
    bad = await client.post("/api/v1/budgets", headers=manager["headers"], json={
        "name": "Negative", "name_ar": "سالب", "amount": "-1", "currency": "EGP",
        **PERIOD, **_scope(),
    })
    assert bad.status_code == 422
    assert bad.json()["code"] == "budget_negative_amount"

    created = await _create(client, manager)
    patched = await client.patch(f"/api/v1/budgets/{created['id']}", headers=manager["headers"],
                                 json={"amount": "-5"})
    assert patched.status_code == 422
    assert patched.json()["code"] == "budget_negative_amount"


async def test_an_unknown_currency_is_refused(client, manager):
    response = await client.post("/api/v1/budgets", headers=manager["headers"], json={
        "name": "Zloty", "name_ar": "زلوتي", "amount": "1000", "currency": "PLN",
        **PERIOD, **_scope(),
    })
    assert response.status_code == 422
    assert response.json()["code"] == "budget_unknown_currency"


async def test_another_tenants_envelope_is_not_found(client, manager, second_tenant):
    async with bound_session(second_tenant.id) as session:
        foreign = await budget_service.create_budget(
            session, second_tenant, code=f"B-{uuid.uuid4().hex[:6]}", name="Foreign",
            name_ar="خارجي", period_start=datetime(2026, 1, 1, tzinfo=UTC),
            period_end=datetime(2026, 12, 31, tzinfo=UTC),
            # Unique per run: a fixed scope collides with the previous run's envelope on the same
            # database, and the suite has to be re-runnable without a reset.
            cost_center_id=f"cc-x-{uuid.uuid4().hex[:6]}",
            category_code=None, amount=Decimal("1000"), currency="EGP", actor_id=None,
        )
        await session.commit()
        foreign_id = foreign.id
    response = await client.get(f"/api/v1/budgets/{foreign_id}", headers=manager["headers"])
    assert response.status_code == 404


# ------------------------------------------------------------------ writes
async def test_update_recaps_closes_and_audits(client, manager):
    created = await _create(client, manager, amount="40000")
    patched = await client.patch(f"/api/v1/budgets/{created['id']}", headers=manager["headers"],
                                 json={"amount": "55000", "status": "closed", "notes": "Q4 top-up"})
    assert patched.status_code == 200, patched.text
    body = patched.json()
    assert body["amount"] == "55000.0000"
    assert body["status"] == "closed"
    assert body["notes"] == "Q4 top-up"
    assert body["state"]["available"] == "55000.0000"

    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        entry = (await session.execute(
            select(AuditLog).where(AuditLog.tenant_id == tenant.id,
                                   AuditLog.action == "budget.updated",
                                   AuditLog.entity_id == created["id"])
        )).scalars().first()
    assert entry is not None, "a cap change must leave an audit row"
    assert entry.before["amount"] == "40000.0000"
    assert entry.after["amount"] == "55000.0000"


# ------------------------------------------------------------------ ledger drill-down
async def test_the_ledger_filters_paginates_and_totals(client, manager):
    created = await _create(client, manager, amount="90000")
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        budget = (await session.execute(
            select(Budget).where(Budget.id == created["id"]))).scalar_one()
        for index, kind in enumerate(("requisition", "requisition", "invoice")):
            await budget_service.commit(session, tenant, budget, amount=Decimal("1000"),
                                        ref_type=kind, ref_id=f"ref-{index}-{uuid.uuid4().hex[:4]}",
                                        reason=f"movement {index}")
        await session.commit()

    page = (await client.get(f"/api/v1/budgets/{created['id']}/ledger?page_size=2",
                             headers=manager["headers"])).json()
    assert page["total"] == 3
    assert len(page["items"]) == 2
    assert page["totals"]["commit"] == "3000.0000"
    assert page["budget"]["code"] == created["code"]
    assert all(isinstance(item["amount_base"], str) for item in page["items"])

    filtered = (await client.get(
        f"/api/v1/budgets/{created['id']}/ledger?ref_type=invoice", headers=manager["headers"])).json()
    assert filtered["total"] == 1
    assert filtered["items"][0]["ref_type"] == "invoice"

    by_kind = (await client.get(f"/api/v1/budgets/{created['id']}/ledger?kind=commit",
                                headers=manager["headers"])).json()
    assert by_kind["total"] == 3

    searched = (await client.get(f"/api/v1/budgets/{created['id']}/ledger?q=movement 2",
                                 headers=manager["headers"])).json()
    assert searched["total"] == 1

    unknown = await client.get(f"/api/v1/budgets/{created['id']}/ledger?kind=refund",
                               headers=manager["headers"])
    assert unknown.status_code == 422
    assert unknown.json()["code"] == "budget_unknown_kind"


# ------------------------------------------------------------------ coding
async def test_coding_a_requisition_resolves_the_envelope_it_charges(client, requester, manager):
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
    centre = await _cost_center(tenant.id)
    category = await _category(tenant.id)
    budget = await _create(client, manager, amount="75000", cost_center_id=centre.id,
                           category_code=category.code)

    pr_id = await _requisition(client, requester)
    before = (await client.get(f"/api/v1/requests/{pr_id}/coding",
                               headers=requester["headers"])).json()
    assert before["coded"] is False and before["budget"] is None

    coded = await client.patch(f"/api/v1/requests/{pr_id}/coding", headers=requester["headers"],
                               json={"cost_center_id": centre.id, "category_code": category.code})
    assert coded.status_code == 200, coded.text
    body = coded.json()
    assert body["coded"] is True
    assert body["cost_center_code"] == centre.code
    assert body["category_name"] == "Rebar"
    assert body["budget"]["id"] == budget["id"]
    assert body["budget"]["state"]["available"] == "75000.0000"

    async with bound_session(slug="nile") as session:
        pr = (await session.execute(
            select(PurchaseRequisition).where(PurchaseRequisition.id == pr_id))).scalar_one()
        assert pr.cost_center_id == centre.id
        assert pr.category_code == category.code
        entry = (await session.execute(
            select(AuditLog).where(AuditLog.action == "budget.requisition_coded",
                                   AuditLog.entity_id == pr_id))).scalars().first()
    assert entry is not None
    assert entry.after["category_code"] == category.code


async def test_coding_accepts_a_cost_centre_by_code_and_refuses_an_unknown_one(client, requester):
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
    centre = await _cost_center(tenant.id)
    pr_id = await _requisition(client, requester)

    by_code = await client.patch(f"/api/v1/requests/{pr_id}/coding", headers=requester["headers"],
                                 json={"cost_center_id": centre.code})
    assert by_code.status_code == 200, by_code.text
    assert by_code.json()["cost_center_id"] == centre.id, "the code resolves to the row's id"

    unknown = await client.patch(f"/api/v1/requests/{pr_id}/coding", headers=requester["headers"],
                                 json={"cost_center_id": "NOPE-1"})
    assert unknown.status_code == 422
    assert unknown.json()["code"] == "budget_unknown_cost_center"

    unknown_category = await client.patch(f"/api/v1/requests/{pr_id}/coding",
                                          headers=requester["headers"],
                                          json={"category_code": "NOT-A-CATEGORY"})
    assert unknown_category.status_code == 422
    assert unknown_category.json()["code"] == "budget_unknown_category"


async def test_a_committed_requisition_cannot_be_recoded(client, requester, manager):
    """Once submit has committed money against the coding, re-coding would orphan that commitment."""
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
    centre = await _cost_center(tenant.id)
    category = await _category(tenant.id)
    await _create(client, manager, amount="500000", cost_center_id=centre.id,
                  category_code=category.code)
    pr_id = await _requisition(client, requester)
    await _set_estimate(pr_id, "4000")
    coded = await client.patch(f"/api/v1/requests/{pr_id}/coding", headers=requester["headers"],
                               json={"cost_center_id": centre.id, "category_code": category.code})
    assert coded.status_code == 200, coded.text
    assert coded.json()["locked"] is False

    submitted = await client.post(f"/api/v1/requests/{pr_id}/submit", headers=requester["headers"])
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["budget"] is not None, "the submit committed against the envelope"

    response = await client.patch(f"/api/v1/requests/{pr_id}/coding", headers=requester["headers"],
                                  json={"cost_center_id": centre.id})
    assert response.status_code == 409
    assert response.json()["code"] == "requisition_already_committed"

    after = (await client.get(f"/api/v1/requests/{pr_id}/coding", headers=requester["headers"])).json()
    assert after["locked"] is True


async def test_scope_options_list_active_cost_centres_and_categories(client, requester):
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
    centre = await _cost_center(tenant.id)
    category = await _category(tenant.id)
    options = (await client.get("/api/v1/budgets/scope-options", headers=requester["headers"])).json()
    assert any(row["id"] == centre.id for row in options["cost_centers"])
    assert any(row["code"] == category.code for row in options["categories"])


# ------------------------------------------------------------------ permissions
async def test_a_requester_reads_scope_options_but_not_budgets(client, requester):
    assert (await client.get("/api/v1/budgets", headers=requester["headers"])).status_code == 403
    assert (await client.get("/api/v1/budgets/scope-options",
                             headers=requester["headers"])).status_code == 200


async def test_a_buyer_neither_reads_nor_creates_an_envelope(client, buyer, manager):
    """Budgets carry the amounts; the buyer is the requester and is served neither."""
    created = await _create(client, manager)
    assert (await client.get("/api/v1/budgets", headers=buyer["headers"])).status_code == 403
    refused = await client.post("/api/v1/budgets", headers=buyer["headers"], json={
        "name": "Buyer envelope", "name_ar": "مظروف المشتري", "amount": "1000", "currency": "EGP",
        **PERIOD, **_scope(),
    })
    assert refused.status_code == 403
    assert created["id"]


async def test_the_ledger_needs_the_read_permission(client, warehouse, manager):
    created = await _create(client, manager)
    assert (await client.get(f"/api/v1/budgets/{created['id']}/ledger",
                             headers=warehouse["headers"])).status_code == 403


# ------------------------------------------------------------------ overrides
async def _enforced(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "budget_enforcement_enabled", True, raising=False)


async def test_a_grant_lets_one_document_through_and_is_listed_back(client, manager, monkeypatch):
    await _enforced(monkeypatch)
    created = await _create(client, manager, amount="1000")
    document = f"pr-{uuid.uuid4().hex[:8]}"

    # Without a grant the commitment is refused with the three numbers a buyer needs.
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        budget = (await session.execute(select(Budget).where(Budget.id == created["id"]))).scalar_one()
        decision = await budget_service.check_and_commit(
            session, tenant, budget, amount=Decimal("1500"), ref_type="requisition", ref_id=document)
        await session.rollback()
    assert decision["allowed"] is False
    assert decision["requested"] == "1500.0000"
    assert decision["state"]["available"] == "1000.0000"

    granted = await client.post(f"/api/v1/budgets/{created['id']}/overrides", headers=manager["headers"],
                                json={"ref_type": "requisition", "ref_id": document, "amount": "2000",
                                      "reason": "emergency shutdown spares approved by the plant director"})
    assert granted.status_code == 201, granted.text
    body = granted.json()
    assert body["granted"] is True
    assert body["ref_id"] == document
    assert body["amount"] == "2000.0000"

    # The refusal path now reads the grant and lets the same document through.
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        budget = (await session.execute(select(Budget).where(Budget.id == created["id"]))).scalar_one()
        decision = await budget_service.check_and_commit(
            session, tenant, budget, amount=Decimal("1500"), ref_type="requisition", ref_id=document)
        await session.rollback()
    assert decision["allowed"] is True, "a grant the refusal path ignores is not a grant"

    listed = await client.get(f"/api/v1/budgets/{created['id']}/overrides", headers=manager["headers"])
    assert listed.status_code == 200
    items = listed.json()["items"]
    assert [row["ref_id"] for row in items] == [document]
    assert items[0]["status"] == "active"
    assert items[0]["granted_by"] == manager["user"]["id"]
    assert items[0]["reason"].startswith("emergency shutdown")

    detail = (await client.get(f"/api/v1/budgets/{created['id']}", headers=manager["headers"])).json()
    assert detail["overrides_available"] is True
    assert detail["overrides_active"] == 1


async def test_a_grant_needs_a_real_reason_a_ceiling_and_the_override_permission(client, manager, buyer):
    created = await _create(client, manager)
    short = await client.post(f"/api/v1/budgets/{created['id']}/overrides", headers=manager["headers"],
                              json={"ref_type": "requisition", "ref_id": "pr-1", "amount": "10",
                                    "reason": "urgent"})
    assert short.status_code == 422
    assert short.json()["code"] == "budget_override_reason_required"

    negative = await client.post(f"/api/v1/budgets/{created['id']}/overrides", headers=manager["headers"],
                                 json={"ref_type": "requisition", "ref_id": "pr-1", "amount": "0",
                                       "reason": "approved by the plant director, out of band"})
    assert negative.status_code == 422
    assert negative.json()["code"] == "budget_override_amount_invalid"

    # A buyer reads envelopes but may not let a document past the cap.
    refused = await client.post(f"/api/v1/budgets/{created['id']}/overrides", headers=buyer["headers"],
                                json={"ref_type": "requisition", "ref_id": "pr-1", "amount": "10",
                                      "reason": "approved by the plant director, out of band"})
    assert refused.status_code == 403


async def test_revoking_keeps_the_record_and_stops_honouring_it(client, manager, monkeypatch):
    await _enforced(monkeypatch)
    created = await _create(client, manager, amount="1000")
    document = f"po-{uuid.uuid4().hex[:8]}"
    granted = (await client.post(f"/api/v1/budgets/{created['id']}/overrides", headers=manager["headers"],
                                 json={"ref_type": "purchase_order", "ref_id": document, "amount": "1500",
                                       "reason": "spares needed to restart the press line"})).json()

    revoked = await client.post(
        f"/api/v1/budgets/{created['id']}/overrides/{granted['override_id']}/revoke",
        headers=manager["headers"], json={"reason": "purchase cancelled"})
    assert revoked.status_code == 200, revoked.text
    assert revoked.json()["revoked"] is True

    listed = (await client.get(f"/api/v1/budgets/{created['id']}/overrides?status=active",
                               headers=manager["headers"])).json()
    assert listed["items"] == []
    history = (await client.get(f"/api/v1/budgets/{created['id']}/overrides",
                                headers=manager["headers"])).json()
    assert [row["status"] for row in history["items"]] == ["revoked"], "the record is kept"

    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        budget = (await session.execute(select(Budget).where(Budget.id == created["id"]))).scalar_one()
        decision = await budget_service.check_and_commit(
            session, tenant, budget, amount=Decimal("1500"), ref_type="purchase_order", ref_id=document)
        await session.rollback()
    assert decision["allowed"] is False, "a revoked grant must not be honoured"
