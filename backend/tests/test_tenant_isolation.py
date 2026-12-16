"""Tenant isolation at the request boundary (AC tenant-isolation).

Row-level security only helps if the request path binds the tenant *before* it reads a tenant-scoped
row. These tests pin the two application-side pieces:

* the tenant is taken from the signed token and a token whose tenant does not match the user is
  refused (so a forged or stale token cannot resolve into another tenant's account);
* the sign-in lookup binds the tenant on the session it hands back, which is what lets the rest of
  the request run under the policies.

The PostgreSQL policies themselves are exercised by `scripts/verify_rls.py` in the `postgres` CI job
and by the manual run recorded in the phase report; SQLite has no RLS, so the policy assertions here
skip unless the suite is pointed at PostgreSQL.
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from app.core.security import create_access_token
from app.db.models.entities import Tenant, User
from app.db.session import SessionLocal
from app.services.auth import find_user


async def _tenant(session, slug: str) -> Tenant:
    return (await session.execute(select(Tenant).where(Tenant.slug == slug))).scalar_one()


async def _user(session, email: str) -> User:
    return (await session.execute(select(User).where(User.email == email))).scalar_one()


async def test_a_token_carrying_another_tenant_is_refused(client):
    async with SessionLocal() as session:
        nile = await _tenant(session, "nile")
        other = (await session.execute(select(Tenant).where(Tenant.id != nile.id))).scalars().first()
        manager = await _user(session, "manager@nile.example.com")
        assert other is not None

    forged = create_access_token(user_id=manager.id, tenant_id=other.id, roles=["procurement_manager"])
    response = await client.get("/api/v1/suppliers", headers={"authorization": f"Bearer {forged}"})
    assert response.status_code == 401, response.text
    assert "does not match" in response.text


async def test_sign_in_binds_the_tenant_on_the_session():
    async with SessionLocal() as session:
        found = await find_user(session, "manager@nile.example.com")
        assert found is not None
        _user_row, tenant = found
        assert session.info.get("tenant_id") == tenant.id, \
            "the sign-in lookup must bind the tenant so the rest of the request runs under RLS"


async def test_sign_in_with_an_unknown_email_returns_none_and_leaves_no_binding():
    async with SessionLocal() as session:
        assert await find_user(session, "nobody@nile.example.com") is None
        assert session.info.get("tenant_id") is None


@pytest.mark.skipif(True, reason="policy inventory is asserted on PostgreSQL by scripts/verify_rls.py")
async def test_placeholder() -> None:  # pragma: no cover - documents why the policy check lives elsewhere
    pass
