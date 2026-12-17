"""The harness's own tests: a session that is not bound must fail, loudly, before the policies do.

These are the tests that keep the rest of the conversion honest. The failure this whole module exists
for is quiet: under row-level security an unbound session reads nothing and raises nothing, so a
fixture that lost its binding looks exactly like a fixture that found no rows, and the assertion three
lines later reports a different problem in a different file. Every test here fails if the helper, the
guard or the conftest gate stops doing its job, and none of them needs a passing feature to be green.
"""
from __future__ import annotations

import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import ProgrammingError
from tenant_db import (
    ISOLATION_TENANT_SLUG,
    TenantBindingError,
    UnboundTenantWrite,
    bind,
    bound_session,
    create_tenant,
    guard_is_installed,
    tenant_id_for,
    unbind,
)

from app.db.models.entities import ChannelEvent, Supplier
from app.db.session import SessionLocal

BACKEND = Path(__file__).resolve().parents[1]


async def _current_binding(session) -> str:
    return (await session.execute(text("SELECT current_setting('app.tenant_id', true)"))).scalar_one()


# ------------------------------------------------------------------ the helper binds, and proves it
@pytest.mark.rls_shape  # asserts the GUC, which only PostgreSQL has
async def test_a_helper_opened_session_is_bound_on_the_database_itself():
    """``session.info`` is not evidence: only the GUC the policies read is."""
    tenant_id = await tenant_id_for()
    async with bound_session(tenant_id) as session:
        assert await _current_binding(session) == tenant_id


@pytest.mark.rls_shape  # asserts the GUC survives the commit, which only PostgreSQL has
async def test_the_binding_survives_a_commit_on_the_same_session():
    """The GUC is transaction-local, so it only survives through the engine's ``after_begin`` hook.

    This is the assertion that catches a run where ``TENANT_RLS_ENABLED`` was never set: the first
    query would look bound and every later one would quietly not be.
    """
    tenant_id = await tenant_id_for()
    async with bound_session(tenant_id) as session:
        assert await _current_binding(session) == tenant_id
        await session.commit()
        assert await _current_binding(session) == tenant_id
        await session.execute(select(Supplier.id).limit(1))
        await session.commit()
        assert await _current_binding(session) == tenant_id


async def test_the_helper_refuses_to_hand_out_a_session_it_cannot_bind():
    with pytest.raises(TenantBindingError):
        async with bound_session():
            pass  # pragma: no cover - the context manager raises before yielding
    with pytest.raises(TenantBindingError):
        async with bound_session(""):  # a falsy id must never mean "unbound"
            pass  # pragma: no cover
    with pytest.raises(TenantBindingError):
        async with bound_session(str(uuid.uuid4())):  # a typo'd or stale tenant id
            pass  # pragma: no cover
    with pytest.raises(TenantBindingError):
        await tenant_id_for("no-such-tenant")


@pytest.mark.rls_shape
async def test_switching_tenant_on_one_session_leaves_nothing_of_the_first_behind():
    """A session that moves from tenant A to tenant B must not still be bound to A anywhere."""
    nile = await tenant_id_for()
    other = await tenant_id_for(ISOLATION_TENANT_SLUG)
    name = f"switch-{uuid.uuid4().hex[:8]}"
    async with bound_session(nile) as session:
        session.add(Supplier(tenant_id=nile, name=name, status="approved"))
        await session.commit()
        assert (await session.execute(select(Supplier).where(Supplier.name == name))).scalar_one()

        await bind(session, other)
        assert await _current_binding(session) == other
        # Bound to the second tenant, the first tenant's row is invisible - not merely filtered.
        assert (await session.execute(select(Supplier).where(Supplier.name == name))).scalar_one_or_none() is None


@pytest.mark.rls_shape
async def test_a_second_tenant_is_created_unbound_and_then_bound():
    """The one write that cannot be bound, and the isolation it buys afterwards."""
    from sqlalchemy import delete

    from app.db.models.entities import Tenant

    slug = f"helper-{uuid.uuid4().hex[:8]}"
    tenant = await create_tenant(slug, name="Helper Co")
    try:
        async with bound_session(tenant.id) as session:
            assert await _current_binding(session) == tenant.id
            session.add(ChannelEvent(tenant_id=tenant.id, channel="whatsapp", kind="new_tenant_probe",
                                     detail={}))
            await session.flush()
            await session.rollback()
        # The policy on `tenant` is id-scoped once a tenant is bound: the demo tenant cannot see it.
        async with bound_session(await tenant_id_for()) as session:
            seen = (await session.execute(select(Tenant.id).where(Tenant.id == tenant.id))).scalar_one_or_none()
        assert seen is None
    finally:
        async with SessionLocal() as cleanup:
            session_cleanup = cleanup
            session_cleanup.info["allow_unbound_write"] = "removing the tenant this test created"
            await session_cleanup.execute(delete(Tenant).where(Tenant.id == tenant.id))
            await session_cleanup.commit()


# ------------------------------------------------------------------ the write guard
@pytest.mark.rls_shape
async def test_the_guard_turns_an_accidental_unbound_write_into_a_failure_in_this_test():
    """The red test for the next person who reaches for ``SessionLocal``.

    Without the guard this insert reaches PostgreSQL, which refuses it with a policy error that names
    a table and not a test. With it the failure names the model, the missing binding and the fix.
    """
    assert guard_is_installed(), "conftest must install the write guard in the production shape"
    tenant_id = await tenant_id_for()
    async with SessionLocal() as session:  # deliberately raw, the mistake being guarded against
        session.add(ChannelEvent(tenant_id=tenant_id, channel="whatsapp", kind="unbound_probe", detail={}))
        with pytest.raises(UnboundTenantWrite) as caught:
            await session.flush()
        await session.rollback()
    assert "ChannelEvent" in str(caught.value)
    assert "bound_session" in str(caught.value)


@pytest.mark.rls_shape
async def test_the_guard_refuses_a_write_for_a_tenant_the_session_is_not_bound_to():
    nile = await tenant_id_for()
    other = await tenant_id_for(ISOLATION_TENANT_SLUG)
    async with bound_session(nile) as session:
        session.add(ChannelEvent(tenant_id=other, channel="whatsapp", kind="cross_tenant_probe", detail={}))
        with pytest.raises(UnboundTenantWrite) as caught:
            await session.flush()
        await session.rollback()
    assert other in str(caught.value)


@pytest.mark.rls_shape
async def test_a_bound_write_passes_the_guard():
    tenant_id = await tenant_id_for()
    async with bound_session(tenant_id) as session:
        session.add(ChannelEvent(tenant_id=tenant_id, channel="whatsapp", kind="bound_probe", detail={}))
        await session.flush()  # the guard lets this through; nothing is committed
        await session.rollback()


# ------------------------------------------------------------------ the unbound path stays reachable
@pytest.mark.rls_shape
async def test_a_deliberately_unbound_session_is_refused_by_the_database_not_by_the_guard():
    """The helper makes un-binding explicit, and the policy - not the helper - is what refuses it."""
    tenant_id = await tenant_id_for()
    async with bound_session(tenant_id) as session:
        await unbind(session, purpose="proving PostgreSQL refuses an unbound insert")
        assert await _current_binding(session) == ""
        session.add(ChannelEvent(tenant_id=tenant_id, channel="whatsapp", kind="unbound_probe", detail={}))
        with pytest.raises(ProgrammingError) as caught:
            await session.flush()
        await session.rollback()
    assert "row-level security" in str(caught.value)


async def test_unbind_requires_a_stated_reason():
    tenant_id = await tenant_id_for()
    async with bound_session(tenant_id) as session:
        with pytest.raises(TenantBindingError):
            await unbind(session, purpose="")


# ------------------------------------------------------------------ the suite cannot pick a database by accident
def test_the_harness_refuses_to_run_without_a_stated_database():
    """No prepared PostgreSQL and no explicit SQLite opt-in must be a hard stop, not a fallback.

    Run in a subprocess on purpose: the gate fires while ``conftest`` is being imported, which cannot
    be observed from inside an already-imported suite.
    """
    env = {k: v for k, v in os.environ.items()
           if k not in {"TEST_DATABASE_PREPARED", "PROCUREAI_TESTS_ALLOW_SQLITE", "DATABASE_URL"}}
    completed = subprocess.run(
        [sys.executable, "-c", "import conftest"],
        cwd=BACKEND / "tests", env=env, capture_output=True, text=True, timeout=180, check=False,
    )
    output = completed.stdout + completed.stderr
    assert completed.returncode != 0, "the suite ran without being told which database to use"
    assert "refuses to guess which database" in output, output[-2000:]
    assert "PROCUREAI_TESTS_ALLOW_SQLITE" in output, output[-2000:]
