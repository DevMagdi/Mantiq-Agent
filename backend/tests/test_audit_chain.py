"""The audit trail is tamper-evident (FR-AUTH-4, NFR-AI-2).

The chain is `sha256(prev_hash + canonical row payload)` per tenant. These tests write rows and verify
the chain, then try to alter and delete rows behind the application's back - the same SQL an operator
with a connection could run.

On PostgreSQL the attempt never lands: `audit_log_no_update` / `audit_log_no_delete` (migration 0010)
raise `audit_log is append-only` before the row is touched, and the application role has no UPDATE or
DELETE grant on the table at all (migration 0019). That is the stronger statement, and it is what a
deployment relies on: the row cannot be altered, so the chain never has to notice. The SQLite fallback
has neither the trigger nor the grant, so there the chain itself is what notices - both halves are
asserted below, and neither is skipped: each backend is held to the guarantee it actually offers.
"""
from __future__ import annotations

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import ProgrammingError
from tenant_db import bound_session, tenant_id_for

from app.db.models.entities import AuditLog, Tenant
from app.db.session import SessionLocal
from app.services.audit import audit, verify_chain


def _append_only_trigger(session) -> bool:
    """Whether this connection has the append-only trigger the chain tests depend on.

    The trigger is PostgreSQL-only (migration 0010 returns early on any other dialect), so on SQLite
    an UPDATE or a DELETE succeeds and the chain is the only thing standing between a tampered row and
    a green verification. The tests below say which of the two they are asserting rather than assuming
    the PostgreSQL shape on a backend that cannot offer it.
    """
    return session.get_bind().dialect.name == "postgresql"


async def _refused(session, statement, params) -> str:
    """Attempt the tamper inside a savepoint and return the database's refusal.

    Two controls stand in front of the row on PostgreSQL: the application role has no UPDATE or DELETE
    grant on `audit_log` (migration 0019), and `audit_log_no_update` / `audit_log_no_delete` raise
    `audit_log is append-only` (migration 0010). Which one answers depends on the order the database
    checks them - a privilege is checked before the trigger runs - so either refusal is accepted, and
    what is not accepted is the statement succeeding. A savepoint is used so the refusal rolls back to
    it and the rows the test wrote survive for the "nothing changed" assertion that follows.
    """
    with pytest.raises(ProgrammingError) as refused:
        async with session.begin_nested():
            await session.execute(statement, params)
    message = str(refused.value)
    assert "permission denied" in message or "append-only" in message, message
    return message


async def _a_tenant_other_than(tenant_id: str) -> str:
    """The id of some other tenant, read unbound: the tenant table is the one an unbound session sees."""
    async with SessionLocal() as session:
        found = (await session.execute(
            select(Tenant.id).where(Tenant.id != tenant_id).order_by(Tenant.created_at)
        )).scalars().first()
    assert found is not None, "the demo bootstrap creates a platform tenant as well"
    return found


async def test_new_rows_form_a_verifiable_chain():
    tenant_id = await tenant_id_for("nile")
    async with bound_session(tenant_id) as session:
        before = await verify_chain(session, tenant_id)
        assert before["ok"] is True

        first = await audit(session, tenant_id=tenant_id, action="test.chain.one", actor_label="pytest",
                            after={"step": 1})
        second = await audit(session, tenant_id=tenant_id, action="test.chain.two", actor_label="pytest",
                             after={"step": 2})
        assert first.prev_hash == before["head"]
        assert second.prev_hash == first.row_hash
        assert first.row_hash != second.row_hash

        after = await verify_chain(session, tenant_id)
        assert after["ok"] is True
        assert after["checked"] == before["checked"] + 2
        assert after["head"] == second.row_hash
        await session.rollback()


async def test_altering_a_row_is_refused_before_the_chain_has_anything_to_notice():
    """On PostgreSQL the row cannot be altered at all; on SQLite the chain names the row that changed."""
    tenant_id = await tenant_id_for("nile")
    async with bound_session(tenant_id) as session:
        row = await audit(session, tenant_id=tenant_id, action="test.chain.tamper", actor_label="pytest",
                          after={"amount": "1000"})
        await audit(session, tenant_id=tenant_id, action="test.chain.after", actor_label="pytest")
        await session.flush()
        assert (await verify_chain(session, tenant_id))["ok"] is True
        row_id = row.id

        tamper = text("UPDATE audit_log SET after = :after WHERE id = :id")
        params = {"after": '{"amount": "1"}', "id": row_id}
        if _append_only_trigger(session):
            await _refused(session, tamper, params)

            session.expunge_all()  # re-read the rows: the refusal happened outside the identity map
            result = await verify_chain(session, tenant_id)
            assert result["ok"] is True, "a refused UPDATE must leave the chain intact"
            stored = (await session.execute(select(AuditLog).where(AuditLog.id == row_id))).scalar_one()
            assert stored.after == {"amount": "1000"}, "the row still says what was written"
        else:
            # No trigger and no grant on this backend: the UPDATE lands, and the chain is the control.
            await session.execute(tamper, params)
            session.expunge_all()
            result = await verify_chain(session, tenant_id)
            assert result["ok"] is False
            assert result["broken_at"] == row_id
            assert result["reason"] in {"row_hash_mismatch", "prev_hash_mismatch"}
        await session.rollback()


async def test_deleting_a_row_is_refused_before_the_chain_has_anything_to_notice():
    tenant_id = await tenant_id_for("nile")
    async with bound_session(tenant_id) as session:
        first = await audit(session, tenant_id=tenant_id, action="test.chain.keep", actor_label="pytest")
        middle = await audit(session, tenant_id=tenant_id, action="test.chain.middle", actor_label="pytest")
        await audit(session, tenant_id=tenant_id, action="test.chain.tail", actor_label="pytest")
        await session.flush()
        assert (await verify_chain(session, tenant_id))["ok"] is True
        first_id, middle_id = first.id, middle.id

        remove = text("DELETE FROM audit_log WHERE id = :id")
        if _append_only_trigger(session):
            await _refused(session, remove, {"id": middle_id})

            session.expunge_all()
            result = await verify_chain(session, tenant_id)
            assert result["ok"] is True, "a refused DELETE must leave the chain intact"
            assert (await session.execute(
                select(AuditLog.id).where(AuditLog.id == middle_id)
            )).scalar_one_or_none() == middle_id, "the row is still there"
        else:
            await session.execute(remove, {"id": middle_id})
            session.expunge_all()
            result = await verify_chain(session, tenant_id)
            assert result["ok"] is False
            assert result["reason"] == "prev_hash_mismatch", "the row after the deleted one no longer links"
            assert first_id != result["broken_at"]
        await session.rollback()


async def test_each_tenant_has_its_own_chain():
    """Two tenants, two chains: a row in one is invisible to the other's verification.

    The rows are committed because each chain is verified on a session bound to its own tenant - a
    session can only see the tenant it is bound to, so an uncommitted row in another session would be
    indistinguishable from a missing one.
    """
    nile_id = await tenant_id_for("nile")
    other_id = await _a_tenant_other_than(nile_id)

    async with bound_session(nile_id) as session:
        await audit(session, tenant_id=nile_id, action="test.chain.nile", actor_label="pytest")
        await session.commit()
    async with bound_session(other_id) as session:
        await audit(session, tenant_id=other_id, action="test.chain.other", actor_label="pytest")
        await session.commit()

    async with bound_session(nile_id) as session:
        nile_result = await verify_chain(session, nile_id)
    async with bound_session(other_id) as session:
        other_result = await verify_chain(session, other_id)

    assert nile_result["ok"] is True and other_result["ok"] is True
    assert nile_result["checked"] >= 1 and other_result["checked"] >= 1
    assert nile_result["head"] != other_result["head"], "chains must not be shared across tenants"

    # The platform chain - rows with no tenant - is pinned rather than dropped. Platform-level rows are
    # insertable (policy `audit_platform_insert`) and the tenant policy then hides them from every
    # session, bound or not, because `tenant_id = NULLIF(current_setting('app.tenant_id', true), '')`
    # is never true for a NULL tenant_id. So the application role can write that chain and cannot read
    # it, and `verify_chain(session, None)` answers "ok, 0 rows". That count is asserted on purpose: a
    # policy change that makes platform rows verifiable has to turn this red rather than quietly
    # change what verification means.
    async with bound_session(nile_id) as session:
        # A platform row is writable from here: the guard ignores a NULL tenant_id and the
        # `audit_platform_insert` policy accepts it. Note that `audit()` cannot read the previous
        # platform row to link to (the policy hides it), so each such row starts from GENESIS - which
        # is the same consequence from the write side.
        await audit(session, tenant_id=None, action="test.chain.platform", actor_label="pytest")
        await session.commit()
    async with bound_session(nile_id) as session:
        platform = await verify_chain(session, None)
    assert platform["ok"] is True
    if _append_only_trigger(session):
        assert platform["checked"] == 0, (
            "the prepared PostgreSQL shape cannot see platform-level audit rows; if this is no longer "
            "true the policies changed and the platform chain became verifiable"
        )
    else:
        # No policies on the SQLite fallback: the platform rows the demo seed writes are readable there
        # and the chain verifies over them. That difference is what is being pinned, not a weaker claim.
        assert platform["checked"] >= 1


async def test_the_api_exposes_verification(client, admin):
    response = await client.get("/api/v1/audit/verify", headers=admin["headers"])
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True
    assert body["checked"] >= 1
    assert len(body["head"]) == 64


async def test_a_tampered_row_cannot_be_reported_through_the_api_because_it_cannot_be_tampered(
        client, admin):
    """The API path, end to end: a committed row, an attempt to change it, then the verification.

    On PostgreSQL the attempt is refused and the API therefore reports an intact chain - the tampered
    state the original test produced does not exist there. On SQLite the row does change and the API
    reports the break, which is the behaviour the endpoint needs when the storage cannot refuse.
    """
    tenant_id = await tenant_id_for("nile")
    async with bound_session(tenant_id) as session:
        row = await audit(session, tenant_id=tenant_id, action="test.chain.api", actor_label="pytest",
                          after={"value": "before"})
        await session.commit()
        row_id = row.id

    tamper = text("UPDATE audit_log SET after = :after WHERE id = :id")
    params = {"after": '{"value": "after"}', "id": row_id}
    async with bound_session(tenant_id) as session:
        if _append_only_trigger(session):
            await _refused(session, tamper, params)
            body = (await client.get("/api/v1/audit/verify", headers=admin["headers"])).json()
            assert body["ok"] is True, "the row could not be altered, so the chain is intact"
        else:
            await session.execute(tamper, params)
            await session.commit()
            body = (await client.get("/api/v1/audit/verify", headers=admin["headers"])).json()
            assert body["ok"] is False
            assert body["broken_at"] == row_id
