"""Savings are measured against the requisition estimate, and the figure says so.

Two numbers on the analytics screen could not survive one question from a CFO:

* the dashboard card was labelled "against budget" while the computation added a requisition estimate
  for one RFQ to the highest offer for the next, so the total mixed two definitions and matched no
  budget anywhere in the system;
* the savings column in the savings-by-buyer table printed a fixed 12.5% for every buyer whose award
  total was above zero, and the table's own "total" column was purchase-order spend.

The fix keeps the baseline the award data can actually support - the requisition estimate - reports it
with the number (`basis`), counts the awards it does not cover instead of folding them in under a
second definition, and computes the per-buyer percentage from the same two numbers it prints.
"""
from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

from app.services import analytics


def _rfq(rfq_id: str, pr_id: str | None) -> SimpleNamespace:
    return SimpleNamespace(id=rfq_id, pr_id=pr_id)


def _offer(rfq_id: str, tco_total: str, status: str = "verified", offer_id: str = "offer-1") -> SimpleNamespace:
    return SimpleNamespace(id=offer_id, rfq_id=rfq_id, status=status, tco_total=Decimal(tco_total))


def test_an_unawarded_rfq_is_not_a_saving() -> None:
    """Offers on the table are not money saved: an RFQ nobody awarded has realised nothing."""
    rfq = _rfq("rfq-1", pr_id="pr-1")
    offers = [_offer("rfq-1", "900"), _offer("rfq-1", "1100", offer_id="offer-2")]

    assert analytics._rfq_saving(rfq, offers, {"pr-1": Decimal("1000")}, {}) is None


def test_the_selected_offer_is_the_award() -> None:
    rfq = _rfq("rfq-1", pr_id="pr-1")
    offers = [_offer("rfq-1", "900"), _offer("rfq-1", "800", status="selected", offer_id="offer-2")]

    assert analytics._rfq_saving(rfq, offers, {"pr-1": Decimal("1000")}, {}) == (
        Decimal("1000"), Decimal("800"))


def test_a_purchase_order_names_the_award_when_no_offer_is_marked_selected() -> None:
    rfq = _rfq("rfq-1", pr_id="pr-1")
    offers = [_offer("rfq-1", "900"), _offer("rfq-1", "850", offer_id="offer-2")]

    assert analytics._rfq_saving(rfq, offers, {"pr-1": Decimal("1000")}, {"rfq-1": "offer-2"}) == (
        Decimal("1000"), Decimal("850"))


def test_a_rejected_offer_is_never_the_award() -> None:
    rfq = _rfq("rfq-1", pr_id="pr-1")
    offers = [_offer("rfq-1", "900", status="rejected")]

    assert analytics._rfq_saving(rfq, offers, {"pr-1": Decimal("1000")}, {"rfq-1": "offer-1"}) is None


def test_an_award_with_no_estimate_reports_no_baseline_rather_than_a_different_one() -> None:
    """The mixed baseline is the defect: no estimate means no saving, not the highest offer instead."""
    rfq = _rfq("rfq-1", pr_id="pr-1")
    offers = [_offer("rfq-1", "900", status="selected")]

    assert analytics._rfq_saving(rfq, offers, {}, {}) == (None, Decimal("900"))
    assert analytics._rfq_saving(rfq, offers, {"pr-1": None}, {}) == (None, Decimal("900"))


def test_savings_are_the_estimate_minus_the_award_with_the_basis_named() -> None:
    summary = analytics._savings_summary([(Decimal("1000"), Decimal("900"))], without_baseline=2)

    assert summary["initial"] == Decimal("1000.00")
    assert summary["final"] == Decimal("900.00")
    assert summary["savings"] == Decimal("100.00")
    assert summary["savings_pct"] == 10.0
    assert summary["basis"] == analytics.SAVINGS_BASIS_ESTIMATE
    assert summary["rfqs_counted"] == 1
    assert summary["rfqs_without_baseline"] == 2


def test_no_estimate_anywhere_reports_no_basis_rather_than_zero_savings() -> None:
    summary = analytics._savings_summary([], without_baseline=3)

    assert summary["basis"] == analytics.SAVINGS_BASIS_NONE
    assert summary["rfqs_counted"] == 0
    assert summary["rfqs_without_baseline"] == 3


async def test_the_dashboard_names_the_baseline_it_used(client, manager) -> None:
    response = await client.get("/api/v1/dashboard", headers=manager["headers"])
    assert response.status_code == 200, response.text
    savings = response.json()["kpis"]["savings"]

    assert savings["basis"] == analytics.SAVINGS_BASIS_ESTIMATE
    assert savings["rfqs_counted"] >= 1, "the demo tenant has an awarded RFQ with an estimate"
    assert isinstance(savings["rfqs_without_baseline"], int)


async def test_savings_by_buyer_are_computed_not_printed(client, manager) -> None:
    response = await client.get("/api/v1/analytics/savings-by-buyer", headers=manager["headers"],
                                params={"days": 365})
    assert response.status_code == 200, response.text
    items = response.json()["items"]
    assert items, "the demo tenant has awarded RFQs"

    for row in items:
        baseline = Decimal(row["baseline"])
        awarded = Decimal(row["amount"])
        assert Decimal(row["savings"]) == baseline - awarded
        if baseline == 0:
            # A requisition with no estimate has a zero baseline; a percentage of it does not exist,
            # and the service says so with null rather than dividing by zero.
            assert row["savings_pct"] is None, row
            continue
        expected_pct = round(float((baseline - awarded) / baseline * 100), 2)
        assert row["savings_pct"] == expected_pct, row


async def test_the_period_the_screen_asks_for_reaches_the_query(client, manager, monkeypatch) -> None:
    """`days` used to be sent by the screen and ignored by the endpoint, so the table described a
    different period than the chart above it."""
    seen: dict = {}

    async def fake(session, tenant, *, days=None):  # noqa: ANN001 - mirrors the service signature
        seen["days"] = days
        return []

    # Patch the service definition, not the import site: the admin routes now live in a package
    # (`app/api/v1/admin/analytics.py`), and a dotted path that names a module cannot also name
    # the service module the route imported.
    monkeypatch.setattr("app.services.analytics.savings_by_buyer", fake)
    response = await client.get("/api/v1/analytics/savings-by-buyer", headers=manager["headers"],
                                params={"days": 30})
    assert response.status_code == 200, response.text
    assert seen["days"] == 30


async def test_the_workbook_states_the_baseline_the_figure_uses(client, manager) -> None:
    """The export prints the same figure as the screen, so it must say the same thing about it."""
    import io

    import openpyxl

    response = await client.get("/api/v1/analytics/export", headers=manager["headers"])
    assert response.status_code == 200, response.text

    sheet = openpyxl.load_workbook(io.BytesIO(response.content)).worksheets[0]
    rows = {str(row[0]).strip(): row[1] for row in sheet.iter_rows(values_only=True) if row and row[0]}
    assert rows.get("savings basis") == analytics.SAVINGS_BASIS_ESTIMATE
    assert int(rows["savings rfqs counted"]) >= 1
    assert "savings rfqs without baseline" in rows
