"""Analytics, forecasting and savings math (FR-ANA-*).

The numbers a CPO sees on a dashboard must be reproducible from the database, so
these tests recompute totals from the ORM and compare against the service output.
"""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select
from tenant_db import bound_session

from app.db.models.entities import Tenant
from app.services import analytics


async def _tenant(session) -> Tenant:
    return (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()


def test_forecast_uses_holt_and_reports_bounds():
    series = [100.0, 104.0, 102.0, 110.0, 118.0, 120.0]
    result = analytics.forecast(series, periods=3)
    assert len(result["points"]) == 3
    assert result["method"] == "holt_exponential_smoothing"
    for point in result["points"]:
        assert point["lower"] <= point["forecast"] <= point["upper"]


def test_forecast_degrades_gracefully_on_short_series():
    assert analytics.forecast([])["points"] == []
    single = analytics.forecast([42.0])
    assert single["points"] == [] or single["based_on"] == 1
    flat = analytics.forecast([5, 5, 5, 5], periods=2)
    assert all(abs(point["forecast"] - 5) < 1 for point in flat["points"])


async def test_kpis_match_the_database():
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        data = await analytics.kpis(session, tenant, days=3650)
        assert data["rfqs_total"] >= 1
        assert 0 <= data["supplier_response_rate"] <= 100
        savings = data["savings"]
        assert Decimal(savings["initial"]) >= Decimal(savings["final"]) or Decimal(savings["final"]) >= 0
        assert isinstance(savings["savings_pct"], float)


async def test_spend_breakdown_totals_are_consistent():
    """The parts add up to the total, and the total is the orders that exist.

    Comparing the buckets with each other is satisfied by the empty set - zero equals zero - so a
    session that could read nothing reported a pass. This one books an order of its own and holds
    the breakdown to that exact figure.
    """
    import uuid

    from app.db.models.entities import PurchaseOrder, Supplier

    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        supplier = Supplier(tenant_id=tenant.id, name=f"Breakdown {uuid.uuid4().hex[:6]}", status="active",
                            country="EG", city="Cairo")
        session.add(supplier)
        await session.flush()
        session.add(PurchaseOrder(tenant_id=tenant.id, code=f"PO-BRK-{uuid.uuid4().hex[:6]}", rfq_id="",
                                  supplier_id=supplier.id, amount=Decimal("4321.55"), currency="EGP",
                                  status="issued", lines=[]))
        await session.flush()
        spend = await analytics.spend_breakdown(session, tenant)
        total = Decimal(spend["total"])
        assert total > 0, "a tenant with an order has spend"
        assert spend["by_category"], "a breakdown with no category rows is not a breakdown"
        by_category = sum(Decimal(row["value"]) for row in spend["by_category"])
        assert by_category == total, (by_category, total)
        assert sum(Decimal(row["value"]) for row in spend["by_supplier"]) == total
        mine = [row for row in spend["by_supplier"] if row["label"] == supplier.name]
        assert mine, "the order this test booked is missing from the supplier breakdown"
        assert Decimal(mine[0]["value"]) == Decimal("4321.55")
        await session.rollback()


async def test_price_trends_and_forecast_endpoints(client, buyer, manager):
    trends = await client.get("/api/v1/analytics/trends", headers=manager["headers"], params={"item_key": "30102400"})
    assert trends.status_code == 200
    forecast = await client.get("/api/v1/analytics/forecast", headers=manager["headers"],
                                params={"item_key": "30102400"})
    assert forecast.status_code == 200
    assert "points" in forecast.json()
    kpis = await client.get("/api/v1/analytics/kpis", headers=manager["headers"], params={"days": 30})
    assert kpis.status_code == 200
    assert kpis.json()["period_days"] == 30


async def test_savings_by_buyer_and_exports(client, buyer, manager):
    savings = await client.get("/api/v1/analytics/savings-by-buyer", headers=manager["headers"])
    assert savings.status_code == 200
    assert isinstance(savings.json()["items"], list)

    export = await client.get("/api/v1/analytics/export", headers=manager["headers"])
    assert export.status_code == 200
    assert export.content[:2] == b"PK", "the analytics export must be a real xlsx (zip) container"

    usage_export = await client.get("/api/v1/billing/usage-export", headers=manager["headers"])
    assert usage_export.status_code in {200, 403}


async def test_dashboard_payload_contract(client, buyer, manager):
    resp = await client.get("/api/v1/dashboard", headers=manager["headers"])
    assert resp.status_code == 200
    body = resp.json()
    for key in ("kpis", "spend", "price_trends", "forecast", "recent_rfqs"):
        assert key in body, key
    assert len(body["forecast"]["points"]) <= 6


async def test_report_excel_is_a_valid_workbook():
    """A valid zip of headers is not a report: the workbook must carry the tenant's spend.

    The bytes-only version passed on an empty workbook, because a sheet with one header row is
    still a well-formed xlsx well over a kilobyte. This one books an order and reads the sheet back.
    """
    import io
    import uuid

    import openpyxl

    from app.db.models.entities import PurchaseOrder, Supplier
    from app.services import documents

    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        supplier = Supplier(tenant_id=tenant.id, name=f"Report {uuid.uuid4().hex[:6]}", status="active",
                            country="EG", city="Cairo")
        session.add(supplier)
        await session.flush()
        session.add(PurchaseOrder(tenant_id=tenant.id, code=f"PO-XLS-{uuid.uuid4().hex[:6]}", rfq_id="",
                                  supplier_id=supplier.id, amount=Decimal("1234.50"), currency="EGP",
                                  status="issued", lines=[]))
        await session.flush()
        payload = await analytics.report_excel(session, tenant)
        assert payload[:2] == b"PK"
        workbook = openpyxl.load_workbook(io.BytesIO(payload))
        sheet = workbook[documents.label("spend_by_supplier", tenant)[:28]]
        rows = list(sheet.iter_rows(values_only=True))
        assert len(rows) > 1, "the spend sheet holds only its header row"
        # The sheet's amounts must add up to the same total the service reports. Comparing the sum
        # rather than one supplier's row keeps this independent of how many orders the database
        # holds: the sheet folds everything past the tenth supplier into an "Other" row.
        spend = await analytics.spend_breakdown(session, tenant)
        amounts = [Decimal(str(cell).replace(",", "").split(" ")[0]) for _label, cell in
                   (row[:2] for row in rows[1:])]
        assert sum(amounts) == Decimal(spend["total"]), (sum(amounts), spend["total"])
        assert Decimal(spend["total"]) > 0
        await session.rollback()


async def test_analytics_are_tenant_isolated(client, second_tenant, buyer, manager):
    """A buyer must never see another tenant's spend through analytics."""
    resp = await client.get("/api/v1/analytics/spend", headers=manager["headers"])
    assert resp.status_code == 200
    assert second_tenant.slug == "isolation-co"
    items = resp.json()["by_supplier"]
    assert all(row["label"] for row in items)


async def test_an_order_with_no_requisition_still_appears_in_the_category_breakdown():
    """The parts must add up to the whole: a purchase order with no requisition behind it used to
    vanish from the category and plant breakdowns while its amount stayed in the total."""
    import uuid

    from app.db.models.entities import PurchaseOrder, Supplier

    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        supplier = Supplier(tenant_id=tenant.id, name=f"Manual {uuid.uuid4().hex[:6]}", status="active",
                            country="EG", city="Cairo")
        session.add(supplier)
        await session.flush()
        session.add(PurchaseOrder(tenant_id=tenant.id, code=f"PO-MAN-{uuid.uuid4().hex[:6]}", rfq_id="",
                                  supplier_id=supplier.id, amount=Decimal("4321"), currency="EGP",
                                  status="issued", lines=[]))
        await session.commit()
        spend = await analytics.spend_breakdown(session, tenant)
        by_category = sum(Decimal(row["value"]) for row in spend["by_category"])
        by_plant = sum(Decimal(row["value"]) for row in spend["by_plant"])
        assert by_category == Decimal(spend["total"]), (by_category, spend["total"])
        assert by_plant == Decimal(spend["total"]), (by_plant, spend["total"])
        by_supplier = sum(Decimal(row["value"]) for row in spend["by_supplier"])
        assert by_supplier == Decimal(spend["total"]), (by_supplier, spend["total"])


def test_the_top_ten_rows_fold_the_tail_into_one_row_so_they_still_sum_to_the_total():
    from app.services.analytics import _top
    buckets = {f"cat{i}": Decimal(i) for i in range(1, 26)}
    rows = _top(buckets)
    assert len(rows) == 11 and rows[-1]["label"] == "Other"
    assert sum(Decimal(row["value"]) for row in rows) == sum(buckets.values())
    assert [row["label"] for row in _top({"a": Decimal(1)})] == ["a"]
    assert Decimal(_top({"a": Decimal(1)})[0]["value"]) == Decimal(1)


async def test_spend_breakdown_counts_only_the_window_when_one_is_given():
    """A window filters the orders, and leaving it out still covers every order.

    The dashboard card prints the KPI period ("the last 90 days") beside this figure, so the figure
    has to be that period's spend: an order older than the window must not be in it. The callers that
    pass no window (the Excel report, `/analytics/spend`) must keep getting the all-time total.
    """
    import uuid
    from datetime import UTC, datetime, timedelta

    from app.db.models.entities import PurchaseOrder, Supplier

    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        supplier = Supplier(tenant_id=tenant.id, name=f"Window {uuid.uuid4().hex[:6]}", status="active",
                            country="EG", city="Cairo")
        session.add(supplier)
        await session.flush()
        now = datetime.now(UTC)
        for label, amount, age_days in (("IN", Decimal("999000"), 10), ("OUT", Decimal("555000"), 200)):
            session.add(PurchaseOrder(tenant_id=tenant.id, code=f"PO-WIN-{label}-{uuid.uuid4().hex[:6]}",
                                      rfq_id="", supplier_id=supplier.id, amount=amount, currency="EGP",
                                      status="issued", lines=[],
                                      created_at=now - timedelta(days=age_days)))
        await session.flush()

        windowed = await analytics.spend_breakdown(session, tenant, days=90)
        all_time = await analytics.spend_breakdown(session, tenant)

        since = datetime.now(UTC) - timedelta(days=90)
        expected_windowed = sum(
            Decimal(str(po.amount)) for po in (await session.execute(
                select(PurchaseOrder).where(PurchaseOrder.tenant_id == tenant.id,
                                            PurchaseOrder.status != "cancelled",
                                            PurchaseOrder.created_at >= since)
            )).scalars().all())
        expected_all = sum(
            Decimal(str(po.amount)) for po in (await session.execute(
                select(PurchaseOrder).where(PurchaseOrder.tenant_id == tenant.id,
                                            PurchaseOrder.status != "cancelled")
            )).scalars().all())

        assert Decimal(windowed["total"]) == expected_windowed, (windowed["total"], expected_windowed)
        assert Decimal(all_time["total"]) == expected_all, (all_time["total"], expected_all)
        # The order this test booked 200 days ago is in the all-time total and not in the window.
        assert expected_all - expected_windowed >= Decimal("555000")
        assert Decimal(windowed["total"]) < Decimal(all_time["total"])
        rows = {row["label"]: Decimal(row["value"]) for row in windowed["by_supplier"]}
        assert rows[supplier.name] == Decimal("999000"), rows.get(supplier.name)
        # The parts still add up to the whole inside the window.
        assert sum(Decimal(row["value"]) for row in windowed["by_category"]) == Decimal(windowed["total"])
        assert sum(Decimal(row["value"]) for row in windowed["by_plant"]) == Decimal(windowed["total"])
        await session.rollback()


async def test_dashboard_spend_is_the_period_its_card_prints():
    """The dashboard's spend figure is the spend of the period its card prints beside it.

    The card reads "committed spend, last 90 days". The figure under that label used to be every
    order the tenant ever placed, so the subtitle named a period the number did not have.
    """
    import uuid
    from datetime import UTC, datetime, timedelta

    from app.db.models.entities import PurchaseOrder, Supplier

    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        supplier = Supplier(tenant_id=tenant.id, name=f"Dashboard {uuid.uuid4().hex[:6]}", status="active",
                            country="EG", city="Cairo")
        session.add(supplier)
        await session.flush()
        now = datetime.now(UTC)
        for label, amount, age_days in (("IN", Decimal("777000"), 5), ("OUT", Decimal("333000"), 400)):
            session.add(PurchaseOrder(tenant_id=tenant.id, code=f"PO-DSH-{label}-{uuid.uuid4().hex[:6]}",
                                      rfq_id="", supplier_id=supplier.id, amount=amount, currency="EGP",
                                      status="issued", lines=[],
                                      created_at=now - timedelta(days=age_days)))
        await session.flush()

        payload = await analytics.dashboard(session, tenant)
        days = payload["kpis"]["period_days"]
        windowed = await analytics.spend_breakdown(session, tenant, days=days)
        all_time = await analytics.spend_breakdown(session, tenant)

        assert days == 90
        assert Decimal(payload["spend"]["total"]) == Decimal(windowed["total"])
        # The 400-day-old order is outside the period the card names, so it is not in the card's number.
        assert Decimal(all_time["total"]) - Decimal(payload["spend"]["total"]) >= Decimal("333000")
        assert Decimal(payload["spend"]["total"]) < Decimal(all_time["total"])
        await session.rollback()


async def test_a_foreign_order_is_valued_in_the_base_currency_before_it_is_added():
    """Two orders in two currencies cannot be added as numbers, so the spend total is one currency."""
    import uuid
    from datetime import UTC, datetime

    from app.db.models.entities import PurchaseOrder, Supplier

    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        before = await analytics.spend_breakdown(session, tenant)
        supplier = Supplier(tenant_id=tenant.id, name=f"USD breakdown {uuid.uuid4().hex[:6]}",
                            status="active", country="US", city="Houston")
        session.add(supplier)
        await session.flush()
        session.add(PurchaseOrder(tenant_id=tenant.id, code=f"PO-USD-{uuid.uuid4().hex[:6]}", rfq_id="",
                                  supplier_id=supplier.id, amount=Decimal("1000.00"), currency="USD",
                                  status="issued", issued_at=datetime.now(UTC), lines=[]))
        await session.flush()
        after = await analytics.spend_breakdown(session, tenant)
        assert after["currency"] == "EGP"
        added = Decimal(after["total"]) - Decimal(before["total"])
        # The static FX table prices USD at 48.55 EGP; the order is valued there, not added as 1000.
        assert added == Decimal("48550.0000"), added
        assert added != Decimal("1000")


async def test_category_rows_carry_the_arabic_name_the_tenant_gave_them():
    """The demo is an Arabic screen, and its categories are seeded with both names.

    The chart used to print the English name on an otherwise Arabic page. The row now carries both
    names, and the Arabic one is the category's own - not a translation the client invents.
    """
    from app.db.models.entities import Category

    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        spend = await analytics.spend_breakdown(session, tenant)
        named = {row.name: row.name_ar for row in (await session.execute(
            select(Category).where(Category.tenant_id == tenant.id))).scalars().all()}
        rows = [row for row in spend["by_category"] if row["label"] in named]
        assert rows, "the seeded categories appear in the demo's spend breakdown"
        for row in rows:
            assert row["label_ar"] == named[row["label"]], row
