"""Screening says "not configured" instead of inventing a pass.

The old screening matched a supplier's name against three hardcoded entries and answered `clear` for
every other company in the world. On the supplier screen that reads as a passed check, and the policy
engine read the same field, so the platform quietly told a buyer that an unscreened counterparty was
clear. The three answers are now distinct:

* `clear` - a configured list was consulted and the supplier is not on it;
* `flagged` - it matched;
* `not_configured` - no list is loaded, so nobody has screened this supplier.

The third must not block the work (a deployment without a list still has to buy things), and it must
be visible: the policy engine carries it as a warning and the supplier screen shows it.
"""
from __future__ import annotations

import json
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.db.models.entities import Supplier
from app.services import policy_engine as pe
from app.services.comparison import _risk_score
from app.services.suppliers import (
    SANCTIONS_CLEAR,
    SANCTIONS_FLAGGED,
    SANCTIONS_NOT_CONFIGURED,
    screen_sanctions,
    screening_configured,
)

SAMPLE = [
    {"name": "Delta Industrial Equipment LLC", "program": "OFAC", "country": "RU"},
]


@pytest.fixture
def no_list(monkeypatch):
    monkeypatch.setattr(settings, "sanctions_list_file", "")


def test_with_no_list_the_answer_is_not_configured(no_list) -> None:
    assert screening_configured() is False

    status, hits = screen_sanctions("Delta Industrial Equipment LLC", "RU")

    assert status == SANCTIONS_NOT_CONFIGURED, "clear here is a pass nobody gave"
    assert hits == []


def test_a_configured_list_flags_a_match_and_clears_the_rest(monkeypatch, tmp_path) -> None:
    path = tmp_path / "list.json"
    path.write_text(json.dumps(SAMPLE), encoding="utf-8")
    monkeypatch.setattr(settings, "sanctions_list_file", str(path))

    assert screening_configured() is True
    flagged, hits = screen_sanctions("Delta Industrial Equipment LLC", "RU")
    assert flagged == SANCTIONS_FLAGGED
    assert hits and hits[0]["program"] == "OFAC"

    assert screen_sanctions("Ezz Steel Distribution", "EG")[0] == SANCTIONS_CLEAR


def test_a_list_that_cannot_be_read_is_not_a_pass(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(settings, "sanctions_list_file", str(tmp_path / "missing.json"))

    status, hits = screen_sanctions("Delta Industrial Equipment LLC", "RU")

    assert status == SANCTIONS_NOT_CONFIGURED
    assert hits == []


async def test_a_supplier_created_without_a_list_is_marked_not_screened(client, buyer, db, no_list, manager) -> None:
    response = await client.post("/api/v1/suppliers", headers=manager["headers"],
                                 json={"name": "Cairo Pipes & Fittings", "country": "EG"})
    assert response.status_code == 201, response.text
    assert response.json()["sanctions_status"] == SANCTIONS_NOT_CONFIGURED

    supplier_id = response.json()["id"]
    row = (await db.execute(select(Supplier).where(Supplier.id == supplier_id))).scalar_one()
    assert row.sanctions_status == SANCTIONS_NOT_CONFIGURED
    assert row.sanctions_checked_at is None, "no check ran, so no check timestamp"


def test_the_policy_engine_warns_instead_of_blocking() -> None:
    decision = pe.evaluate_outgoing(
        pe.Draft(body="Can you improve to 20,500 EGP?", proposed_price=Decimal("20500")),
        pe.PolicySpec(target_price=Decimal("20000"),
                      walkaway_price=Decimal("22500"), max_rounds=3,
                      allowed_concessions=frozenset({"payment_terms"}), mode="semi_auto",
                      value_threshold=Decimal("250000"), currency="EGP"),
        pe.PolicyContext(supplier_status="approved", sanctions_status="not_configured",
                         opt_in=True, channel_available=True, working_hours=(0, 24)),
    )

    assert decision.allowed is True, "an unscreened supplier is not a sanctioned one"
    assert pe.WARN_SANCTIONS_NOT_SCREENED in decision.warnings
    assert pe.SANCTIONED not in decision.codes


def test_a_flagged_supplier_is_still_blocked() -> None:
    decision = pe.evaluate_outgoing(
        pe.Draft(proposed_price=Decimal("19000")),
        pe.PolicySpec(target_price=Decimal("20000"),
                      walkaway_price=Decimal("22500"), max_rounds=3,
                      allowed_concessions=frozenset(), mode="semi_auto",
                      value_threshold=Decimal("250000"), currency="EGP"),
        pe.PolicyContext(supplier_status="approved", sanctions_status="flagged",
                         opt_in=True, channel_available=True, working_hours=(0, 24)),
    )

    assert decision.allowed is False
    assert pe.SANCTIONED in decision.codes


def test_an_unscreened_supplier_is_not_scored_as_a_sanctions_risk() -> None:
    """The comparison weights a sanctions hit at the floor of the risk score. If "not configured"
    counted as a hit, every supplier in the tenant would be ranked as a sanctions risk and the
    weighting would stop meaning anything."""
    supplier = SimpleNamespace(overall_score=88, sanctions_status=SANCTIONS_NOT_CONFIGURED,
                               status="approved")

    assert _risk_score(supplier) == 88.0

    supplier.sanctions_status = SANCTIONS_FLAGGED
    assert _risk_score(supplier) == 5.0
