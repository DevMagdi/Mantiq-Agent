"""Operator CLI contract (Section 15): every command must work against a real database.

Two properties of the CLI shape the tests on PostgreSQL. A command runs its coroutine on an event loop
of its own (`_run` in app/cli.py calls `asyncio.run`), and an asyncpg connection belongs to the loop
that opened it, so the pool is emptied at every loop boundary - the same rule the RLS job states with
one loop per session. And the commands that write inside a tenant (`create-user`, `seed-demo`) write on
a session the application opens, which under row-level security must be bound to the tenant it writes;
those are named in the report rather than asserted green here, because binding them is a change in
app/cli.py and not in this file.
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from app.cli import app
from app.core.config import settings
from app.db.session import engine

runner = CliRunner()


def _drop_pool() -> None:
    """Forget the connections an earlier event loop left checked in.

    `close=False` because a connection can only be closed on the loop that opened it, and that loop
    has already returned by the time a command has finished. Without this the second command in a test
    checks a dead connection out of the pool and dies with "attached to a different loop" - invisible
    on the SQLite fallback, which is why the suite only ever passed there.
    """
    asyncio.run(engine.dispose(close=False))


def _invoke(*args: str):
    """Run one CLI command, then drop the connections its own loop left behind."""
    result = runner.invoke(app, list(args))
    _drop_pool()
    return result


@pytest.fixture(autouse=True)
def _no_connection_outlives_its_loop():
    _drop_pool()
    yield
    _drop_pool()


def _json(output: str) -> dict:
    return json.loads(output)


def _in_its_own_loop(coro):
    """Read back what a command wrote, on a loop of its own, the way the command itself ran."""
    async def _wrapped():
        await engine.dispose(close=False)
        try:
            return await coro
        finally:
            await engine.dispose()

    return asyncio.run(_wrapped())


async def _seed_notification(slug: str, *, days: int) -> str:
    """One notification for `slug`, dated `days` ago so the retention window decides its fate."""
    from datetime import UTC, datetime, timedelta

    from tenant_db import bound_session, tenant_id_for

    from app.db.models.entities import Notification

    tenant_id = await tenant_id_for(slug)
    async with bound_session(tenant_id) as session:
        row = Notification(tenant_id=tenant_id, kind="retention-probe", title="retention probe",
                           body="", created_at=datetime.now(UTC) - timedelta(days=days))
        session.add(row)
        await session.commit()
        return row.id


async def _notification_survives(notification_id: str, slug: str) -> bool:
    from sqlalchemy import select
    from tenant_db import bound_session, tenant_id_for

    from app.db.models.entities import Notification

    tenant_id = await tenant_id_for(slug)
    async with bound_session(tenant_id) as session:
        return (await session.execute(
            select(Notification.id).where(Notification.id == notification_id)
        )).scalar_one_or_none() is not None


async def _another_tenant_slug() -> str:
    """A tenant other than the demo one, read unbound: the tenant table is readable that way."""
    from sqlalchemy import select

    from app.db.models.entities import Tenant
    from app.db.session import SessionLocal

    async with SessionLocal() as session:
        slug = (await session.execute(
            select(Tenant.slug).where(Tenant.slug != "nile").order_by(Tenant.created_at)
        )).scalars().first()
    assert slug, "the demo bootstrap creates a platform tenant as well"
    return slug


async def _count_for_tenant(model, slug: str, *conditions) -> int:
    """How many rows of `model` the tenant `slug` holds, read on a session bound to that tenant.

    An unbound read would return zero here and raise nothing, which is exactly the shape of "the
    command wrote nothing" - so the count has to come from a session the policies let see the rows.
    """
    from sqlalchemy import func, select
    from tenant_db import bound_session, tenant_id_for

    tenant_id = await tenant_id_for(slug)
    async with bound_session(tenant_id) as session:
        return int((await session.execute(
            select(func.count()).select_from(model).where(model.tenant_id == tenant_id, *conditions)
        )).scalar_one())


def test_doctor_reports_configuration():
    result = _invoke("doctor")
    assert result.exit_code == 0, result.output
    body = _json(result.output)
    assert body["app_env"] == "test"
    # The configured driver, not the one the suite used to run on: `doctor` is the go-live gate and it
    # has to report what this process resolved, which is PostgreSQL in the production shape.
    assert body["database"] == settings.database_url.split("://")[0]
    assert "llm_provider" in body


def test_bootstrap_is_idempotent():
    """Bootstrap creates the first tenant and its superadmin, so it runs as the owning role.

    In the prepared production shape this process is the least-privilege login role, and the command
    refuses it on purpose: under the policies the first tenant cannot be created there. The owner is a
    different connection, so the command has to run in a process of its own - and that is also how a
    deployment runs it (the compose `migrate` service, once, before the API starts).
    """
    owner = os.environ.get("OWNER_DATABASE_URL", "")
    if not owner:
        result = _invoke("bootstrap", "--demo")
        assert result.exit_code == 0, result.output
        body = _json(result.output)
        assert body.get("platform_tenant") or body.get("tenants")
        return
    completed = subprocess.run(
        [sys.executable, "-m", "app.cli", "bootstrap", "--demo"],
        env={**os.environ, "DATABASE_URL": owner},
        cwd=str(Path(__file__).resolve().parents[1]),
        capture_output=True, text=True, timeout=300, check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    body = _json(completed.stdout)
    assert body.get("platform_tenant") or body.get("tenants")


def test_create_tenant_and_user_then_reset_password():
    created = _invoke("create-tenant", "CLI Tenant", "cli-tenant", "--plan", "starter")
    assert created.exit_code == 0, created.output
    assert _json(created.output)["slug"] == "cli-tenant"

    user = _invoke("create-user", "cli-tenant", "ops@cli-tenant.example", "--role", "buyer")
    assert user.exit_code == 0, user.output
    payload = _json(user.output)
    assert payload["email"] == "ops@cli-tenant.example"
    assert payload["password"] not in {"", "(set)"}

    weak = _invoke("create-user", "cli-tenant", "weak@cli-tenant.example", "--password", "password")
    assert weak.exit_code != 0

    unknown = _invoke("create-user", "does-not-exist", "x@y.example")
    assert unknown.exit_code != 0

    reset = _invoke("reset-password", "cli-tenant", "ops@cli-tenant.example")
    assert reset.exit_code == 0, reset.output
    assert _json(reset.output)["password"]

    missing = _invoke("reset-password", "cli-tenant", "ghost@cli-tenant.example")
    assert missing.exit_code != 0


def test_seed_demo_and_fx_refresh_and_purge():
    seeded = _invoke("seed-demo", "--slug", "nile")
    assert seeded.exit_code == 0, seeded.output
    assert _json(seeded.output)

    fx = _invoke("fx-refresh")
    assert fx.exit_code == 0, fx.output
    rates = _json(fx.output)
    assert "USD/EGP" in rates and float(rates["USD/EGP"]) > 0

    purged = _invoke("purge")
    assert purged.exit_code == 0, purged.output
    assert "nile" in _json(purged.output)


def test_create_tenant_writes_its_reference_data_inside_the_new_tenant():
    """The categories, templates and approval chain of a new tenant land in that tenant.

    `create-tenant` opens its own session, so under row-level security the tenant-scoped writes it
    makes after the tenant row exists are refused unless the session is bound to it. Asserting the
    rows exist is the half that a bare `exit_code == 0` cannot see.
    """
    from app.db.models.entities import ApprovalChain, Category

    created = _invoke("create-tenant", "Bound Tenant", "bound-tenant")
    assert created.exit_code == 0, created.output
    assert _json(created.output)["slug"] == "bound-tenant"
    assert _in_its_own_loop(_count_for_tenant(Category, "bound-tenant")) > 0
    assert _in_its_own_loop(_count_for_tenant(ApprovalChain, "bound-tenant")) > 0


def test_fx_refresh_writes_a_rate_row_per_tenant():
    """The FX cache is per tenant, written on a session bound to that tenant - the task's rule.

    An fx_rate row carries a tenant: written from an unbound session it is refused, and a row with no
    tenant at all is not the application role's to write.
    """
    from app.db.models.entities import FxRate

    refreshed = _invoke("fx-refresh")
    assert refreshed.exit_code == 0, refreshed.output
    assert "USD/EGP" in _json(refreshed.output)
    assert _in_its_own_loop(_count_for_tenant(FxRate, "nile", FxRate.base == "USD",
                                              FxRate.quote == "EGP")) > 0


def test_purge_deletes_expired_rows_inside_each_tenant_and_nowhere_else():
    """The retention purge deletes what aged out, in the tenant it aged out in.

    The assertion this replaces was `"nile" in output`, which the broken command satisfied while
    deleting nothing: `purge` looped the tenants on one unbound session, and under row-level security
    every delete matched no row and raised nothing, so the summary counted a purge per tenant and the
    rows stayed. So the rows are seeded first and their fate is asserted, in both directions - the
    expired row goes, and a fresh row in another tenant survives, which is what catches a purge that
    reaches across tenants.

    Read the coverage honestly: only the prepared PostgreSQL shape discriminates here. On the SQLite
    fallback an unbound session sees every row, so the pre-fix command deleted and counted correctly
    there and this test would have passed - a green SQLite run is not evidence for the purge fix. What
    it keeps on both backends is the per-tenant, no-over-deletion half.
    """
    expired = _in_its_own_loop(_seed_notification("nile", days=400))
    other_slug = _in_its_own_loop(_another_tenant_slug())
    fresh = _in_its_own_loop(_seed_notification(other_slug, days=1))

    purged = _invoke("purge")
    assert purged.exit_code == 0, purged.output
    body = _json(purged.output)
    assert body["nile"]["notifications_purged"] >= 1, "the expired row must be counted as purged"
    assert _in_its_own_loop(_notification_survives(expired, "nile")) is False
    assert _in_its_own_loop(_notification_survives(fresh, other_slug)) is True, (
        "a fresh row in another tenant must survive: the purge runs per tenant, not across them"
    )


def test_migrate_head_is_a_noop_when_current():
    result = _invoke("migrate")
    assert result.exit_code == 0
    assert "migrated to head" in result.output


def test_help_lists_every_documented_command():
    result = _invoke("--help")
    assert result.exit_code == 0
    for command in ("migrate", "bootstrap", "seed-demo", "create-tenant", "create-user",
                    "reset-password", "purge", "fx-refresh", "doctor"):
        assert command in result.output


def test_doctor_is_a_go_live_gate_and_never_prints_a_secret(monkeypatch):
    """`doctor` is the first command the runbook tells an operator to run: it must be real."""
    ok = _invoke("doctor")
    assert ok.exit_code == 0, ok.output
    body = _json(ok.output)
    assert body["database_check"]["connectivity"] == "ok"
    assert body["database_check"]["migration_head"]
    names = {row["name"] for row in body["providers"]}
    assert {"whatsapp", "sms", "telephony", "llm", "email"} <= names
    assert body["ws_fanout_enabled"] is True
    # A secret value must never appear in the report — only whether the variable is set.
    for secret in filter(None, [settings.secret_key, settings.llm_api_key,
                                settings.twilio_auth_token, settings.encryption_master_key]):
        assert secret not in ok.output

    monkeypatch.setattr(settings, "app_env", "production")
    blocked = _invoke("doctor")
    assert blocked.exit_code == 1, blocked.output
    assert _json(blocked.output)["critical_fakes"]


def test_doctor_reports_a_dead_database_instead_of_crashing(monkeypatch):
    """A report that dies with the database is useless exactly when it is needed most."""
    import app.cli as cli_module

    class BrokenSession:
        async def __aenter__(self):
            raise OSError("connection refused")

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr(cli_module, "SessionLocal", BrokenSession)
    result = _invoke("doctor")
    assert result.exit_code == 0, result.output
    assert _json(result.output)["database_check"]["connectivity"] == "failed: OSError"


def test_doctor_checks_postgres_extensions_only_when_the_url_is_postgres(monkeypatch):
    """The extension catalogue is a PostgreSQL question, asked on a postgres URL and never on SQLite.

    Proved on a recorded session rather than on whichever database this run happens to use: on the
    SQLite fallback the query would simply fail and the report would say so, which says nothing about
    whether `doctor` asked it - the branch is the subject here, not the server.
    """
    import app.cli as cli_module

    statements: list[str] = []

    class _Rows:
        def __init__(self, rows):  # noqa: ANN001 - a stand-in for a SQLAlchemy result
            self._rows = rows

        def scalars(self):  # noqa: ANN201
            return self

        def all(self):  # noqa: ANN201
            return list(self._rows)

        def scalar_one_or_none(self):  # noqa: ANN201
            return self._rows[0] if self._rows else None

    class RecordingSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def execute(self, statement, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003
            sql = str(statement)
            statements.append(sql)
            if "pg_extension" in sql:
                return _Rows(["citext", "pgcrypto", "pg_trgm", "vector"])
            if "alembic_version" in sql:
                return _Rows(["0033_auth_reads_integration_cfg"])
            return _Rows([])

    monkeypatch.setattr(cli_module, "SessionLocal", RecordingSession)

    monkeypatch.setattr(settings, "database_url",
                        "postgresql+asyncpg://procureai:change-me@db:5432/procureai")
    postgres = _json(_invoke("doctor").output)
    assert postgres["database"] == "postgresql+asyncpg"
    assert postgres["database_check"]["connectivity"] == "ok"
    assert postgres["database_check"]["extensions"] == ["citext", "pgcrypto", "pg_trgm", "vector"]
    assert any("pg_extension" in sql for sql in statements)

    statements.clear()
    monkeypatch.setattr(settings, "database_url", "sqlite+aiosqlite:///./dev.db")
    sqlite = _json(_invoke("doctor").output)
    assert sqlite["database"] == "sqlite+aiosqlite"
    assert sqlite["database_check"]["connectivity"] == "ok"
    assert "extensions" not in sqlite["database_check"]
    assert not any("pg_extension" in sql for sql in statements), "SQLite has no extension catalogue"


# ------------------------------------------------------------------ demo credentials are not a backdoor
def test_demo_data_is_refused_in_staging_and_production(monkeypatch):
    """`bootstrap --demo` and `seed-demo` exist for a laptop, not for a deployment."""
    for env in ("staging", "production"):
        monkeypatch.setattr(settings, "app_env", env)
        monkeypatch.setattr(settings, "allow_fake_providers", True)  # isolate the demo rule
        result = _invoke("seed-demo")
        assert result.exit_code == 1, result.output
        assert "demo" in result.output.lower()
        bootstrap = _invoke("bootstrap", "--demo")
        assert bootstrap.exit_code == 1, bootstrap.output
        # The platform bootstrap itself is still allowed.
        assert settings.demo_refusal(), env


def test_a_strict_deployment_refuses_to_start_on_the_public_demo_password(monkeypatch):
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "allow_fake_providers", True)
    monkeypatch.setattr(settings, "bootstrap_demo_password", "Demo!Pilot2026")
    with pytest.raises(RuntimeError) as exc:
        settings.assert_demo_credentials_are_safe()
    assert "demo" in str(exc.value).lower()

    monkeypatch.setattr(settings, "bootstrap_demo_password", "K9!vQ2#pLm7$Rt4z")
    settings.assert_demo_credentials_are_safe()  # a real password passes


def test_dev_keeps_the_demo_flow_untouched(monkeypatch):
    monkeypatch.setattr(settings, "app_env", "dev")
    monkeypatch.setattr(settings, "bootstrap_demo_password", "Demo!Pilot2026")
    assert settings.demo_refusal() == ""
    settings.assert_demo_credentials_are_safe()
