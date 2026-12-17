"""The audit trail is tamper-evident (FR-AUTH-4, NFR-AI-2).

The chain is `sha256(prev_hash + canonical row payload)` per tenant. These tests write rows, verify the
chain, then alter and delete rows behind the application's back and require verification to fail and
to name the row that broke.
"""
from __future__ import annotations

from sqlalchemy import select, text

from app.services.audit import audit, verify_chain
from app.db.models.entities import AuditLog, Tenant
from app.db.session import SessionLocal


async def _tenant(session, slug: str = "nile") -> Tenant:
    return (await session.execute(select(Tenant).where(Tenant.slug == slug))).scalar_one()


async def test_new_rows_form_a_verifiable_chain():
    async with SessionLocal() as session:
        tenant = await _tenant(session)
        before = await verify_chain(session, tenant.id)
        assert before["ok"] is True

        first = await audit(session, tenant_id=tenant.id, action="test.chain.one", actor_label="pytest",
                            after={"step": 1})
        second = await audit(session, tenant_id=tenant.id, action="test.chain.two", actor_label="pytest",
                             after={"step": 2})
        assert first.prev_hash == before["head"]
        assert second.prev_hash == first.row_hash
        assert first.row_hash != second.row_hash

        after = await verify_chain(session, tenant.id)
        assert after["ok"] is True
        assert after["checked"] == before["checked"] + 2
        assert after["head"] == second.row_hash
        await session.rollback()


async def test_altering_a_row_breaks_the_chain_and_names_it():
    async with SessionLocal() as session:
        tenant = await _tenant(session)
        row = await audit(session, tenant_id=tenant.id, action="test.chain.tamper", actor_label="pytest",
                          after={"amount": "1000"})
        await audit(session, tenant_id=tenant.id, action="test.chain.after", actor_label="pytest")
        await session.flush()
        assert (await verify_chain(session, tenant.id))["ok"] is True

        # Behind the application's back: the same UPDATE an operator with SQL access could run.
        await session.execute(
            text("UPDATE audit_log SET after = :after WHERE id = :id"),
            {"after": '{"amount": "1"}', "id": row.id},
        )
        tenant_id = tenant.id
        session.expunge_all()  # re-read the rows: the tamper happened outside the ORM's identity map
        result = await verify_chain(session, tenant_id)
        assert result["ok"] is False
        assert result["broken_at"] == row.id
        assert result["reason"] in {"row_hash_mismatch", "prev_hash_mismatch"}
        await session.rollback()


async def test_deleting_a_row_breaks_the_chain():
    async with SessionLocal() as session:
        tenant = await _tenant(session)
        first = await audit(session, tenant_id=tenant.id, action="test.chain.keep", actor_label="pytest")
        middle = await audit(session, tenant_id=tenant.id, action="test.chain.middle", actor_label="pytest")
        await audit(session, tenant_id=tenant.id, action="test.chain.tail", actor_label="pytest")
        await session.flush()
        assert (await verify_chain(session, tenant.id))["ok"] is True

        await session.execute(text("DELETE FROM audit_log WHERE id = :id"), {"id": middle.id})
        tenant_id = tenant.id
        session.expunge_all()
        result = await verify_chain(session, tenant_id)
        assert result["ok"] is False
        assert result["reason"] == "prev_hash_mismatch", "the row after the deleted one no longer links"
        assert first.id != result["broken_at"]
        await session.rollback()


async def test_each_tenant_has_its_own_chain():
    async with SessionLocal() as session:
        nile = await _tenant(session)
        other = (await session.execute(
            select(Tenant).where(Tenant.slug != "nile")
        )).scalars().first()
        assert other is not None, "the demo bootstrap creates a platform tenant as well"

        await audit(session, tenant_id=nile.id, action="test.chain.nile", actor_label="pytest")
        await audit(session, tenant_id=other.id, action="test.chain.other", actor_label="pytest")
        await audit(session, tenant_id=None, action="test.chain.platform", actor_label="pytest")
        await session.flush()

        nile_result = await verify_chain(session, nile.id)
        other_result = await verify_chain(session, other.id)
        platform_result = await verify_chain(session, None)
        assert nile_result["ok"] is True and other_result["ok"] is True and platform_result["ok"] is True
        assert nile_result["head"] != other_result["head"], "chains must not be shared across tenants"
        assert platform_result["checked"] >= 1
        await session.rollback()


async def test_the_api_exposes_verification(client, admin):
    response = await client.get("/api/v1/audit/verify", headers=admin["headers"])
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True
    assert body["checked"] >= 1
    assert len(body["head"]) == 64


async def test_a_tampered_row_is_reported_through_the_api(client, admin):
    async with SessionLocal() as session:
        tenant = await _tenant(session)
        row = await audit(session, tenant_id=tenant.id, action="test.chain.api", actor_label="pytest",
                          after={"value": "before"})
        await session.commit()
    try:
        async with SessionLocal() as session:
            await session.execute(
                text("UPDATE audit_log SET after = :after WHERE id = :id"),
                {"after": '{"value": "after"}', "id": row.id},
            )
            await session.commit()
        response = await client.get("/api/v1/audit/verify", headers=admin["headers"])
        body = response.json()
        assert body["ok"] is False
        assert body["broken_at"] == row.id
    finally:
        async with SessionLocal() as session:
            stored = (await session.execute(select(AuditLog).where(AuditLog.id == row.id))).scalar_one_or_none()
            if stored is not None:
                await session.delete(stored)
                await session.commit()
