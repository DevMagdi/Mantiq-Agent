"""Trial F5: a tenant made before accounting was switched on had no chart of accounts, so every posting failed."""
from __future__ import annotations

from conftest import unique
from sqlalchemy import func, select

from app.db.models.entities import CostCenter, GLAccount, Tenant
from app.db.session import SessionLocal
from app.services.bootstrap import ensure_tenant, seed_accounting_defaults, seed_tenant_defaults


async def test_provisioning_gives_a_bare_tenant_a_working_chart_and_is_idempotent():
    async with SessionLocal() as session:
        tenant = await ensure_tenant(session, name="Bare Co", slug=unique("bare").lower().replace("_", "-"))
        await seed_tenant_defaults(session, tenant)
        # A tenant created while accounting was switched off: no chart, no cost centre.
        await session.execute(GLAccount.__table__.delete().where(GLAccount.tenant_id == tenant.id))
        await session.execute(CostCenter.__table__.delete().where(CostCenter.tenant_id == tenant.id))
        await session.commit()
        first = await seed_accounting_defaults(session, tenant)
        again = await seed_accounting_defaults(session, tenant)
        await session.commit()
        accounts = (await session.execute(select(func.count()).select_from(GLAccount)
                                          .where(GLAccount.tenant_id == tenant.id))).scalar_one()
        centre = (await session.execute(select(CostCenter).where(CostCenter.tenant_id == tenant.id,
                                                                 CostCenter.code == "CC-000"))).scalar_one()
        assert first["accounts"] >= 5 and first["cost_centers"] <= 1
        assert accounts >= 5 and centre.code == "CC-000"
        assert again == {"accounts": 0, "cost_centers": 0}, "a second run must create nothing"


async def test_the_provision_endpoint_backfills_one_tenant_and_audits_it(client, admin):
    async with SessionLocal() as session:
        tenant = (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()
        await session.execute(GLAccount.__table__.delete().where(GLAccount.code == "540100",
                                                                 GLAccount.tenant_id == tenant.id))
        await session.commit()
    first = await client.post("/api/v1/accounting/provision", headers=admin["headers"])
    assert first.status_code == 200, first.text
    assert first.json()["accounts"] == 1
    second = await client.post("/api/v1/accounting/provision", headers=admin["headers"])
    assert second.json() == {"accounts": 0, "cost_centers": 0}
    coverage = (await client.get("/api/v1/accounting/coverage", headers=admin["headers"])).json()
    assert coverage["ready"] is True
