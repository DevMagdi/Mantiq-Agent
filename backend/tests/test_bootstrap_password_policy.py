"""The production bootstrap enforces the password policy instead of only documenting it.

`_validate_prod_password` existed in app/services/bootstrap.py and nothing called it, so a
production bootstrap would happily create the SuperAdmin - the account that can do everything -
with a password the API's own policy rejects on every other path.

These tests drive `bootstrap()` itself, so they prove the call is wired and not merely that the
helper works. The SuperAdmin creation is replaced by a sentinel that records it was reached, which
keeps the shared test database untouched: the refusal happens before any write, and the two paths
that get past it stop at the sentinel instead of committing a user.
"""
from __future__ import annotations

import pytest

from app.core.config import settings
from app.db.session import SessionLocal
from app.services import bootstrap as bootstrap_module
from app.services.bootstrap import bootstrap

STRONG_PASSWORD = "K9!vQ2#pLm7$Rt4zW"


class _ReachedUserCreation(Exception):
    """Raised by the stubbed ensure_user: proves bootstrap got past the policy gate."""


async def _bootstrap_with(monkeypatch, *, env: str, password: str) -> None:
    monkeypatch.setattr(settings, "app_env", env)
    monkeypatch.setattr(settings, "bootstrap_superadmin_email", "owner@mantiq.example.com")
    monkeypatch.setattr(settings, "bootstrap_superadmin_password", password)

    async def _sentinel(*_args, **_kwargs):
        raise _ReachedUserCreation

    monkeypatch.setattr(bootstrap_module, "ensure_user", _sentinel)
    async with SessionLocal() as session:
        try:
            await bootstrap(session, force=True, demo=False)
        finally:
            await session.rollback()


async def test_a_production_bootstrap_refuses_a_password_the_policy_rejects(monkeypatch):
    with pytest.raises(RuntimeError) as exc:
        await _bootstrap_with(monkeypatch, env="production", password="password123")
    message = str(exc.value)
    assert "Refusing to bootstrap in production" in message
    assert "BOOTSTRAP password does not satisfy policy" in message


async def test_a_production_bootstrap_reaches_user_creation_with_a_policy_password(monkeypatch):
    """The gate must refuse bad passwords, not every password."""
    with pytest.raises(_ReachedUserCreation):
        await _bootstrap_with(monkeypatch, env="production", password=STRONG_PASSWORD)


async def test_a_dev_bootstrap_keeps_its_old_behaviour(monkeypatch):
    """A laptop bootstrap still accepts a weak password; only production refuses."""
    with pytest.raises(_ReachedUserCreation):
        await _bootstrap_with(monkeypatch, env="dev", password="password123")
