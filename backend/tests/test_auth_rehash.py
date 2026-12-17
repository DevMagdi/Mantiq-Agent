"""A successful sign-in upgrades a stale password hash, and nothing else does.

`needs_rehash` existed in app/core/security.py and nothing called it, so a hash made with older
Argon2 parameters stayed in the database for the life of the account: verification kept working, so
nothing ever noticed.

The rule these tests pin: only a *successful* verification may rewrite the stored hash. A failed
sign-in must leave it exactly as it was, or a wrong password becomes a write primitive.
"""
from __future__ import annotations

import pytest
from argon2 import PasswordHasher
from sqlalchemy import select
from tenant_db import bound_session

from app.core.security import needs_rehash, verify_password
from app.db.models.entities import Tenant, User
from app.services import auth

# One cost notch below whatever the app is configured with (conftest lowers it for speed), so the
# stored hash is valid but stale.
STALE_HASHER = PasswordHasher(time_cost=1, memory_cost=4096, parallelism=4)


async def _user(session) -> User:
    tenant = (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()
    return (await session.execute(
        select(User).where(User.tenant_id == tenant.id, User.email == "buyer@nile.example.com")
    )).scalar_one()


async def test_a_sign_in_upgrades_a_stale_hash(monkeypatch):
    from tests.conftest import DEMO_PASSWORD

    async with bound_session(slug="nile") as session:
        user = await _user(session)
        original = user.hashed_password
        stale = STALE_HASHER.hash(DEMO_PASSWORD)
        assert needs_rehash(stale), "the fixture hash must be stale for this test to mean anything"
        user.hashed_password = stale
        await session.flush()

        await auth.login(session, email=user.email, password=DEMO_PASSWORD)
        await session.flush()

        upgraded = user.hashed_password
        assert upgraded != stale, "a stale hash must be replaced on a successful sign-in"
        assert not needs_rehash(upgraded), "the replacement must use the app's current parameters"
        assert verify_password(DEMO_PASSWORD, upgraded)

        user.hashed_password = original
        await session.rollback()


async def test_a_current_hash_is_left_alone():
    from tests.conftest import DEMO_PASSWORD

    async with bound_session(slug="nile") as session:
        user = await _user(session)
        original = user.hashed_password
        assert not needs_rehash(original), "the seeded hash already uses the current parameters"

        await auth.login(session, email=user.email, password=DEMO_PASSWORD)
        await session.flush()

        assert user.hashed_password == original
        await session.rollback()


async def test_a_failed_sign_in_never_rewrites_the_hash():
    async with bound_session(slug="nile") as session:
        user = await _user(session)
        original = user.hashed_password
        user.hashed_password = STALE_HASHER.hash("the-real-password")
        stale = user.hashed_password
        await session.flush()

        with pytest.raises(auth.Unauthorized):
            await auth.login(session, email=user.email, password="wrong-password")

        assert user.hashed_password == stale, "a rejected password must not touch the stored hash"

        user.hashed_password = original
        await session.rollback()
