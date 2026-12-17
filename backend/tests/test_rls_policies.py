"""Row level security, proved on the tables themselves rather than on the ones that had a policy.

The isolation sweep proves that no route returns another tenant's row. This module proves the layer
underneath it: every table that carries a `tenant_id` has a forced policy, and a row written by one
tenant is invisible to a connection with no tenant bound.

It runs only in the `rls` CI job, because SQLite has no row-level security and a green run there
would say nothing at all about the policies. The skip below is the honest version of that: it names
the job that does run this module instead of quietly passing.
"""
from __future__ import annotations

import os
import uuid
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import text

from app.db.session import SessionLocal, bind_tenant

if os.environ.get("TEST_DATABASE_PREPARED") != "1":
    pytest.skip(
        "row level security is a PostgreSQL guarantee; the default run is the SQLite fallback, which "
        "has none. The `rls` CI job runs this module as the least-privilege role.",
        allow_module_level=True,
    )

#: The tables that carried a tenant_id and no policy until migration 0031. Each one is proved by
#: writing a row and reading it back through a connection with no tenant bound.
PROBED_TABLES = (
    "goods_receipt",
    "supplier_credit_note",
    "supplier_invoice",
    "supplier_ledger_entry",
    "tenant_email_config",
)


async def test_every_tenant_scoped_table_has_a_forced_policy():
    """The net that catches the sixth table.

    A table added with a `tenant_id` and no policy is a table with no database backstop, and nothing
    about the application makes that visible. This reads the catalogue, so a new table fails here
    without anyone having to remember to add it to a list.
    """
    async with SessionLocal() as session:
        rows = (await session.execute(text(
            "SELECT c.relname, "
            "       c.relrowsecurity AND c.relforcerowsecurity AS forced, "
            "       (SELECT count(*) FROM pg_policies p "
            "        WHERE p.schemaname = 'public' AND p.tablename = c.relname "
            "          AND p.policyname LIKE 'tenant_isolation%') AS policies "
            "FROM pg_class c "
            "JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname = 'tenant_id' AND NOT a.attisdropped "
            "WHERE c.relkind = 'r' AND c.relnamespace = 'public'::regnamespace "
            "ORDER BY c.relname"
        ))).all()

    assert rows, "no tenant-scoped table found: the database is not migrated"
    unprotected = [(name, forced, policies) for name, forced, policies in rows if not forced or not policies]
    assert not unprotected, (
        "these tables carry a tenant_id with no forced row level security, so an application filter "
        f"bug would read across tenants with nothing behind it: {unprotected}"
    )
    # The count is not decoration: it is how a table that loses its policy in a later migration is
    # noticed. 79 tenant-scoped tables exist as of migration 0031.
    assert len(rows) >= 79, f"only {len(rows)} tenant-scoped tables; the schema has more"


async def _first_tenant_id(session) -> str:
    return (await session.execute(text("SELECT id FROM tenant ORDER BY created_at LIMIT 1"))).scalar_one()


async def _insert_probe_row(session, table: str, tenant_id: str) -> str:
    """A real row in `table`, built from the columns the database says are required.

    Reading information_schema rather than hard-coding five models' worth of required columns keeps
    the probe honest: it writes what the schema demands, and it fails loudly on a type it does not
    know instead of inserting a half-filled row.
    """
    columns = (await session.execute(text(
        "SELECT column_name, data_type, character_maximum_length FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = :table "
        "  AND is_nullable = 'NO' AND column_default IS NULL "
        "ORDER BY ordinal_position"
    ), {"table": table})).all()
    assert columns, f"{table} reports no required columns; the probe would write nothing"

    suffix = uuid.uuid4().hex[:8]
    params: dict[str, object] = {}
    names: list[str] = []
    values: list[str] = []
    for name, data_type, max_length in columns:
        key = f"p_{name}"
        if name == "tenant_id":
            params[key] = tenant_id
        elif name == "id":
            params[key] = str(uuid.uuid4())
        elif data_type in {"character varying", "character", "text"}:
            value = f"rls-probe-{suffix}"
            # A currency is varchar(3); the value still has to fit the column, and it still has to be
            # unique enough not to collide with a row an earlier failed run left behind.
            params[key] = value[:max_length] if max_length and len(value) > max_length else value
        elif data_type in {"jsonb", "json"}:
            params[key] = "{}"
        elif data_type in {"numeric", "integer", "bigint", "smallint", "double precision", "real"}:
            params[key] = 1
        elif data_type == "boolean":
            params[key] = False
        elif data_type.startswith("timestamp"):
            params[key] = datetime.now(UTC)
        elif data_type == "date":
            params[key] = date.today()
        else:
            raise AssertionError(f"{table}.{name}: the probe does not know how to fill {data_type}")
        names.append(name)
        values.append(f":{key}")

    await session.execute(
        text(f"INSERT INTO {table} ({', '.join(names)}) VALUES ({', '.join(values)})"), params)
    await session.commit()
    return str(params["p_id"])


async def _visible(session, table: str, row_id: str) -> int:
    return (await session.execute(
        text(f"SELECT count(*) FROM {table} WHERE id = :id"), {"id": row_id})).scalar_one()


@pytest.mark.rls_shape
@pytest.mark.parametrize("table", PROBED_TABLES)
async def test_a_row_of_this_table_is_invisible_without_a_bound_tenant(table):
    async with SessionLocal() as session:
        tenant_id = await _first_tenant_id(session)
        await bind_tenant(session, tenant_id)
        row_id = await _insert_probe_row(session, table, tenant_id)
        try:
            assert await _visible(session, table, row_id) == 1, (
                f"{table}: the row its own tenant just wrote is not visible to it"
            )
            await bind_tenant(session, None)
            assert await _visible(session, table, row_id) == 0, (
                f"{table} carries a tenant_id and no working policy: a connection with no tenant "
                "bound can still read another tenant's row"
            )
        finally:
            await bind_tenant(session, tenant_id)
            await session.execute(text(f"DELETE FROM {table} WHERE id = :id"), {"id": row_id})
            await session.commit()
