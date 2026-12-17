"""What an operator may read out of the audit trail, and what stays invisible.

`audit_log` holds two kinds of row. A tenant row belongs to one tenant and the tenant policy shows it
to that tenant alone. A platform row has `tenant_id IS NULL`: a webhook from a number that matches no
tenant, a sign-in that failed before anybody was known. The application writes those rows and cannot
read them back, which is correct; the operator role added in migration 0036 reads exactly those rows
and nothing else.

Three things are asserted here, because a policy that only widened access would be half the story:
the operator can read the platform chain, it cannot read a tenant's trail, and the platform chain is
still a chain - the application appends to it through a SECURITY DEFINER function (migration 0037)
that answers with the head hash, so consecutive platform entries link up instead of each starting
from GENESIS and reporting the trail as tampered.
"""
from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import select
from tenant_db import bound_session, tenant_id_for

from app.db.models.entities import AuditLog
from app.services.audit import audit, verify_chain

#: The platform row is invisible to the application role because of a policy; on SQLite there is none,
#: so that one assertion would be meaningless. The rest skip through the `operator_db` fixture.
prepared_only = pytest.mark.skipif(
    os.environ.get("TEST_DATABASE_PREPARED") != "1",
    reason="the application role cannot read platform rows because of row-level security",
)


async def _platform_row(action: str = "channel.unknown_recipient") -> str:
    """A row no tenant owns, appended the way the application appends one."""
    async with bound_session(slug="nile") as session:
        row = await audit(session, tenant_id=None, action=action, actor_type="system",
                          actor_label="operator-read-test",
                          after={"marker": uuid.uuid4().hex[:8]})
        await session.commit()
        return row.id


async def _tenant_row(action: str = "audit.operator_visibility") -> str:
    tenant_id = await tenant_id_for("nile")
    async with bound_session(tenant_id) as session:
        row = await audit(session, tenant_id=tenant_id, action=action, actor_type="user",
                          actor_label="operator-read-test",
                          after={"marker": uuid.uuid4().hex[:8]})
        await session.commit()
        return row.id


async def test_the_operator_reads_a_platform_row(operator_db):
    row_id = await _platform_row()

    found = (await operator_db.execute(
        select(AuditLog.id).where(AuditLog.id == row_id))).scalar_one_or_none()

    assert found == row_id, "the operator exists to read the rows no tenant owns"


async def test_the_operator_cannot_read_a_tenant_row(operator_db):
    row_id = await _tenant_row()

    found = (await operator_db.execute(
        select(AuditLog.id).where(AuditLog.id == row_id))).scalar_one_or_none()

    assert found is None, "the operator policy must not widen what a tenant row exposes"
    # And the whole table, not just this id: every row the operator can see has no tenant.
    visible = (await operator_db.execute(select(AuditLog.tenant_id))).scalars().all()
    assert visible and set(visible) == {None}


@prepared_only
async def test_the_application_role_cannot_read_a_platform_row():
    row_id = await _platform_row()

    async with bound_session(slug="nile") as session:
        found = (await session.execute(
            select(AuditLog.id).where(AuditLog.id == row_id))).scalar_one_or_none()

    assert found is None, "a platform row is the operator's to read, not the tenant's"


async def test_two_platform_rows_written_by_the_application_chain_together(operator_db):
    """The append cannot read the chain, so it asks for the head hash and links to it.

    Before migration 0037 every platform row started from GENESIS, so the second one broke the chain
    and `verify_chain` reported a false tamper alarm to whoever could read it.
    """
    first = await _platform_row("test.platform_chain")
    second = await _platform_row("test.platform_chain")

    rows = {row.id: row for row in (await operator_db.execute(
        select(AuditLog).where(AuditLog.id.in_([first, second])))).scalars().all()}
    assert set(rows) == {first, second}
    assert rows[first].prev_hash != rows[second].prev_hash, "each entry must link to the one before"
    assert rows[second].prev_hash, "a platform row after the first cannot start from GENESIS"

    result = await verify_chain(operator_db, None)
    assert result["ok"] is True, result
    assert result["checked"] >= 2
