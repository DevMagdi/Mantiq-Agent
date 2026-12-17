"""The write guard sees ORM flushes; the database is what catches everything else.

`tenant_db.install_unbound_write_guard` raises on a tenant-scoped ORM instance added, changed or
deleted on a session with no tenant bound. It hooks `before_flush`, so a Core `insert()` or
`delete()` statement goes straight past it. That is not a hole in the guard's purpose - the guard is
a loud early failure for the common shape - but it is only safe because the policies catch the rest,
and this module proves which half catches which:

* a Core INSERT on an unbound session is refused by the database, loudly;
* a Core DELETE on an unbound session matches nothing and raises nothing, which is the silent half
  the guard cannot help with and the reason every fixture in this suite binds.

If either of these stops holding, an unbound fixture stops being merely broken and starts being
wrong quietly, so both are asserted rather than described.
"""
from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import delete, func, insert, select
from sqlalchemy.exc import ProgrammingError
from tenant_db import bound_session, tenant_id_for, unbind

from app.db.models.entities import Supplier

#: Everything here is about what the policies do, and SQLite has no policies: the whole module would
#: be asserting nothing there.
pytestmark = pytest.mark.skipif(
    os.environ.get("TEST_DATABASE_PREPARED") != "1",
    reason="row-level security is what catches a Core statement, and SQLite has none",
)


async def test_a_core_insert_on_an_unbound_session_is_refused_by_the_policies():
    tenant_id = await tenant_id_for("nile")
    async with bound_session(slug="nile") as session:
        await unbind(session, purpose="proving a Core insert is refused with no tenant bound")
        with pytest.raises(ProgrammingError) as refused:
            await session.execute(insert(Supplier).values(
                id=str(uuid.uuid4()), tenant_id=tenant_id, name=f"Unbound {uuid.uuid4().hex[:6]}",
                name_ar="", status="approved", country="EG", preferred_language="en",
                preferred_channel="email", categories=[],
            ))
        assert "row-level security" in str(refused.value).lower()


async def test_a_core_delete_on_an_unbound_session_deletes_nothing_and_says_nothing():
    tenant_id = await tenant_id_for("nile")
    async with bound_session(tenant_id) as session:
        supplier_id = (await session.execute(
            select(Supplier.id).where(Supplier.tenant_id == tenant_id).limit(1))).scalar_one()

    async with bound_session(slug="nile") as session:
        await unbind(session, purpose="proving a Core delete matches nothing without a tenant bound")
        result = await session.execute(delete(Supplier).where(Supplier.id == supplier_id))
        await session.commit()
        assert result.rowcount == 0, "an unbound delete must not touch a tenant's row"

    async with bound_session(tenant_id) as session:
        still_there = (await session.execute(
            select(func.count()).select_from(Supplier).where(Supplier.id == supplier_id))).scalar_one()
    assert still_there == 1, "the row the unbound delete could not see is still there"
