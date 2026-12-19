"""Test harness: isolated SQLite database, real migrations, seeded tenant, ASGI client.

The whole suite exercises the real application object: real routers, real services, real policy
engine. Only the outbound adapters are the built-in deterministic fakes (see app/adapters).
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import uuid
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="procureai-tests-"))

#: Set by the RLS job: the database is already migrated and seeded by its owner, and this process
#: runs as the least-privilege login role so the policies actually apply. Everything else runs on the
#: SQLite fallback, which has no row-level security at all.
_PREPARED_POSTGRES = os.environ.get("TEST_DATABASE_PREPARED") == "1"
if _PREPARED_POSTGRES and not os.environ.get("DATABASE_URL", "").startswith("postgresql"):
    raise RuntimeError(
        "TEST_DATABASE_PREPARED=1 requires DATABASE_URL to point at the prepared PostgreSQL database"
    )

#: SQLite is still a supported backend for this suite - three branches are landing on it - but it has
#: no row-level security, so a run on it proves nothing about tenant isolation and a fixture that
#: writes unbound passes there and fails in a deployment. It therefore has to be asked for by name:
#: either point the suite at the prepared PostgreSQL (the production shape) or say, in the
#: environment, that this run is deliberately the fallback.
_ALLOW_SQLITE = os.environ.get("PROCUREAI_TESTS_ALLOW_SQLITE") == "1"
if not _PREPARED_POSTGRES and not _ALLOW_SQLITE:
    raise RuntimeError(
        "This suite refuses to guess which database to run against, because the two shapes mean "
        "different things and one of them cannot see tenant-isolation bugs at all.\n"
        "  production shape (row-level security in force): set DATABASE_URL to the prepared "
        "PostgreSQL and TEST_DATABASE_PREPARED=1, as ci.yml job `postgres-suite` does.\n"
        "  SQLite fallback (no policies, for the dialect and unit work): set "
        "PROCUREAI_TESTS_ALLOW_SQLITE=1 on purpose."
    )

os.environ.update({
    "APP_ENV": "test",
    # The suite runs on the SQLite fallback: it is the only server-less backend available in CI.
    # PostgreSQL-specific guarantees (RLS, pg_trgm, pgvector) are covered by the `postgres` job in
    # .github/workflows/ci.yml, which runs the same migrations against a real PostgreSQL 16, and by
    # the `rls` job, which runs these tests as the least-privilege login role.
    **({} if _PREPARED_POSTGRES else {
        "DATABASE_URL": f"sqlite+aiosqlite:///{_TMP / 'test.db'}",
        "ALLOW_SQLITE_FALLBACK": "true",
    }),
    "DEMO_SEED_ON_START": "false",
    "LLM_PROVIDER": "fake",
    "ALLOW_FAKE_SEARCH": "true",
    "ALLOW_FAKE_OCR": "true",
    "ALLOW_FAKE_STT": "true",
    "SECRET_KEY": "test-secret-key-not-for-production-0123456789abcdef",
    "BOOTSTRAP_ON_START": "false",
    "RATE_LIMIT_ENABLED": "false",
    # Argon2 at full cost dominates the suite wall clock (every role fixture signs in). The
    # production defaults stay 3/65536/4 and are asserted in tests/test_password_hashing.py.
    "ARGON2_TIME_COST": "1",
    "ARGON2_MEMORY_COST": "8192",
    # Accounting is off by default for a pilot deployment, and the suite keeps the *default* app with
    # the module switched on so the phase-2 behaviour stays covered. The tests that prove the hidden
    # mode build their own app with `create_app(accounting_enabled=False)` and flip this setting too.
    "ACCOUNTING_ENABLED": "true",
    # The pilot ships the AI-voice surfaces off (they play a scripted transcript, there is no live
    # audio). The suite turns them on so the phase-3 voice coverage keeps running; the *default* is
    # asserted separately in tests/test_api_feature_flags.py.
    "VOICE_AI_ENABLED": "true",
    "VOICE_ASSISTANT_ENABLED": "true",
    "PUBLIC_BASE_URL": "http://testserver",
    # The suite must not depend on when it runs: the contact-hours rule has its own
    # explicit-clock tests (tests/test_policy_engine.py, tests/test_services_negotiation.py).
    # 0..24 = the whole day: 24 is end-of-day, so the suite is timezone-proof (Cairo is UTC+2/+3;
    # an end of 23 still excluded 23:00–24:00 local and failed the nightly CI run).
    "CONTACT_HOURS_START": "0",
    "CONTACT_HOURS_END": "24",
})

import httpx  # noqa: E402
import pytest  # noqa: E402
import pytest_asyncio  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.core.security import hash_password  # noqa: E402
from app.db.models.entities import Tenant, User  # noqa: E402
from app.db.session import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402
from app.services.bootstrap import bootstrap  # noqa: E402
from app.services.migrations import upgrade_sync  # noqa: E402
from app.services.seed import seed_demo  # noqa: E402

# The tenant-bound session helper the whole suite now goes through. Imported from the tests directory
# so it resolves whether the run starts at `backend/` or at the repository root.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import tenant_db  # noqa: E402

# A tenant-scoped write on an unbound session is refused by the policies, which is loud; the read that
# returns nothing is not, and that silence is what kept a hundred fixtures green on SQLite. The guard
# makes the write fail in the test that caused it, in the prepared shape only.
tenant_db.install_unbound_write_guard()

DEMO_PASSWORD = "Demo!Pilot2026"


def pytest_configure(config):  # noqa: D103
    config.addinivalue_line("markers", "slow: long running integration scenarios")


async def _prepare_database() -> None:
    upgrade_sync()
    async with SessionLocal() as session:
        await bootstrap(session, force=False, demo=True)
        await session.commit()


@pytest.fixture(scope="session", autouse=True)
def prepared_database(request):
    # The RLS job prepares the database as its owner and then runs the suite as the least-privilege
    # login role. That role cannot run DDL, and it cannot seed a tenant-scoped table with no tenant
    # bound (every one of them carries a WITH CHECK clause), so the job does the preparation first
    # and says so here. The check below is deliberately fatal: a suite that ran against an
    # unprepared database would look green and prove nothing, which is exactly how the RLS gap
    # stayed invisible.
    if os.environ.get("TEST_DATABASE_PREPARED") == "1":
        # An asyncpg connection belongs to the event loop that opened it, and pytest-asyncio's
        # default is one loop per test: the second test would check out a connection bound to the
        # first test's closed loop and die with "attached to a different loop". The SQLite fallback
        # never shows this, so the RLS run has to ask for one loop for the whole session.
        scopes = (request.config.getini("asyncio_default_test_loop_scope"),
                  request.config.getini("asyncio_default_fixture_loop_scope"))
        if scopes != ("session", "session"):
            raise RuntimeError(
                "TEST_DATABASE_PREPARED=1 needs one event loop for the whole run, fixtures included: "
                "pass `-o asyncio_default_test_loop_scope=session "
                "-o asyncio_default_fixture_loop_scope=session` (the rls CI job does)"
            )
        asyncio.run(_assert_database_is_prepared())
        return True
    upgrade_sync()
    asyncio.run(_bootstrap_and_seed())
    return True


async def _assert_database_is_prepared() -> None:
    # A throwaway engine on purpose: this runs under its own `asyncio.run` loop, and a pooled
    # asyncpg connection belongs to the loop that opened it. Leaving one behind in the shared pool
    # breaks the first test that runs.
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    probe = create_async_engine(settings.database_url)
    try:
        async with probe.connect() as connection:
            try:
                tenants = (await connection.execute(text("SELECT count(*) FROM tenant"))).scalar_one()
            except Exception as exc:  # noqa: BLE001 - any failure here means "not prepared"
                raise RuntimeError(
                    "TEST_DATABASE_PREPARED=1 but the database is not migrated and seeded; the job "
                    "that sets it must run `alembic upgrade head` and the demo seed as the owner"
                ) from exc
            if not tenants:
                raise RuntimeError("TEST_DATABASE_PREPARED=1 but the database holds no tenant")
            # A URL that merely starts with "postgresql" proves nothing: the owner connection (and
            # any superuser or BYPASSRLS role) is exempt from every policy, so the whole suite would
            # pass on it while proving nothing about tenant isolation. Assert the property that makes
            # the run meaningful, the way test_unauthenticated_paths_bind_their_tenant.py does.
            user, bypass, superuser, owner = (await connection.execute(text(
                "SELECT current_user, "
                "(SELECT rolbypassrls FROM pg_roles WHERE rolname = current_user), "
                "(SELECT rolsuper FROM pg_roles WHERE rolname = current_user), "
                "(SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = current_database())"
            ))).one()
            if bypass or superuser or user == owner:
                raise RuntimeError(
                    f"TEST_DATABASE_PREPARED=1 but the suite is connected as {user!r}, which is "
                    f"exempt from row-level security (database owner={owner!r}, bypassrls={bypass}, "
                    f"superuser={superuser}). Every policy would be skipped and a green run would "
                    f"prove nothing; point DATABASE_URL at the least-privilege login role "
                    f"(procureai_login) instead."
                )
    finally:
        await probe.dispose()




async def _bootstrap_and_seed() -> None:
    async with SessionLocal() as session:
        result = await bootstrap(session, force=False, demo=True)
        await session.commit()
        if not result.get("demo_seeded"):
            tenants = (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalars().all()
            for tenant in tenants:
                await seed_demo(session, tenant, demo_password=DEMO_PASSWORD)
            await session.commit()


@pytest_asyncio.fixture
async def client() -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
        yield ac


@pytest_asyncio.fixture
async def db():
    """A session bound to the demo tenant (nile).

    The shape most read-backs want: the services wrote through the API, and the assertion needs to see
    the rows. A session opened with a bare ``SessionLocal()`` would return nothing here and raise
    nothing, which reads exactly like "the service wrote nothing".
    """
    async with tenant_db.bound_session(slug=tenant_db.DEMO_TENANT_SLUG) as session:
        yield session


@pytest_asyncio.fixture
async def operator_db():
    """A session on the operator connection: the audit rows that belong to no tenant.

    Platform rows carry `tenant_id IS NULL`. The application role can write them and, by design,
    cannot read them back; migration 0036 gives `procureai_operator` a SELECT policy on exactly those
    rows, and a deployment connects as a login role that inherits it (`OPERATOR_DATABASE_URL`).

    In the prepared production shape a missing setting is an error rather than a skip: a skipped
    isolation check reads like a green one at the bottom of a log, which is the failure mode this
    suite exists to remove. On the SQLite fallback there are no roles to connect as, so it skips.
    """
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

    if not _PREPARED_POSTGRES:
        pytest.skip("the operator connection exists only in the prepared production shape")
    if not settings.operator_database_url:
        raise RuntimeError(
            "OPERATOR_DATABASE_URL is required when TEST_DATABASE_PREPARED=1: the operator policy on "
            "audit_log (migration 0036) is granted to procureai_operator, and this fixture connects as "
            "a login role that inherits it (deploy/initdb creates procureai_ops for that)"
        )
    engine = create_async_engine(settings.operator_database_url)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            yield session
    finally:
        await engine.dispose()


async def _login(client: httpx.AsyncClient, email: str, password: str = DEMO_PASSWORD) -> dict:
    resp = await client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert resp.status_code == 200, resp.text
    return resp.json()


@pytest_asyncio.fixture
async def mfa_user(client) -> dict:
    """A throwaway user for the tests that turn multi-factor auth on, then off again.

    Those tests used the shared demo buyer, and enabling MFA on it changes what sign-in answers for
    that account: the login endpoint replies with a challenge and no ``access_token``, so every later
    fixture that signs in as the buyer dies with ``KeyError: 'access_token'``. One failing assertion
    before the restore step cascaded into 28 failed tests in a single run. A user that no other test
    signs in as cannot leak that state at all - which a ``try/finally`` would not fix either, because
    a killed process never reaches the ``finally`` block.

    The user is deleted afterwards, so a run leaves nothing behind for the next one.
    """
    email = f"mfa-{unique('user')}@nile.example.com"
    password = "Str0ng!Pass2026"
    tenant_id = await tenant_db.tenant_id_for()
    async with tenant_db.bound_session(tenant_id) as session:
        user = User(tenant_id=tenant_id, email=email, full_name="MFA Cycle", primary_role="buyer",
                    roles=["buyer"], is_superadmin=False, is_active=True,
                    hashed_password=hash_password(password))
        session.add(user)
        await session.commit()
        user_id = user.id
    try:
        data = await _login(client, email, password)
        yield {"token": data["access_token"], "user": data["user"], "email": email,
               "password": password, "id": user_id,
               "headers": {"authorization": f"Bearer {data['access_token']}"}}
    finally:
        async with tenant_db.bound_session(tenant_id) as session:
            row = (await session.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
            if row is not None:
                await session.delete(row)
                await session.commit()


@pytest_asyncio.fixture
async def admin(client) -> dict:
    data = await _login(client, "admin@pilot.procureai")
    return {"token": data["access_token"], "user": data["user"],
            "headers": {"authorization": f"Bearer {data['access_token']}"}}


@pytest_asyncio.fixture
async def manager(client) -> dict:
    data = await _login(client, "manager@nile.example.com")
    return {"token": data["access_token"], "user": data["user"],
            "headers": {"authorization": f"Bearer {data['access_token']}"}}


@pytest_asyncio.fixture
async def buyer(client) -> dict:
    data = await _login(client, "buyer@nile.example.com")
    return {"token": data["access_token"], "user": data["user"],
            "headers": {"authorization": f"Bearer {data['access_token']}"}}


@pytest_asyncio.fixture
async def requester(client) -> dict:
    data = await _login(client, "requester@nile.example.com")
    return {"token": data["access_token"], "user": data["user"],
            "headers": {"authorization": f"Bearer {data['access_token']}"}}


@pytest_asyncio.fixture
async def finance(client) -> dict:
    data = await _login(client, "finance@nile.example.com")
    return {"token": data["access_token"], "user": data["user"],
            "headers": {"authorization": f"Bearer {data['access_token']}"}}


@pytest_asyncio.fixture
async def warehouse(client) -> dict:
    data = await _login(client, "storekeeper@nile.example.com")
    return {"token": data["access_token"], "user": data["user"],
            "headers": {"authorization": f"Bearer {data['access_token']}"}}


@pytest_asyncio.fixture
async def controller(client) -> dict:
    data = await _login(client, "controller@nile.example.com")
    return {"token": data["access_token"], "user": data["user"],
            "headers": {"authorization": f"Bearer {data['access_token']}"}}


@pytest_asyncio.fixture
async def auditor(client) -> dict:
    data = await _login(client, "auditor@nile.example.com")
    return {"token": data["access_token"], "user": data["user"],
            "headers": {"authorization": f"Bearer {data['access_token']}"}}


@pytest.fixture(scope="session")
def mail_sink():
    """One listening SMTP server for the whole run.

    The product's only email transport is SMTP, so a test that dispatches an RFQ hands the message to a
    real server and can assert on the bytes it received. A fake adapter is not a transport and the
    suite no longer pretends otherwise.
    """
    from smtp_sink import SmtpSink

    with SmtpSink() as server:
        yield server


@pytest_asyncio.fixture(autouse=True)
async def tenant_email_sender(mail_sink):
    """Give the demo tenant a real mailbox before every test.

    Without a sender every outbound message in the suite is `not_configured` — honest, but it would
    leave the sending path unexercised. With it, the dispatch flows prove delivery against a listening
    server. A test that needs the unconfigured state deletes the row itself (see
    `test_a_tenant_without_a_sender_cannot_send_and_the_reason_is_available`), and
    `_no_tenant_email_config_leaks` clears it again after each test.
    """
    from app.services import email_config

    async with tenant_db.bound_session(slug=tenant_db.DEMO_TENANT_SLUG) as session:
        tenant = (await session.execute(
            select(Tenant).where(Tenant.slug == tenant_db.DEMO_TENANT_SLUG))).scalar_one()
        await email_config.save(session, tenant, host=mail_sink.host, port=mail_sink.port,
                               from_address="buyer@nile.example.com", from_name="شركة النيل",
                               username="", secret="", use_tls=False)
        await session.commit()


@pytest_asyncio.fixture
async def second_tenant() -> Tenant:
    """A second tenant used by isolation tests."""
    async with SessionLocal() as session:
        tenant = (await session.execute(select(Tenant).where(Tenant.slug == "isolation-co"))).scalar_one_or_none()
        if tenant is None:
            tenant = Tenant(name="Isolation Co", slug="isolation-co", plan_code="growth", status="active",
                            currency="EGP", timezone="Africa/Cairo", settings={})
            session.add(tenant)
            await session.flush()
            # The user row is tenant-scoped: under row-level security an unbound session cannot insert
            # it, so the fixture binds the tenant it just created before writing anything into it.
            await tenant_db.bind(session, tenant.id)
            user = User(tenant_id=tenant.id, email="owner@isolation.example.com",
                        full_name="Isolation Owner", primary_role="admin", roles=["admin"],
                        is_superadmin=False, is_active=True, hashed_password="")
            session.add(user)
            await session.commit()
            from app.core.security import hash_password

            user.hashed_password = hash_password(DEMO_PASSWORD)
            await session.commit()
        return tenant


def unique(prefix: str = "t") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


@pytest_asyncio.fixture(autouse=True)
async def _no_tenant_email_config_leaks():
    """A test that configures a tenant's sender must not change what the next test sees.

    Several suites save a real sender to prove delivery; left behind, the next test's "no sender" case
    passes a configured tenant and fails on a different assertion. Nothing seeds an email config, so
    clearing the table after each test restores the state every test expects.

    This cleanup ran on one unbound session until the suite moved to the production shape, and there
    it deleted nothing at all: under the tenant policies an unbound DELETE matches no row and raises
    no error, so every one of these rows survived into the next test. It now visits each tenant on a
    session bound to that tenant, which is the only way the policies will let it delete anything.
    """
    yield
    from app.db.models.entities import OutboxEvent, TenantEmailConfig, User

    async with SessionLocal() as lookup:  # the tenant table is the one an unbound session may read
        tenant_ids = [row[0] for row in (await lookup.execute(select(Tenant.id))).all()]
    if not tenant_ids:
        return
    async with SessionLocal() as session:
        for tenant_id in tenant_ids:
            await tenant_db.bind(session, tenant_id)
            for row in (await session.execute(select(TenantEmailConfig))).scalars().all():
                await session.delete(row)
            # Queued notifications and edited preferences are the same hazard: a test that turns email
            # off or sets quiet hours would change what the next test sends.
            for row in (await session.execute(select(OutboxEvent))).scalars().all():
                await session.delete(row)
            for row in (await session.execute(select(User))).scalars().all():
                if row.notification_prefs:
                    row.notification_prefs = {}
            await session.commit()


async def rfq_fixture(client, buyer, requester, *, title: str = "Route fixture") -> tuple[str, str, str]:
    """An RFQ with one invited supplier, created through the real lifecycle but never dispatched.

    ``POST /rfqs`` writes the invitation; ``/dispatch`` sends a real message, and the demo suppliers have
    a daily cap. A test that only needs the RFQ rows must not spend that budget, or the flows that do
    send (test_api_flow, phase4) start failing on a cap they never touched.
    """
    from app.db.models.entities import RFQ, RFQSupplier

    pr = await client.post("/api/v1/intake/text", headers=requester["headers"], json={
        "text": "Need 10 t rebar 16mm, target 20500 EGP per ton.", "title": title,
    })
    assert pr.status_code in {200, 201}, pr.text
    pr_id = pr.json()["id"]
    detail = (await client.get(f"/api/v1/requests/{pr_id}", headers=requester["headers"])).json()
    for question in detail.get("clarifications", []):
        if question["status"] == "open":
            await client.post(f"/api/v1/requests/{pr_id}/clarifications/{question['id']}/answer",
                              headers=requester["headers"], json={"answer": "ASTM A615 grade 60"})
    submitted = await client.post(f"/api/v1/requests/{pr_id}/submit", headers=requester["headers"])
    assert submitted.status_code in {200, 201}, submitted.text
    # The supplier directory belongs to procurement: the buyer / requester deliberately has no
    # supplier:read, so the fixture asks as the manager rather than borrowing the buyer's token.
    manager = await _login(client, "manager@nile.example.com")
    manager_headers = {"authorization": f"Bearer {manager['access_token']}"}
    supplier = (await client.get("/api/v1/suppliers", headers=manager_headers,
                                 params={"page_size": 1})).json()["items"][0]
    # Sourcing is procurement's job: the buyer / requester raises the need and never creates the RFQ.
    created = await client.post("/api/v1/rfqs", headers=manager_headers, json={
        "pr_id": pr_id, "supplier_ids": [supplier["id"]], "deadline_days": 7, "title": title,
    })
    assert created.status_code in {200, 201}, created.text
    rfq_id = created.json()["id"]
    # The rows this writes belong to the requester's tenant: under the policies an unbound session
    # would match nothing here and the fixture would silently leave the RFQ in "draft".
    tenant_id = requester["user"]["tenant"]["id"]
    async with tenant_db.bound_session(tenant_id) as session:
        row = (await session.execute(select(RFQ).where(RFQ.id == rfq_id))).scalar_one()
        row.status = "sent"
        for invitation in (await session.execute(
                select(RFQSupplier).where(RFQSupplier.rfq_id == rfq_id))).scalars().all():
            invitation.status = "sent"
            invitation.sent_at = row.sent_at
        await session.commit()
    return rfq_id, supplier["id"], supplier["name"]
