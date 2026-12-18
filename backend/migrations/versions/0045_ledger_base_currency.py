"""the ledger keeps a currency and a base amount on every line

Revision ID: 0045_ledger_base_currency
Revises: 0044_honest_delivery_backfill
Create Date: 2026-12-18 00:00:00

Until now a journal line carried only an amount, and the amount was read in whatever currency its
entry header named. The trial balance summed those amounts across currencies and labelled the total
with the first row's currency, so a tenant that bought in USD and EGP got an arithmetically wrong
report that looked plausible. The same hole ran through the cost report and the supplier sub-ledger.

This revision gives every line its own currency, the tenant's base currency at posting, the FX rate
used and the converted debit/credit. The rate is frozen on the row, which is what makes a later rate
change unable to rewrite a posted entry. `cost_allocation` and `supplier_ledger_entry` get the same
three facts, because the cost report and the supplier balance read them.

**Existing rows.** They were posted by code that had no rate to store, so there is no conversion to
recover from them. An entry already in the tenant's base currency converts at 1, which is exact. An
entry in another currency uses the latest `fx_rate` row this tenant had recorded on or before the
entry date - a rate the application itself stored, not one invented here.

Where a foreign row has no recorded rate, this migration **refuses to run** and names the rows. It
does not convert them at 1: a dollar amount relabelled as a pound is not a preserved face value, it
is a confident wrong number in the books, and it is harder to notice than the totals that matched
nothing before. The operator records the missing rates (an `fx_rate` row per pair and date) and runs
`alembic upgrade head` again; the check happens before any column is added, so a refused run leaves
the schema exactly as it found it.
"""
from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal

import sqlalchemy as sa
from alembic import op

revision: str = "0045_ledger_base_currency"
down_revision: str | None = "0044_honest_delivery_backfill"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

MONEY = Decimal("0.0001")
RATE = Decimal("0.0000000001")

#: Typed Core tables, so a Decimal parameter is bound the way each dialect expects (SQLite has no
#: Decimal adapter of its own, PostgreSQL does) instead of being stringified by hand.
journal_line = sa.table(
    "journal_line",
    sa.column("id", sa.String),
    sa.column("entry_id", sa.String),
    sa.column("tenant_id", sa.String),
    sa.column("debit", sa.Numeric(18, 4)),
    sa.column("credit", sa.Numeric(18, 4)),
    sa.column("currency", sa.String),
    sa.column("base_currency", sa.String),
    sa.column("fx_rate", sa.Numeric(24, 10)),
    sa.column("debit_base", sa.Numeric(18, 4)),
    sa.column("credit_base", sa.Numeric(18, 4)),
)
journal_entry = sa.table(
    "journal_entry",
    sa.column("id", sa.String),
    sa.column("tenant_id", sa.String),
    sa.column("number", sa.String),
    sa.column("currency", sa.String),
    sa.column("entry_date", sa.DateTime(timezone=True)),
)
cost_allocation = sa.table(
    "cost_allocation",
    sa.column("id", sa.String),
    sa.column("journal_entry_id", sa.String),
    sa.column("tenant_id", sa.String),
    sa.column("amount", sa.Numeric(18, 4)),
    sa.column("currency", sa.String),
    sa.column("base_currency", sa.String),
    sa.column("fx_rate", sa.Numeric(24, 10)),
    sa.column("amount_base", sa.Numeric(18, 4)),
)
supplier_ledger_entry = sa.table(
    "supplier_ledger_entry",
    sa.column("id", sa.String),
    sa.column("tenant_id", sa.String),
    sa.column("amount", sa.Numeric(18, 4)),
    sa.column("currency", sa.String),
    sa.column("base_currency", sa.String),
    sa.column("fx_rate", sa.Numeric(24, 10)),
    sa.column("amount_base", sa.Numeric(18, 4)),
    sa.column("entry_date", sa.DateTime(timezone=True)),
    sa.column("reference", sa.String),
)
tenant = sa.table(
    "tenant",
    sa.column("id", sa.String),
    sa.column("currency", sa.String),
    sa.column("name", sa.String),
)
fx_rate = sa.table(
    "fx_rate",
    sa.column("tenant_id", sa.String),
    sa.column("base", sa.String),
    sa.column("quote", sa.String),
    sa.column("rate", sa.Numeric(24, 10)),
    sa.column("as_of", sa.DateTime(timezone=True)),
)


def _code(value: object) -> str:
    return str(value or "").upper()[:3]


def _as_datetime(value: object) -> datetime | None:
    """Naive UTC, always: SQLite hands back naive values and PostgreSQL aware ones, and comparing the
    two raises. The migration only ever compares instants, so one shape is enough."""
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, str) and value:
        try:
            moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if moment.tzinfo is not None:
        moment = moment.astimezone(UTC).replace(tzinfo=None)
    return moment


def _money(value: object) -> Decimal:
    return Decimal(str(value if value is not None else 0)).quantize(MONEY, rounding=ROUND_HALF_UP)


def _recorded_rates(bind: sa.Connection) -> dict[tuple[str, str, str], list]:
    rows = bind.execute(sa.select(fx_rate.c.tenant_id, fx_rate.c.base, fx_rate.c.quote,
                                  fx_rate.c.rate, fx_rate.c.as_of)).all()
    recorded: dict[tuple[str, str, str], list] = {}
    for tenant_id, base, quote, rate, as_of in rows:
        recorded.setdefault((tenant_id, _code(base), _code(quote)), []).append((rate, _as_datetime(as_of)))
    for pairs in recorded.values():
        pairs.sort(key=lambda pair: (pair[1] is None, pair[1]), reverse=True)
    return recorded


def _rate(cache: dict[tuple, Decimal | None], recorded: dict[tuple[str, str, str], list],
          tenant_id: str, base: str, quote: str, as_of: object) -> Decimal | None:
    """The tenant's own recorded rate for the pair on or before ``as_of``.

    1 when the row is already in the base currency. ``None`` when the row is in another currency and
    the tenant recorded no rate for it on or before that date: that row cannot be converted honestly,
    and the caller refuses rather than guessing.
    """
    base, quote = _code(base), _code(quote)
    if not base or not quote or base == quote:
        return Decimal("1")
    moment = _as_datetime(as_of)
    # The entry date is part of the key: two entries in the same pair can be posted months apart and
    # must not share a rate.
    key = (tenant_id, base, quote, moment)
    if key in cache:
        return cache[key]
    candidates = [row for row in recorded.get((tenant_id, base, quote), [])
                  if moment is None or row[1] is None or row[1] <= moment]
    rate: Decimal | None
    if candidates:
        rate = Decimal(str(candidates[0][0]))
    else:
        inverse = [row for row in recorded.get((tenant_id, quote, base), [])
                   if moment is None or row[1] is None or row[1] <= moment]
        rate = ((Decimal("1") / Decimal(str(inverse[0][0])))
                if inverse and Decimal(str(inverse[0][0])) > 0 else None)
    if rate is not None:
        rate = rate.quantize(RATE, rounding=ROUND_HALF_UP)
    cache[key] = rate
    return rate


def _bind(bind: sa.Connection, tenant_id: str) -> str | None:
    """Put ``app.tenant_id`` in force for the next statements; returns the value it replaced.

    `journal_line`, `cost_allocation`, `supplier_ledger_entry` and `fx_rate` are FORCE ROW LEVEL
    SECURITY with a tenant policy, so a statement without this setting sees no rows - including for
    the table owner, because FORCE applies the policy to the owner too. A migration that reads and
    writes them unbound updates nothing and still exits 0, leaving every pre-existing line at the
    server defaults. Binding the tenant is what makes the backfill reach the rows.
    """
    if bind.dialect.name != "postgresql":
        return None  # SQLite has no policies and no set_config
    previous = bind.execute(sa.text("SELECT current_setting('app.tenant_id', true)")).scalar()
    bind.execute(sa.text("SELECT set_config('app.tenant_id', :tenant_id, true)"),
                 {"tenant_id": tenant_id})
    return previous


def _unbind(bind: sa.Connection, previous: str | None) -> None:
    if bind.dialect.name != "postgresql":
        return
    bind.execute(sa.text("SELECT set_config('app.tenant_id', :previous, true)"),
                 {"previous": previous or ""})


def _tenants(bind: sa.Connection) -> list[tuple[str, str, str]]:
    """Every tenant that owns ledger rows, read unbound.

    0019 does put a policy on `tenant`, and it is what makes this read correct: its USING clause is
    ``app.tenant_id IS NULL OR id = app.tenant_id``, so with nothing bound it reads every row. That is
    the only unbound read in this migration; everything after it runs with a tenant in force.
    """
    return [(row[0], row[1], row[2]) for row in bind.execute(
        sa.select(tenant.c.id, tenant.c.currency, tenant.c.name)).all()]


def _entries(bind: sa.Connection, tenant_id: str) -> dict[str, tuple]:
    return {row[0]: row for row in bind.execute(
        sa.select(journal_entry.c.id, journal_entry.c.tenant_id, journal_entry.c.currency,
                  journal_entry.c.entry_date, journal_entry.c.number)
        .where(journal_entry.c.tenant_id == tenant_id)).all()}


def _recorded_rates(bind: sa.Connection, tenant_id: str) -> dict[tuple[str, str], list]:
    rows = bind.execute(sa.select(fx_rate.c.base, fx_rate.c.quote, fx_rate.c.rate, fx_rate.c.as_of)
                        .where(fx_rate.c.tenant_id == tenant_id)).all()
    recorded: dict[tuple[str, str], list] = {}
    for base, quote, rate, as_of in rows:
        recorded.setdefault((_code(base), _code(quote)), []).append((rate, _as_datetime(as_of)))
    for pairs in recorded.values():
        pairs.sort(key=lambda pair: (pair[1] is None, pair[1]), reverse=True)
    return recorded


def _rate(cache: dict[tuple, Decimal | None], recorded: dict[tuple[str, str], list],
          tenant_id: str, base: str, quote: str, as_of: object) -> Decimal | None:
    """The tenant's own recorded rate for the pair on or before ``as_of``.

    1 when the row is already in the base currency. ``None`` when the row is in another currency and
    the tenant recorded no rate for it on or before that date: that row cannot be converted honestly,
    and the caller refuses rather than guessing.
    """
    base, quote = _code(base), _code(quote)
    if not base or not quote or base == quote:
        return Decimal("1")
    moment = _as_datetime(as_of)
    # The entry date is part of the key: two entries in the same pair can be posted months apart and
    # must not share a rate.
    key = (tenant_id, base, quote, moment)
    if key in cache:
        return cache[key]
    candidates = [row for row in recorded.get((base, quote), [])
                  if moment is None or row[1] is None or row[1] <= moment]
    rate: Decimal | None
    if candidates:
        rate = Decimal(str(candidates[0][0]))
    else:
        inverse = [row for row in recorded.get((quote, base), [])
                   if moment is None or row[1] is None or row[1] <= moment]
        rate = ((Decimal("1") / Decimal(str(inverse[0][0])))
                if inverse and Decimal(str(inverse[0][0])) > 0 else None)
    if rate is not None:
        rate = rate.quantize(RATE, rounding=ROUND_HALF_UP)
    cache[key] = rate
    return rate


def _plan(bind: sa.Connection) -> tuple[dict[str, list[tuple[object, str, dict]]], list[str]]:
    """Every row this migration must convert, per tenant, and the rows it cannot.

    Reads only: the refusal has to happen before a column is added, so a deployment that cannot be
    migrated is left exactly as it was rather than half-upgraded. Each tenant's reads run with
    ``app.tenant_id`` set, or the policies answer with no rows and the backfill silently does nothing.
    """
    plan: dict[str, list[tuple[object, str, dict]]] = {}
    missing: list[str] = []
    cache: dict[tuple, Decimal | None] = {}

    for tenant_id, tenant_currency, tenant_name in _tenants(bind):
        base_currency = _code(tenant_currency) or "EGP"
        previous = _bind(bind, tenant_id)
        try:
            entries = _entries(bind, tenant_id)
            recorded = _recorded_rates(bind, tenant_id)
            tenant_plan: list[tuple[object, str, dict]] = []

            def describe(kind: str, label: str, currency: str, amount: object,
                         entry_date: object, *, _name: str = tenant_name,
                         _base: str = base_currency) -> str:
                when = _as_datetime(entry_date)
                return (f"{kind} {label} on {when.date().isoformat() if when else 'an unknown date'}: "
                        f"{_money(amount)} {currency or '?'} in tenant {_name} "
                        f"(base {_base}) - no {currency}->{_base} rate recorded on "
                        f"or before that date")

            for line_id, entry_id, debit, credit in bind.execute(
                sa.select(journal_line.c.id, journal_line.c.entry_id,
                          journal_line.c.debit, journal_line.c.credit)
                .where(journal_line.c.tenant_id == tenant_id)
            ).all():
                entry = entries.get(entry_id)
                currency = _code(entry[2]) if entry else base_currency
                entry_date = entry[3] if entry else None
                rate = _rate(cache, recorded, tenant_id, currency, base_currency, entry_date)
                if rate is None:
                    missing.append(describe("journal line", entry[4] if entry else str(entry_id),
                                            currency, _money(debit) + _money(credit), entry_date))
                    continue
                tenant_plan.append((journal_line, line_id, {
                    "currency": currency, "base_currency": base_currency, "fx_rate": rate,
                    "debit_base": _money(_money(debit) * rate),
                    "credit_base": _money(_money(credit) * rate),
                }))

            for allocation_id, entry_id, amount in bind.execute(
                sa.select(cost_allocation.c.id, cost_allocation.c.journal_entry_id,
                          cost_allocation.c.amount)
                .where(cost_allocation.c.tenant_id == tenant_id)
            ).all():
                entry = entries.get(entry_id)
                currency = _code(entry[2]) if entry else base_currency
                entry_date = entry[3] if entry else None
                rate = _rate(cache, recorded, tenant_id, currency, base_currency, entry_date)
                if rate is None:
                    missing.append(describe("cost allocation", entry[4] if entry else str(entry_id),
                                            currency, amount, entry_date))
                    continue
                tenant_plan.append((cost_allocation, allocation_id, {
                    "currency": currency, "base_currency": base_currency, "fx_rate": rate,
                    "amount_base": _money(_money(amount) * rate),
                }))

            for row_id, amount, currency, entry_date, reference in bind.execute(
                sa.select(supplier_ledger_entry.c.id, supplier_ledger_entry.c.amount,
                          supplier_ledger_entry.c.currency, supplier_ledger_entry.c.entry_date,
                          supplier_ledger_entry.c.reference)
                .where(supplier_ledger_entry.c.tenant_id == tenant_id)
            ).all():
                rate = _rate(cache, recorded, tenant_id, _code(currency) or base_currency,
                             base_currency, entry_date)
                if rate is None:
                    missing.append(describe("supplier ledger row", str(reference or row_id),
                                            _code(currency), amount, entry_date))
                    continue
                tenant_plan.append((supplier_ledger_entry, row_id, {
                    "currency": _code(currency) or base_currency, "base_currency": base_currency,
                    "fx_rate": rate, "amount_base": _money(_money(amount) * rate),
                }))
        finally:
            _unbind(bind, previous)
        plan[tenant_id] = tenant_plan

    return plan, missing


def _refuse_without_rates(bind: sa.Connection) -> None:
    _planned, missing = _plan(bind)
    if not missing:
        return
    shown = missing[:10]
    more = "" if len(missing) <= len(shown) else f"\n  ... and {len(missing) - len(shown)} more"
    raise RuntimeError(
        "0045_ledger_base_currency will not run: "
        f"{len(missing)} posted row(s) are in a foreign currency with no recorded FX rate, and this "
        "migration will not relabel a foreign amount as base currency.\n  "
        + "\n  ".join(shown) + more
        + "\nRecord the missing rates (fx_rate: tenant_id, base, quote, rate, as_of on or before the "
          "row's date, source='manual') and run `alembic upgrade head` again. Nothing has been "
          "changed."
    )


def _backfill(bind: sa.Connection) -> None:
    plan, missing = _plan(bind)
    if missing:  # the upgrade refuses before this point; kept so a direct call cannot invent a rate
        raise RuntimeError(f"0045 cannot convert {len(missing)} row(s): {missing[0]}")
    for tenant_id, rows in plan.items():
        previous = _bind(bind, tenant_id)
        try:
            for table, row_id, values in rows:
                bind.execute(table.update().where(table.c.id == row_id).values(**values))
        finally:
            _unbind(bind, previous)


def upgrade() -> None:
    # The refusal comes first and touches nothing: on SQLite DDL is not transactional, so a check
    # after the columns were added could leave a half-upgraded schema behind.
    _refuse_without_rates(op.get_bind())

    for table, columns in (
        ("journal_line", (
            sa.Column("currency", sa.String(length=3), nullable=False, server_default=""),
            sa.Column("base_currency", sa.String(length=3), nullable=False, server_default=""),
            sa.Column("fx_rate", sa.Numeric(precision=24, scale=10), nullable=False, server_default="1"),
            sa.Column("debit_base", sa.Numeric(precision=18, scale=4), nullable=False, server_default="0"),
            sa.Column("credit_base", sa.Numeric(precision=18, scale=4), nullable=False, server_default="0"),
        )),
        ("cost_allocation", (
            sa.Column("base_currency", sa.String(length=3), nullable=False, server_default=""),
            sa.Column("fx_rate", sa.Numeric(precision=24, scale=10), nullable=False, server_default="1"),
            sa.Column("amount_base", sa.Numeric(precision=18, scale=4), nullable=False, server_default="0"),
        )),
        ("supplier_ledger_entry", (
            sa.Column("base_currency", sa.String(length=3), nullable=False, server_default=""),
            sa.Column("fx_rate", sa.Numeric(precision=24, scale=10), nullable=False, server_default="1"),
            sa.Column("amount_base", sa.Numeric(precision=18, scale=4), nullable=False, server_default="0"),
        )),
    ):
        for column in columns:
            op.add_column(table, column)

    _backfill(op.get_bind())

    # The backfill is done; no column keeps a server default, so the models stay the only truth.
    for table, names in (
        ("journal_line", ("currency", "base_currency", "fx_rate", "debit_base", "credit_base")),
        ("cost_allocation", ("base_currency", "fx_rate", "amount_base")),
        ("supplier_ledger_entry", ("base_currency", "fx_rate", "amount_base")),
    ):
        with op.batch_alter_table(table) as batch:
            for name in names:
                batch.alter_column(name, server_default=None)


def downgrade() -> None:
    for table, names in (
        ("journal_line", ("currency", "base_currency", "fx_rate", "debit_base", "credit_base")),
        ("cost_allocation", ("base_currency", "fx_rate", "amount_base")),
        ("supplier_ledger_entry", ("base_currency", "fx_rate", "amount_base")),
    ):
        for name in names:
            op.drop_column(table, name)
