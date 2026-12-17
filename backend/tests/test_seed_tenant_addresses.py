"""Seeded demo users belong to the tenant they were seeded into.

The addresses used to be hardcoded to `@nile.example.com`, so a second seeded tenant handed out the
same manager, buyer and requester addresses as the first. Sign-in resolves a person by email, which
makes two tenants sharing an address ambiguous about which tenant somebody lands in - a multi-tenant
defect a customer would find, not a test. The domain now comes from the tenant slug, and nile keeps
exactly the addresses it always had.
"""
from __future__ import annotations

from sqlalchemy import select

from app.db.models.entities import Tenant, User
from app.services.seed import seed_demo


async def _emails_for(slug: str) -> set[str]:
    from app.db.session import SessionLocal

    async with SessionLocal() as session:
        tenant = (await session.execute(select(Tenant).where(Tenant.slug == slug))).scalar_one_or_none()
        if tenant is None:
            # The same row `create-tenant` makes: a tenant with its defaults and nothing else.
            tenant = Tenant(name=f"Seed {slug}", slug=slug, plan_code="growth", status="active",
                            currency="EGP", timezone="Africa/Cairo", settings={})
            session.add(tenant)
            await session.flush()
        if not (tenant.settings or {}).get("demo_seeded"):
            await seed_demo(session, tenant)
            tenant.settings = {**(tenant.settings or {}), "demo_seeded": True}
            await session.commit()
        users = (await session.execute(select(User).where(User.tenant_id == tenant.id))).scalars().all()
        return {user.email for user in users}


async def test_demo_addresses_come_from_the_tenant_slug() -> None:
    emails = await _emails_for("nile")
    # The original addresses are unchanged: every doc, runbook and script that names them still works.
    assert "manager@nile.example.com" in emails
    assert "requester@nile.example.com" in emails


async def test_a_second_tenant_gets_its_own_addresses() -> None:
    emails = await _emails_for("isolation-co")
    assert emails, "the second tenant was seeded with no users at all"
    # The seeded roles live on the tenant's own domain. (The tenant may hold other users created by
    # other fixtures, so this checks the demo mailboxes rather than every address in the tenant.)
    demo_mailboxes = {"manager", "buyer", "requester", "finance", "storekeeper", "controller", "auditor"}
    assert {f"{box}@isolation-co.example.com" for box in demo_mailboxes} <= emails, emails
    # The point of the change: no address is shared between the two tenants.
    assert not (emails & await _emails_for("nile"))
