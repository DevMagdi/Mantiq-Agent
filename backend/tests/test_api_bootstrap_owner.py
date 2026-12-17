"""Bootstrap is an owning-role job, and the documented install path has to say so.

Bootstrap creates the first tenant and its superadmin. `app_user` is tenant-scoped, so the policies
refuse that insert on `procureai_login`, the role the API runs as. The compose quick start
(`docker compose exec api procureai bootstrap --demo`) therefore failed on a fresh deployment, and so
did the API's own startup bootstrap, which swallowed the refusal into a log line nobody read.

What holds it now: the API detects that the connection cannot bootstrap, says so in one line and keeps
serving; the documented command runs in the owner-role `migrate` service; and this module runs that
same command as the owner, taking the command string from the docs so the two cannot drift apart.
"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from tenant_db import bound_session

from app.core.config import settings
from app.db.models.entities import User
from app.services.bootstrap import bootstrap_at_startup, bootstrap_owner_requirement

REPO = Path(__file__).resolve().parents[2]
COMPOSE = REPO / "deploy" / "docker-compose.yml"
README = REPO / "README.md"

#: The command the docs give, and the one the last test runs. Both halves read it from here, so a
#: docs edit that stops matching the CLI fails this module instead of a fresh deployment.
DOCUMENTED_BOOTSTRAP = "python -m app.cli bootstrap --demo"

#: The refusal only exists where row-level security is in force; on the SQLite fallback there are no
#: policies and a local database is its own owner, so those tests would be asserting nothing.
prepared_only = pytest.mark.skipif(
    os.environ.get("TEST_DATABASE_PREPARED") != "1",
    reason="bootstrap is refused by the tenant policies, which SQLite does not have",
)


@prepared_only
async def test_the_application_role_is_told_bootstrap_belongs_to_the_owner():
    async with bound_session(slug="nile") as session:
        reason = await bootstrap_owner_requirement(session)

    assert reason, "procureai_login cannot bootstrap and must be told why"
    assert "procureai_login" in reason
    assert "owning role" in reason
    assert DOCUMENTED_BOOTSTRAP in reason, "the line has to name a command that works"


@prepared_only
async def test_startup_under_the_application_role_logs_one_line_and_does_not_raise(caplog):
    caplog.set_level(logging.WARNING, logger="procureai.bootstrap")

    reason = await bootstrap_at_startup()  # exactly what the API lifespan calls

    assert reason and DOCUMENTED_BOOTSTRAP in reason
    lines = [record.getMessage() for record in caplog.records
             if record.name == "procureai.bootstrap" and "bootstrap" in record.getMessage()]
    assert len(lines) == 1, lines
    assert DOCUMENTED_BOOTSTRAP in lines[0]


def test_the_documented_install_path_bootstraps_through_the_owner_service():
    compose = COMPOSE.read_text()
    assert re.search(r"docker compose run --rm migrate " + re.escape(DOCUMENTED_BOOTSTRAP), compose), (
        "the compose quick start must run bootstrap in the migrate service, the only owner connection"
    )
    assert "docker compose exec api procureai bootstrap" not in compose, (
        "the API runs as the application role and cannot bootstrap"
    )
    assert DOCUMENTED_BOOTSTRAP in README.read_text()


@prepared_only
def test_the_generated_credentials_land_where_the_deployment_can_write(tmp_path, monkeypatch,
                                                                      caplog):
    """The file used to resolve to `/.dev-credentials` in the shipped image: `REPO_DIR` is `/` there,
    so bootstrap succeeded and then died with PermissionError at the root of the filesystem."""
    from app.services import bootstrap as bootstrap_module

    monkeypatch.setattr(settings, "dev_credentials_path", "")
    default = bootstrap_module.dev_credentials_path()
    assert default.parent == Path.cwd(), "the default must be the working directory, not the repo root"
    assert os.access(default.parent, os.W_OK), default

    target = tmp_path / ".dev-credentials"
    monkeypatch.setattr(settings, "dev_credentials_path", str(target))
    bootstrap_module._write_dev_credentials([("owner@example.com", "pw", "superadmin")])
    assert "superadmin: owner@example.com / pw" in target.read_text()

    caplog.set_level(logging.WARNING, logger="procureai.bootstrap")
    monkeypatch.setattr(settings, "dev_credentials_path", "/proc/not-writable/.dev-credentials")
    bootstrap_module._write_dev_credentials([("owner@example.com", "pw", "superadmin")])  # must not raise
    assert any("DEV_CREDENTIALS_PATH" in record.getMessage() for record in caplog.records)

#: This test runs the documented command in a process of its own, as the owner, so it needs a real
#: PostgreSQL owner DSN. The SQLite fallback job has none - it is the dialect job, with no database
#: service at all - and giving it one would mean running PostgreSQL there for a single test. It carries
#: the production-shape marker so that job deselects it and `postgres-suite` owns it, where the DSN is
#: set and the command has to work.
@pytest.mark.rls_shape
async def test_the_documented_command_bootstraps_as_the_owner():
    owner_url = os.environ.get("OWNER_DATABASE_URL", "")
    assert owner_url, "OWNER_DATABASE_URL is required: the documented command runs as the owner"
    env = {**os.environ, "DATABASE_URL": owner_url, "AUTH_DATABASE_URL": "",
           "APP_ENV": "test", "BOOTSTRAP_ON_START": "false",
           # Fixed so the run never writes generated credentials to .dev-credentials, and an existing
           # superadmin is left alone (ensure_user only sets a hash on an account that has none).
           "BOOTSTRAP_SUPERADMIN_PASSWORD": "Owner!Bootstrap2026",
           "BOOTSTRAP_ADMIN_PASSWORD": "Owner!Bootstrap2026"}
    command = [sys.executable, "-m", "app.cli", *DOCUMENTED_BOOTSTRAP.split()[3:]]

    completed = subprocess.run(command, cwd=str(REPO / "backend"), env=env,
                               capture_output=True, text=True, timeout=180)

    assert completed.returncode == 0, completed.stderr[-2000:]
    stdout = completed.stdout
    report = json.loads(stdout[stdout.index("{"): stdout.rindex("}") + 1])
    assert any(tenant["slug"] == "mantiq" for tenant in report["tenants"]), report

    engine = create_async_engine(owner_url)
    try:
        async with AsyncSession(engine) as session:
            superadmin = (await session.execute(select(User).where(
                User.email == settings.bootstrap_superadmin_email))).scalar_one_or_none()
            assert superadmin is not None and superadmin.is_superadmin
    finally:
        await engine.dispose()
