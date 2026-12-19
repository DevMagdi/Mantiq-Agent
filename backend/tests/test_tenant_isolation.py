"""Tenant isolation at the request boundary (AC tenant-isolation).

Row-level security only helps if the request path binds the tenant *before* it reads a tenant-scoped
row. These tests pin the two application-side pieces:

* the tenant is taken from the signed token and a token whose tenant does not match the user is
  refused (so a forged or stale token cannot resolve into another tenant's account);
* the sign-in lookup binds the tenant on the session it hands back, which is what lets the rest of
  the request run under the policies.

These run twice. On the SQLite fallback there is no row-level security at all, so they only pin the
application side. The `rls` CI job migrates a real PostgreSQL, seeds it as the owner and then runs
this module and the sweep as `procureai_login` - the least-privilege role a deployment connects as -
with the policies in force, and fails rather than skips when it is not on that role. Those two
modules are the only part of the suite that runs against PostgreSQL; everything else is SQLite-only.
"""
from __future__ import annotations

from sqlalchemy import select
from tenant_db import bound_session, unbind

from app.core.security import create_access_token
from app.db.models.entities import Tenant, User
from app.db.session import SessionLocal
from app.services.auth import find_user


async def _tenant(session, slug: str) -> Tenant:
    return (await session.execute(select(Tenant).where(Tenant.slug == slug))).scalar_one()


async def _user(session, email: str) -> User:
    return (await session.execute(select(User).where(User.email == email))).scalar_one()


async def test_a_token_carrying_another_tenant_is_refused(client, manager):
    async with SessionLocal() as lookup:
        # The tenant table is the one an unbound session may read (bootstrap and the sign-in lookup
        # need exactly that), and this test needs a tenant other than the one it signs in as.
        nile = await _tenant(lookup, "nile")
        other = (await lookup.execute(select(Tenant).where(Tenant.id != nile.id))).scalars().first()
        assert other is not None
    # `app_user` is tenant-scoped: under row-level security it is invisible to an unbound session,
    # so the lookup binds nile first. That is the same step the request path performs.
    async with bound_session(nile.id) as session:
        manager = await _user(session, "manager@nile.example.com")

    forged = create_access_token(user_id=manager.id, tenant_id=other.id, roles=["procurement_manager"])
    response = await client.get("/api/v1/suppliers", headers={"authorization": f"Bearer {forged}"})
    assert response.status_code == 401, response.text
    # The refusal arrives one step earlier under row-level security: the token binds the other
    # tenant, so the user row is invisible and the request is refused as an unknown account before
    # the tenant-mismatch comparison can run. Both are a refusal; neither reads a row.
    assert "does not match" in response.text or "not active" in response.text, response.text


async def test_sign_in_binds_the_tenant_on_the_session():
    # A bare session on purpose, and with no statement run on it first: the sign-in lookup binds the
    # tenant through the session's own transaction, so a statement before it would open that
    # transaction and the binding would arrive too late to be applied.
    async with SessionLocal() as session:
        found = await find_user(session, "manager@nile.example.com")
        assert found is not None
        _user_row, tenant = found
        assert session.info.get("tenant_id") == tenant.id, \
            "the sign-in lookup must bind the tenant so the rest of the request runs under RLS"


async def test_sign_in_with_an_unknown_email_returns_none_and_leaves_no_binding():
    async with SessionLocal() as session:
        # Deliberately unbound: the second assertion is that a failed sign-in leaves no binding.
        await unbind(session, purpose="the assertion is that a failed sign-in binds nothing")
        assert await find_user(session, "nobody@nile.example.com") is None
        assert session.info.get("tenant_id") is None

