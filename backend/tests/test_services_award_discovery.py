"""Award path (comparison → recommendation) plus supplier discovery and billing (FR-CMP-*, FR-DSC-*, FR-BIL-*).

Two properties matter most here: the ranking is deterministic and derived from audited
numbers (never from model prose), and a recommendation that quotes a figure the engine did
not compute is thrown away rather than shown to a buyer.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select
from tenant_db import bound_session

from app.core.errors import AppError
from app.core.providers import ProviderNotConfigured
from app.db.models.entities import (
    RFQ,
    AgentRun,
    DataErasureRequest,
    DiscoveryCandidate,
    DiscoveryJob,
    Offer,
    Tenant,
    UsageEvent,
)
from app.services import billing_helpers, comparison, discovery, integrations, privacy
from app.services.llm.base import LLMResponse


async def _tenant(session) -> Tenant:
    return (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()


async def _rfq_with_offers(session, tenant) -> RFQ:
    rfq = (await session.execute(
        select(RFQ).where(RFQ.tenant_id == tenant.id).order_by(RFQ.created_at)
    )).scalars().first()
    offers = list((await session.execute(select(Offer).where(Offer.rfq_id == rfq.id))).scalars().all())
    assert len(offers) >= 2, "the demo dataset must have a comparable RFQ"
    return rfq


class _FabricatingLLM:
    """A model that invents a price the engine never computed."""

    name = "stub"
    model = "fabricator"

    async def complete(self, request):  # noqa: ANN001 - duck-typed
        return LLMResponse(
            text="Fabricated justification.",
            data={"justification_en": "Supplier A saves you 987,654 EGP versus the current contract.",
                  "justification_ar": "المورد أ يوفر 987,654 جنيه."},
            tokens_in=10, tokens_out=10, cost_usd=0.0, latency_ms=1,
        )


async def test_landed_costs_are_computed_once_and_include_duty_and_freight():
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        rfq = await _rfq_with_offers(session, tenant)
        costs = await comparison.compute_offer_costs(session, tenant, rfq)
        assert costs
        for cost in costs:
            assert Decimal(cost["tco_total"]) >= Decimal(cost["subtotal"])
            assert Decimal(cost["landed_cost"]) >= 0
            assert cost["fx_rate"] and cost["status"]

        again = await comparison.compute_offer_costs(session, tenant, rfq)
        # Compared per offer, not as two lists in positional order: a second call legitimately returns
        # the same offers, and the assertion that matters is that each offer's arithmetic is unchanged.
        # The earlier version compared the lists positionally, so an unordered SELECT made it fail on
        # PostgreSQL whenever the plan produced a different row order — with nothing wrong in the
        # numbers. The order itself is now a property of the service, so it is asserted separately.
        first = {cost["offer_id"]: cost["tco_total"] for cost in costs}
        second = {cost["offer_id"]: cost["tco_total"] for cost in again}
        assert first == second, "landed costs must be idempotent per offer"
        assert [cost["offer_id"] for cost in costs] == [cost["offer_id"] for cost in again], (
            "the cost list must come back in the same order: the comparison screen and the Excel "
            "export read it as a list"
        )
        await session.rollback()


async def test_comparison_matrix_ranks_offers_and_flags_low_confidence_cells():
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        rfq = await _rfq_with_offers(session, tenant)
        matrix = await comparison.build_matrix(session, tenant, rfq)

        assert matrix["rfq"]["id"] == rfq.id
        assert matrix["rfq"]["weights"]
        assert len(matrix["columns"]) >= 2
        ranks = [column["rank"] for column in matrix["columns"]]
        assert None not in ranks
        assert ranks == sorted(ranks), "columns must be ordered by rank"
        # At most one, not exactly one: when every offer is low-confidence nobody is best value
        # (`test_when_every_offer_is_low_confidence_nobody_is_best_value`). The old assertion said
        # exactly one, which encoded the behaviour where a flagged typo could still wear the badge.
        assert sum(1 for column in matrix["columns"] if column["is_best_value"]) <= 1
        for column in matrix["columns"]:
            assert 0 <= column["weighted_score"] <= 100
        for row in matrix["rows"]:
            assert row["best_unit_price"]
            assert len(row["cells"]) == len(matrix["columns"])
        await session.rollback()


async def test_weights_are_normalised_before_scoring():
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        rfq = await _rfq_with_offers(session, tenant)
        updated = await comparison.update_weights(session, rfq, {"price": 3, "lead_time": 1})
        assert abs(sum(updated.scoring_weights.values()) - 1.0) < 1e-6
        assert updated.scoring_weights["price"] == 0.75
        await session.rollback()


async def test_recommendation_is_traceable_and_audited():
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        rfq = await _rfq_with_offers(session, tenant)
        result = await comparison.recommend(session, tenant, rfq)
        assert result["recommended"]
        assert result["justification_en"] and result["justification_ar"]
        assert result["number_violations"] == []
        run = (await session.execute(select(AgentRun).where(AgentRun.id == result["agent_run_id"]))).scalar_one()
        assert run.kind == "recommendation"
        assert run.status == "completed"
        assert run.policy_decision == {"number_violations": []}
        await session.rollback()


async def test_fabricated_figures_are_replaced_by_the_deterministic_summary(monkeypatch):
    async def _stub(_session, _tenant):
        return _FabricatingLLM()

    monkeypatch.setattr(comparison, "llm_for", _stub)
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        rfq = await _rfq_with_offers(session, tenant)
        result = await comparison.recommend(session, tenant, rfq)
        assert result["number_violations"], "an invented amount must be detected"
        assert "987,654" not in result["justification_en"]
        assert "weighted score" in result["justification_en"]
        assert "الدرجة" in result["justification_ar"]
        await session.rollback()


async def test_discovery_finds_candidates_then_creates_them_only_after_approval():
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        job = await discovery.run_discovery(session, tenant, query="steel rebar supplier",
                                            country="EG", max_results=5)
        assert job.status == "completed"
        assert job.found_count > 0

        candidates = await discovery.list_candidates(session, tenant.id, job.id)
        assert candidates
        assert all(c.status in {"pending", "duplicate"} for c in candidates)

        pending = [c.id for c in candidates if c.status == "pending"][:2]
        created = await discovery.approve_candidates(session, tenant, pending, created_by=None)
        assert len(created) == len(pending)
        assert all(supplier.status == "discovered" for supplier in created), \
            "a discovered supplier is never contacted or used before buyer approval"
        for supplier in created:
            cand = (await session.execute(
                select(DiscoveryCandidate).where(DiscoveryCandidate.supplier_id == supplier.id))).scalar_one()
            assert cand.status == "approved"

        duplicates = [c.id for c in candidates if c.status == "duplicate"]
        if duplicates:
            assert await discovery.reject_candidates(session, tenant.id, duplicates) == len(duplicates)
        await session.rollback()


async def test_discovery_provider_failure_is_not_recorded_as_zero_results(monkeypatch):
    class BrokenSearch:
        name = "serpapi"

        async def discover_suppliers(self, query, *, country, limit):
            raise OSError("provider unreachable")

    async def _adapter_for(_session, _tenant, _kind):
        return BrokenSearch()

    monkeypatch.setattr(discovery.integration_adapters, "adapter_for", _adapter_for)
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        with pytest.raises(AppError) as raised:
            await discovery.run_discovery(session, tenant, query="rebar supplier", country="EG")
        assert raised.value.status_code == 503
        assert raised.value.code == "supplier_discovery_unavailable"
        assert "SEARCH_API_KEY" in raised.value.detail
        jobs = (await session.execute(
            select(DiscoveryJob).where(DiscoveryJob.tenant_id == tenant.id,
                                       DiscoveryJob.query == "rebar supplier")
        )).scalars().all()
        assert jobs == []
        await session.rollback()


async def test_enabled_incomplete_tenant_search_config_does_not_fall_back_to_fixtures():
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        await integrations.save(session, tenant, "search", provider="serpapi", config={},
                                secrets={}, enabled=True)
        with pytest.raises(ProviderNotConfigured) as raised:
            await integrations.adapter_for(session, tenant, "search")
        assert "SEARCH_API_KEY" in str(raised.value)
        await session.rollback()


async def test_monthly_invoice_contains_plan_and_meters_an_event():
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        invoice = await billing_helpers.generate_invoice(session, tenant)
        assert invoice.number.startswith("INV-")
        assert invoice.status in {"open", "paid"}
        assert invoice.lines and invoice.lines[0]["amount"]
        assert Decimal(str(invoice.amount)) >= 0

        event = (await session.execute(
            select(UsageEvent).where(UsageEvent.kind == "invoice", UsageEvent.ref_id == invoice.id)
        )).scalars().first()
        assert event is not None

        second = await billing_helpers.generate_invoice(session, tenant)
        assert second.number != invoice.number, "invoice numbers must be unique"
        await session.rollback()


async def test_retention_purge_reports_what_it_deleted_and_honours_erasure():
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        request = DataErasureRequest(tenant_id=tenant.id, subject_email="purge.subject@example.com",
                                     subject_type="user", status="pending",
                                     requested_at=datetime.now(UTC),
                                     due_at=datetime.now(UTC) + timedelta(days=30))
        session.add(request)
        await session.flush()
        summary = await privacy.purge_expired(session, tenant)
        assert set(summary) >= {"logs_eligible", "notifications_purged", "erasure_records"}
        assert summary["erasure_records"] >= 0
        assert request.status == "completed"
        await session.rollback()


async def test_billing_usage_export_is_tenant_scoped(client, admin, manager, second_tenant):
    assert (await client.get("/api/v1/billing/usage", headers=manager["headers"])).status_code == 403
    rows = await client.get("/api/v1/billing/usage", headers=admin["headers"])
    assert rows.status_code == 200, rows.text
    export = await client.get("/api/v1/billing/usage-export", headers=admin["headers"])
    assert export.status_code == 200
    assert second_tenant.slug == "isolation-co"


async def test_a_low_confidence_offer_does_not_win_the_best_value_badge():
    """The cheapest quote is not the best value when its numbers are unverified: the screen paints
    that column gold and the recommendation names it, so the badge has to follow trust, not price."""
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        rfq = await _rfq_with_offers(session, tenant)
        offers = list((await session.execute(
            select(Offer).where(Offer.rfq_id == rfq.id).order_by(Offer.total_base.asc())
        )).scalars().all())
        assert len(offers) >= 2

        cheapest, runner_up = offers[0], offers[1]
        cheapest.is_low_confidence = True
        await session.flush()

        matrix = await comparison.build_matrix(session, tenant, rfq)
        flagged = next(column for column in matrix["columns"] if column["offer_id"] == cheapest.id)
        trusted = next(column for column in matrix["columns"] if column["offer_id"] == runner_up.id)

        assert flagged["is_low_confidence"] is True
        assert flagged["is_best_value"] is False, "a low-confidence quote must not be the best value"
        assert trusted["is_best_value"] is True, "the cheapest trustworthy offer is the best value"
        assert matrix["blocked_for_low_confidence"] is True
        await session.rollback()


async def test_when_every_offer_is_low_confidence_nobody_is_best_value():
    """No winner is the honest answer. Falling back to the cheapest of a set nobody can trust would
    put the gold badge back on the very quote the notice above it tells the buyer to verify."""
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        rfq = await _rfq_with_offers(session, tenant)
        offers = list((await session.execute(select(Offer).where(Offer.rfq_id == rfq.id))).scalars().all())
        for offer in offers:
            offer.is_low_confidence = True
        await session.flush()

        matrix = await comparison.build_matrix(session, tenant, rfq)
        assert matrix["columns"], "the matrix still shows the offers"
        assert not any(column["is_best_value"] for column in matrix["columns"]), \
            "nobody is best value when every offer is low-confidence"
        assert matrix["blocked_for_low_confidence"] is True
        await session.rollback()


async def test_the_recommendation_never_names_a_flagged_offer():
    """The panel prints "#1 <supplier>, score, TCO". Under a banner saying none of these prices can be
    trusted, that sentence is the screen recommending what it just disclaimed."""
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        rfq = await _rfq_with_offers(session, tenant)
        offers = list((await session.execute(
            select(Offer).where(Offer.rfq_id == rfq.id).order_by(Offer.total_base.asc())
        )).scalars().all())
        cheapest = offers[0]
        cheapest.is_low_confidence = True
        await session.flush()

        result = await comparison.recommend(session, tenant, rfq, actor_id=None)
        named = [entry["offer_id"] for entry in result["recommended"]]
        assert named, "a trusted offer exists and must still be recommended"
        assert cheapest.id not in named, "a low-confidence offer must not be named as the recommendation"
        # The order among the trusted offers is the weighted score's, not this fixture's; what this
        # test is about is that the flagged one is out of the list and the first name is a trusted one.
        assert named[0] != cheapest.id
        assert named[0] in {offer.id for offer in offers if offer.id != cheapest.id}
        await session.rollback()


async def test_the_recommendation_names_nobody_when_every_offer_is_flagged():
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        rfq = await _rfq_with_offers(session, tenant)
        for offer in (await session.execute(select(Offer).where(Offer.rfq_id == rfq.id))).scalars().all():
            offer.is_low_confidence = True
        await session.flush()

        result = await comparison.recommend(session, tenant, rfq, actor_id=None)
        assert result["recommended"] == [], "nobody is recommended while nothing can be trusted"
        assert "verify" in result["justification_en"].lower()
        assert result["justification_ar"], "the Arabic panel says the same thing"
        assert result["agent_run_id"] is None, "no model was asked to justify a recommendation that does not exist"
        await session.rollback()
