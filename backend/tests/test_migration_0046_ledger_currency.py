"""0046 backfills the currency and base amount on rows that were posted before they existed.

The migration cannot recover a rate that was never stored, so its contract is narrow and has to be
pinned: a base-currency row converts at 1, a foreign row uses the latest rate this tenant had recorded
on or before its entry date, and a foreign row with no recorded rate stops the migration instead of
being relabelled as base currency at 1.

The ledger tables are FORCE ROW LEVEL SECURITY, so the backfill also has to bind the tenant or it
reaches no rows and still exits 0. That is proved on two connections, because one cannot carry both
claims: the policy hiding an unbound reader runs on the application role, and the write runs where
migrations run.
"""
from __future__ import annotations

import importlib.util
import os
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
import sqlalchemy as sa

VERSIONS = Path(__file__).resolve().parents[1] / "migrations" / "versions"


def _migration():
    path = VERSIONS / "0046_ledger_base_currency.py"
    spec = importlib.util.spec_from_file_location("migration_0046_ledger_base_currency", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _schema() -> sa.MetaData:
    metadata = sa.MetaData()
    sa.Table("tenant", metadata, sa.Column("id", sa.String, primary_key=True),
             sa.Column("currency", sa.String(3)), sa.Column("name", sa.String(200)))
    sa.Table("fx_rate", metadata, sa.Column("tenant_id", sa.String),
             sa.Column("base", sa.String(3)), sa.Column("quote", sa.String(3)),
             sa.Column("rate", sa.Numeric(24, 10)), sa.Column("as_of", sa.DateTime(timezone=True)))
    sa.Table("journal_entry", metadata, sa.Column("id", sa.String, primary_key=True),
             sa.Column("tenant_id", sa.String), sa.Column("number", sa.String(40)),
             sa.Column("currency", sa.String(3)),
             sa.Column("entry_date", sa.DateTime(timezone=True)))
    sa.Table("journal_line", metadata, sa.Column("id", sa.String, primary_key=True),
             sa.Column("entry_id", sa.String), sa.Column("tenant_id", sa.String),
             sa.Column("debit", sa.Numeric(18, 4)), sa.Column("credit", sa.Numeric(18, 4)),
             sa.Column("currency", sa.String(3)), sa.Column("base_currency", sa.String(3)),
             sa.Column("fx_rate", sa.Numeric(24, 10)),
             sa.Column("debit_base", sa.Numeric(18, 4)), sa.Column("credit_base", sa.Numeric(18, 4)))
    sa.Table("cost_allocation", metadata, sa.Column("id", sa.String, primary_key=True),
             sa.Column("journal_entry_id", sa.String), sa.Column("tenant_id", sa.String),
             sa.Column("amount", sa.Numeric(18, 4)), sa.Column("currency", sa.String(3)),
             sa.Column("base_currency", sa.String(3)), sa.Column("fx_rate", sa.Numeric(24, 10)),
             sa.Column("amount_base", sa.Numeric(18, 4)))
    sa.Table("supplier_ledger_entry", metadata, sa.Column("id", sa.String, primary_key=True),
             sa.Column("tenant_id", sa.String), sa.Column("amount", sa.Numeric(18, 4)),
             sa.Column("currency", sa.String(3)), sa.Column("base_currency", sa.String(3)),
             sa.Column("fx_rate", sa.Numeric(24, 10)), sa.Column("amount_base", sa.Numeric(18, 4)),
             sa.Column("entry_date", sa.DateTime(timezone=True)), sa.Column("reference", sa.String(120)))
    return metadata


def _seed(engine: sa.Engine, *, with_unrecoverable: bool = False) -> None:
    metadata = _schema()
    metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(metadata.tables["tenant"].insert(),
                     [{"id": "t1", "currency": "EGP", "name": "Nile Manufacturing"}])
        conn.execute(metadata.tables["fx_rate"].insert(), [{
            "tenant_id": "t1", "base": "USD", "quote": "EGP", "rate": Decimal("48.55"),
            "as_of": datetime(2026, 1, 1, tzinfo=UTC)}])
        entries = [
            {"id": "e-egp", "tenant_id": "t1", "number": "JE-EGP-1", "currency": "EGP",
             "entry_date": datetime(2026, 2, 1, tzinfo=UTC)},
            {"id": "e-usd", "tenant_id": "t1", "number": "JE-USD-1", "currency": "USD",
             "entry_date": datetime(2026, 2, 2, tzinfo=UTC)},
        ]
        if with_unrecoverable:
            # Before the tenant ever recorded a rate for the pair.
            entries.append({"id": "e-old", "tenant_id": "t1", "number": "JE-OLD-1", "currency": "USD",
                            "entry_date": datetime(2025, 12, 1, tzinfo=UTC)})
        conn.execute(metadata.tables["journal_entry"].insert(), entries)
        lines = [
            {"id": "l-egp", "entry_id": "e-egp", "tenant_id": "t1", "debit": Decimal("1000"),
             "credit": Decimal("0")},
            {"id": "l-usd", "entry_id": "e-usd", "tenant_id": "t1", "debit": Decimal("100"),
             "credit": Decimal("0")},
        ]
        if with_unrecoverable:
            lines.append({"id": "l-old", "entry_id": "e-old", "tenant_id": "t1",
                          "debit": Decimal("100"), "credit": Decimal("0")})
        conn.execute(metadata.tables["journal_line"].insert(), lines)
        conn.execute(metadata.tables["cost_allocation"].insert(), [{
            "id": "a-usd", "journal_entry_id": "e-usd", "tenant_id": "t1",
            "amount": Decimal("100"), "currency": "USD"}])
        conn.execute(metadata.tables["supplier_ledger_entry"].insert(), [{
            "id": "s-usd", "tenant_id": "t1", "amount": Decimal("100"), "currency": "USD",
            "reference": "INV-9", "entry_date": datetime(2026, 2, 2, tzinfo=UTC)}])


def _rows(engine: sa.Engine, table: str, key: str) -> dict[str, dict]:
    metadata = _schema()
    with engine.connect() as conn:
        return {row._mapping[key]: dict(row._mapping)
                for row in conn.execute(sa.select(metadata.tables[table]))}


# ------------------------------------------------------------------ the conversion itself
def test_the_backfill_converts_a_base_row_at_one_and_a_foreign_row_at_its_recorded_rate():
    engine = sa.create_engine("sqlite://")
    _seed(engine)
    with engine.begin() as conn:
        _migration()._backfill(conn)

    lines = _rows(engine, "journal_line", "id")
    base_row = lines["l-egp"]
    assert base_row["currency"] == "EGP" and base_row["base_currency"] == "EGP"
    assert Decimal(str(base_row["fx_rate"])) == Decimal("1")
    assert Decimal(str(base_row["debit_base"])) == Decimal("1000")

    foreign = lines["l-usd"]
    assert foreign["currency"] == "USD" and foreign["base_currency"] == "EGP"
    assert Decimal(str(foreign["fx_rate"])) == Decimal("48.55")
    assert Decimal(str(foreign["debit_base"])) == Decimal("4855")

    allocations = _rows(engine, "cost_allocation", "id")["a-usd"]
    assert allocations["base_currency"] == "EGP"
    assert Decimal(str(allocations["amount_base"])) == Decimal("4855")

    ledger = _rows(engine, "supplier_ledger_entry", "id")["s-usd"]
    assert Decimal(str(ledger["fx_rate"])) == Decimal("48.55")
    assert Decimal(str(ledger["amount_base"])) == Decimal("4855")


def test_a_foreign_row_with_no_recorded_rate_stops_the_migration_and_names_itself():
    engine = sa.create_engine("sqlite://")
    _seed(engine, with_unrecoverable=True)

    with pytest.raises(RuntimeError) as refusal:
        with engine.begin() as conn:
            _migration()._refuse_without_rates(conn)
    message = str(refusal.value)
    # An operator has to be able to find the rows and the missing pair from the message alone.
    assert "JE-OLD-1" in message
    assert "USD->EGP" in message
    assert "fx_rate" in message
    # It never offers to convert at 1, and it says the schema is untouched.
    assert "Nothing has been changed" in message

    # The refusal is a read: no row was given a currency or a base amount.
    untouched = _rows(engine, "journal_line", "id")["l-old"]
    assert untouched["base_currency"] in (None, "")
    assert Decimal(str(untouched["debit_base"] or 0)) == Decimal("0")

    # And the backfill itself refuses too, so a direct call cannot quietly convert at 1 either.
    with engine.begin() as conn, pytest.raises(RuntimeError):
        _migration()._backfill(conn)


# ------------------------------------------------------------------ the tenant binding
def test_each_tenant_is_bound_before_its_rows_are_read(monkeypatch):
    """The plan runs per tenant with app.tenant_id set, and restores what it replaced.

    On SQLite the binding is a no-op, so this pins the mechanism: every tenant that owns rows is
    bound before its SELECTs and unbound afterwards. On PostgreSQL that same call is what lets the
    FORCE RLS policy answer at all.
    """
    engine = sa.create_engine("sqlite://")
    _seed(engine)
    module = _migration()
    bound: list[str] = []
    released: list[str | None] = []

    def fake_bind(bind, tenant_id):
        bound.append(tenant_id)
        return f"previous-{tenant_id}"

    def fake_unbind(bind, previous):
        released.append(previous)

    monkeypatch.setattr(module, "_bind", fake_bind)
    monkeypatch.setattr(module, "_unbind", fake_unbind)
    with engine.connect() as conn:
        module._plan(conn)

    assert bound == ["t1"], bound
    assert released == ["previous-t1"], released


def test_the_tenant_binding_is_restored_even_when_the_plan_fails(monkeypatch):
    """A failure inside a tenant's block must not leave that tenant bound on the connection.

    A later migration in the same connection would then run against one tenant's rows without
    knowing it, which is exactly the surprise the binding is meant to remove.
    """
    engine = sa.create_engine("sqlite://")
    _seed(engine)
    module = _migration()
    bound: list[str] = []
    released: list[str | None] = []

    def fake_bind(bind, tenant_id):
        bound.append(tenant_id)
        return f"previous-{tenant_id}"

    def fake_unbind(bind, previous):
        released.append(previous)

    def failing_entries(bind, tenant_id):
        raise RuntimeError("the query failed halfway through")

    monkeypatch.setattr(module, "_bind", fake_bind)
    monkeypatch.setattr(module, "_unbind", fake_unbind)
    monkeypatch.setattr(module, "_entries", failing_entries)
    with engine.connect() as conn, pytest.raises(RuntimeError):
        module._plan(conn)

    assert bound == ["t1"], bound
    assert released == ["previous-t1"], released


# ------------------------------------------------------------------ the policy, on a real database
async def test_the_backfill_reaches_rows_when_a_tenant_policy_is_in_force():
    """A row at the pre-0046 defaults is converted by the backfill, not skipped.

    Two claims live here, and they are proved on two connections because one cannot carry both.

    *That the policy hides an unbound reader* is the policy test below, on the application role.

    *That the backfill actually writes* runs where migrations run: `journal_line` is append-only for
    the application role (0015 and 0019 revoke UPDATE, nothing grants it back), so replaying the
    backfill inside a bound application session asks the product to break a promise it keeps on
    purpose, and PostgreSQL answers `permission denied`. A migration is not the application role's
    work, so when the run has `OWNER_DATABASE_URL` the statements run there, in the same transaction
    as the row they convert, and roll back with it. The owner bypasses the policies, which is why it
    proves the write and not the policy.

    On SQLite there is no owner to cross to - one role, no privileges, no policies - so the bound
    application session runs it, which is safe there and only there. Nothing skips.
    """
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from tenant_db import bind, bound_session, tenant_id_for

    module = _migration()
    owner_url = os.environ.get("OWNER_DATABASE_URL", "")
    if not owner_url:
        async with bound_session(slug="nile") as session:
            await _assert_the_backfill_converts_the_legacy_row(session, module)
        return

    engine = create_async_engine(owner_url)
    try:
        async with AsyncSession(engine) as session:
            # Bound, not unbound: the owner bypasses the policies, but the harness's write guard
            # refuses a tenant-scoped write on a session with no tenant, and this row belongs to one.
            await bind(session, await tenant_id_for("nile"))
            await _assert_the_backfill_converts_the_legacy_row(session, module)
    finally:
        await engine.dispose()


async def _assert_the_backfill_converts_the_legacy_row(session, module) -> None:  # noqa: ANN001
    """The row, the backfill and the assertions, on whichever connection the test opened."""
    from sqlalchemy import select

    from app.db.models.entities import JournalEntry, JournalLine, Tenant

    tenant = (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()
    entry = JournalEntry(tenant_id=tenant.id, number="JE-0046-BACKFILL", currency="EGP",
                         memo="backfill probe", status="draft", source_type="manual",
                         lines=[], total_debit=Decimal("5"), total_credit=Decimal("0"))
    session.add(entry)
    await session.flush()
    # Exactly what a line written by the old code looks like after the columns were added.
    session.add(JournalLine(tenant_id=tenant.id, entry_id=entry.id, line_no=1,
                            account_code="110100", description="legacy line",
                            currency="", base_currency="", fx_rate=Decimal("1"),
                            debit=Decimal("5"), credit=Decimal("0"),
                            debit_base=Decimal("0"), credit_base=Decimal("0")))
    await session.flush()

    connection = await session.connection()
    await connection.run_sync(lambda sync: module._backfill(sync))

    row = (await session.execute(
        select(JournalLine).where(JournalLine.entry_id == entry.id)
    )).scalars().one()
    assert row.currency == "EGP"
    assert row.base_currency == "EGP"
    assert row.debit_base == Decimal("5.0000")
    await session.rollback()


@pytest.mark.rls_shape
async def test_the_policy_hides_journal_lines_when_no_tenant_is_bound():
    """PostgreSQL only: the reason the backfill has to bind, proved with SELECT rights alone.

    As the application role, an unbound SELECT of `journal_line` returns nothing while a bound one
    returns the row. That is exactly what a migration reading unbound would see, and it is why a
    backfill without `app.tenant_id` converts nothing and still exits 0. Asserting it this way needs
    no UPDATE privilege, so it runs in the postgres-suite job's least-privilege connection.
    """
    from sqlalchemy import func, select, text
    from tenant_db import bound_session

    from app.db.models.entities import JournalEntry, JournalLine, Tenant

    async with bound_session(slug="nile") as session:
        if session.get_bind().dialect.name != "postgresql":
            pytest.skip("row-level security is PostgreSQL-only; SQLite has no policy to assert")
        tenant = (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()
        entry = JournalEntry(tenant_id=tenant.id, number="JE-0046-POLICY", currency="EGP",
                             memo="policy probe", status="draft", source_type="manual", lines=[],
                             total_debit=Decimal("5"), total_credit=Decimal("0"))
        session.add(entry)
        await session.flush()
        session.add(JournalLine(tenant_id=tenant.id, entry_id=entry.id, line_no=1,
                                account_code="110100", description="policy probe",
                                currency="EGP", base_currency="EGP", fx_rate=Decimal("1"),
                                debit=Decimal("5"), credit=Decimal("0"),
                                debit_base=Decimal("5"), credit_base=Decimal("0")))
        await session.flush()

        def count(sync):
            return sync.execute(select(func.count()).select_from(JournalLine)
                                .where(JournalLine.entry_id == entry.id)).scalar_one()

        connection = await session.connection()
        # Bound (the session's own tenant): the row is visible.
        assert await connection.run_sync(count) == 1
        # Unbound: the policy hides it. This is the state a migration without the binding runs in.
        await session.execute(text("SELECT set_config('app.tenant_id', '', true)"))
        assert await connection.run_sync(count) == 0
        # Restore the session's binding so its own teardown is unaffected.
        await session.execute(text("SELECT set_config('app.tenant_id', :tenant_id, true)"),
                              {"tenant_id": tenant.id})
        await session.rollback()
