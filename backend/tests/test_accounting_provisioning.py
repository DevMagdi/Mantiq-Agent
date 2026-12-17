"""Trial F5: a tenant made before accounting was switched on had no chart of accounts, so every posting failed."""
from __future__ import annotations

from conftest import unique
from sqlalchemy import func, select
from tenant_db import bound_session

from app.db.models.entities import CostCenter, GLAccount, Tenant
from app.services.bootstrap import seed_accounting_defaults, seed_tenant_defaults


async def test_provisioning_gives_a_bare_tenant_a_working_chart_and_is_idempotent():
    # A tenant row is the one write the policies refuse on a session bound to another tenant, so the
    # tenant is created first, unbound, and the session is bound to it for everything after.
    from tenant_db import create_tenant

    tenant = await create_tenant(unique("bare").lower().replace("_", "-"), name="Bare Co")
    async with bound_session(tenant.id) as session:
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
    async with bound_session(slug="nile") as session:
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
