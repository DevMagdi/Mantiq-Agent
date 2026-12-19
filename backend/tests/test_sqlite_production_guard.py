"""A production configuration must never quietly run on SQLite.

SQLite has no row-level security, no pg_trgm and no pgvector: on it, tenant isolation is whatever the
queries happen to do. The suite runs on it deliberately (`PROCUREAI_TESTS_ALLOW_SQLITE=1`), and a
sandbox may opt in with `ALLOW_SQLITE_FALLBACK=true`, but a deployment that says `staging` or
`production` must stop at startup with a message that names the fix - not run degraded in silence.
"""
from __future__ import annotations

import pytest

from app.core.config import settings
from app.main import _assert_supported_database


@pytest.mark.parametrize("app_env", ["staging", "production"])
def test_a_deployment_refuses_sqlite_and_says_what_to_do(monkeypatch, app_env):
    monkeypatch.setattr(settings, "database_url", "sqlite+aiosqlite:///./would-be-production.db")
    monkeypatch.setattr(settings, "app_env", app_env)
    monkeypatch.setattr(settings, "allow_sqlite_fallback", False)
    with pytest.raises(RuntimeError) as excinfo:
        _assert_supported_database()
    message = str(excinfo.value)
    assert "SQLite is not a supported database" in message
    assert "postgresql+asyncpg" in message, "the error must name the connection string that works"
    assert "ALLOW_SQLITE_FALLBACK" in message, "and the escape hatch, so nobody hunts for it"


def test_a_sandbox_may_opt_in_explicitly(monkeypatch):
    """The escape hatch works, and it is the only way through: no raise when it is set."""
    monkeypatch.setattr(settings, "database_url", "sqlite+aiosqlite:///./sandbox.db")
    monkeypatch.setattr(settings, "app_env", "dev")
    monkeypatch.setattr(settings, "allow_sqlite_fallback", True)
    _assert_supported_database()  # no raise


def test_postgresql_is_never_questioned(monkeypatch):
    monkeypatch.setattr(settings, "database_url", "postgresql+asyncpg://u:p@h:5432/db")
    monkeypatch.setattr(settings, "app_env", "production")
    _assert_supported_database()  # no raise
