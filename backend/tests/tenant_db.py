"""Tenant-bound database access for the test suite.

Why this module exists
----------------------
The suite runs in the production shape (see ``ci.yml``, job ``postgres-suite``): the process connects
as ``procureai_login``, the least-privilege role, and every tenant table carries a row-level-security
policy. On that connection a session with no tenant bound is not an error - it is a session that
silently sees nothing. A fixture that opens ``SessionLocal()`` and writes a row gets its insert
refused; a fixture that opens ``SessionLocal()`` and *reads* gets zero rows and no exception, which is
indistinguishable from "there is nothing there". That is how a hundred-odd fixtures stayed green on
SQLite and fell over the moment the policies applied.

So tests do not open ``SessionLocal`` directly any more. They open a session through this module,
which binds a tenant and proves the binding reached the database before yielding.

Interface
---------
::

    from tenant_db import bind, bound_session, db, tenant_id_for, unbind

    # a new session, bound to one tenant, from a test body or a helper function
    async with bound_session(tenant_id) as session:
        ...
    async with bound_session(slug="nile") as session:      # resolved by slug instead of id
        ...

    # a session that was handed to you (module-local helpers take one)
    async def _seed_supplier(session, tenant_id, ...):
        await bind(session, tenant_id)

    # deliberately unbound, for a test whose subject *is* the unbound behaviour
    async with bound_session(tenant_id) as session:
        await unbind(session, purpose="proving PostgreSQL refuses an unbound insert")

    # resolve an id once, pass it around; raises when the slug does not exist
    tenant_id = await tenant_id_for("nile")

    # fixture: a session bound to the demo tenant (nile)
    async def test_something(db):
        row = (await db.execute(select(Supplier))).scalars().first()

Every entry point raises :class:`TenantBindingError` rather than yielding an unbound session. A helper
that cannot work out which tenant it is for is a bug in the caller, and a loud one is cheaper than the
empty read it would otherwise produce.

What the guard does not cover
-----------------------------
Two gaps, written down rather than papered over. Both are visible in a run, neither is silent:

* It sees ORM flushes only. A Core statement - ``session.execute(insert(Model).values(...))`` or a raw
  ``DELETE FROM ...`` - never reaches ``before_flush``. An unbound Core INSERT is still refused by the
  policy, so it fails loudly; an unbound Core DELETE matches no rows and raises nothing, which is the
  one shape that can still lie. A test that needs Core SQL should open its session through
  :func:`bound_session` like everything else; the guard will not catch it if it does not.
* It deliberately ignores a row whose ``tenant_id`` is ``None``, because global rows (fx rates,
  reference data, and the platform chain in ``audit_log``) carry no tenant. A write path that passes
  ``tenant_id=None`` when it *does* know the tenant therefore slips past the guard - and that is not
  hypothetical: ``public_form_submit`` in app/api/v1/admin.py audits a public quote with
  ``tenant_id=None`` after the form lookup has bound the tenant, so the row lands on the platform
  chain. The harness cannot decide that case for the app; the write path has to pass the tenant it
  already has.

Isolation tests
---------------
``bound_session`` has no default tenant on purpose: binding a hardcoded tenant id on a test whose
point is cross-tenant isolation would make the test assert its own setup. Pass the id you actually
mean - the one the fixture created, or ``tenant_id_for("isolation-co")``. Switching tenants on one
session is supported and replaces the previous binding outright (see :func:`bind`).
"""
from __future__ import annotations

import os
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager

DEMO_TENANT_SLUG = "nile"
ISOLATION_TENANT_SLUG = "isolation-co"

#: Set by the guard tests; conftest installs the write guard at import time.
_GUARD_INSTALLED = False


class TenantBindingError(RuntimeError):
    """A session could not be bound to a tenant, so the caller must not proceed."""


class UnboundTenantWrite(TenantBindingError):
    """A tenant-scoped row was about to be written on a session with no tenant bound."""


def _prepared_shape() -> bool:
    """True when the suite runs against the prepared PostgreSQL database as the login role."""
    return os.environ.get("TEST_DATABASE_PREPARED") == "1"


def _is_sqlite() -> bool:
    from app.core.config import settings

    return settings.database_url.startswith("sqlite")


async def tenant_id_for(slug: str = DEMO_TENANT_SLUG) -> str:
    """The id of the tenant with this slug. Raises when there is no such tenant.

    The ``tenant`` table is the one table an unbound session may read (bootstrap and the sign-in
    lookup need exactly that), so this resolution works before any binding exists.
    """
    from sqlalchemy import select

    from app.db.models.entities import Tenant
    from app.db.session import SessionLocal

    if not slug:
        raise TenantBindingError("tenant_id_for() needs a slug; refusing to guess one")
    async with SessionLocal() as session:
        tenant_id = (
            await session.execute(select(Tenant.id).where(Tenant.slug == slug))
        ).scalar_one_or_none()
    if not tenant_id:
        raise TenantBindingError(
            f"no tenant with slug {slug!r}; the prepared database was seeded with nile and "
            f"isolation-co, so check the slug before the test writes anything"
        )
    return tenant_id


async def create_tenant(slug: str, *, name: str | None = None, **fields):
    """Create a tenant row - the one write that cannot happen on a bound session - and return it.

    The ``tenant`` policy reads ``id = current_setting('app.tenant_id') OR the setting is empty``: an
    unbound session may insert any tenant row, and a session bound to one tenant may only touch its
    own. A test that needs a second tenant therefore creates it here, unbound and on purpose, and
    binds to the id afterwards::

        tenant = await create_tenant("isolation-co", name="Isolation Co")
        async with bound_session(tenant.id) as session:
            ...

    Everything the caller passes in ``fields`` overrides the pilot defaults below.
    """
    from app.db.models.entities import Tenant
    from app.db.session import SessionLocal

    if not slug:
        raise TenantBindingError("create_tenant() needs a slug")
    values = {"plan_code": "growth", "status": "active", "currency": "EGP",
              "timezone": "Africa/Cairo", "settings": {}, "name": name or slug}
    values.update(fields)
    async with SessionLocal() as session:
        session.info["allow_unbound_write"] = "a tenant row cannot be created on a session bound to a tenant"
        tenant = Tenant(slug=slug, **values)
        session.add(tenant)
        await session.commit()
        return tenant


async def _assert_tenant_exists(tenant_id: str) -> None:
    from sqlalchemy import select

    from app.db.models.entities import Tenant
    from app.db.session import SessionLocal

    async with SessionLocal() as session:
        found = (
            await session.execute(select(Tenant.id).where(Tenant.id == tenant_id))
        ).scalar_one_or_none()
    if not found:
        raise TenantBindingError(
            f"no tenant row with id {tenant_id!r}; a session bound to it would read nothing and "
            f"write nothing, which is the failure this helper exists to make loud"
        )


async def _bound_tenant(session) -> str | None:  # noqa: ANN001 - AsyncSession, imported lazily
    """What the database itself says is bound, not what the session object claims."""
    if _is_sqlite():
        return session.info.get("tenant_id") or None
    from sqlalchemy import text

    value = (await session.execute(text("SELECT current_setting('app.tenant_id', true)"))).scalar_one()
    return value or None


async def bind(session, tenant_id: str | None) -> None:  # noqa: ANN001
    """Bind an existing session to ``tenant_id`` and prove the database took it.

    Use this from a helper that receives a session from its caller. It replaces any previous binding
    in both places it lives: ``session.info`` (which the ``after_begin`` hook re-applies to every new
    transaction) and the transaction-local GUC the policies actually read. Switching from tenant A to
    tenant B therefore leaves nothing of A behind; ``tenant_id=None`` releases the binding, which is
    what :func:`unbind` does.
    """
    from app.db.session import bind_tenant

    if not tenant_id:
        raise TenantBindingError(
            "bind() needs a tenant id; use unbind(session, purpose=...) when a test is deliberately "
            "unbound, so the unbound state is visible in the test that relies on it"
        )
    await bind_tenant(session, tenant_id)
    bound = await _bound_tenant(session)
    if bound != tenant_id:
        raise TenantBindingError(
            f"bind({tenant_id!r}) did not reach the database: current_setting('app.tenant_id') is "
            f"{bound!r}. Under RLS every read would return nothing and every write would be refused, "
            f"so this session is not usable."
        )


@asynccontextmanager
async def bound_session(tenant_id: str | None = None, *, slug: str | None = None) -> AsyncIterator:
    """A new session bound to one tenant.

    ``tenant_id`` is the tenant's id; pass ``slug=`` instead to resolve one by name. Exactly one of
    them is required. The tenant row is checked to exist before the session is handed out, so a
    typo'd or stale id raises here rather than showing up as an empty read three assertions later.

    The session is closed (and rolled back on an exception) on exit. Committing stays the caller's
    job, exactly as it was with a raw ``SessionLocal()``.
    """
    from app.db.session import SessionLocal

    if tenant_id and slug:
        raise TenantBindingError("pass tenant_id or slug, not both")
    if not tenant_id:
        if not slug:
            raise TenantBindingError(
                "bound_session() needs a tenant: pass tenant_id, or slug= to resolve one by name"
            )
        tenant_id = await tenant_id_for(slug)
    await _assert_tenant_exists(tenant_id)
    async with SessionLocal() as session:
        try:
            await bind(session, tenant_id)
            yield session
        except BaseException:
            await session.rollback()
            raise


async def unbind(session, *, purpose: str) -> None:  # noqa: ANN001
    """Release the binding on purpose, for a test whose subject is the unbound behaviour.

    ``purpose`` is required and is not decoration: an unbound session reads nothing and raises
    nothing, so every unbound session in this suite should have a sentence next to it saying why it
    is unbound. It also switches off the write guard for that session, because such a test wants the
    database's own refusal, not the guard's.
    """
    from app.db.session import bind_tenant

    if not purpose or len(purpose.strip()) < 10:
        raise TenantBindingError("unbind() needs a purpose saying why the session is unbound")
    session.info["allow_unbound_write"] = purpose
    await bind_tenant(session, None)
    if not _is_sqlite():
        from sqlalchemy import text

        value = (await session.execute(text("SELECT current_setting('app.tenant_id', true)"))).scalar_one()
        if value:
            raise TenantBindingError(f"unbind() left app.tenant_id={value!r} in place")


@contextmanager
def allow_unbound_writes(session) -> Iterator:  # noqa: ANN001
    """Let one session write unbound without tripping the guard (the database still refuses)."""
    previous = session.info.get("allow_unbound_write")
    session.info["allow_unbound_write"] = "explicitly allowed for this block"
    try:
        yield session
    finally:
        if previous is None:
            session.info.pop("allow_unbound_write", None)
        else:
            session.info["allow_unbound_write"] = previous


# ------------------------------------------------------------------ the write guard
def install_unbound_write_guard() -> None:
    """Refuse a tenant-scoped write on a session with no tenant bound.

    The loud half of the RLS problem is an insert the database rejects. The silent half is a read
    that returns nothing, and a delete that deletes nothing - neither raises, so a fixture can look
    like it worked for months. This hook turns the first half into a failure at the flush that would
    have hit the database, in the test that caused it, with a message that names the model.

    It is installed by ``conftest`` and active only in the prepared production shape: on SQLite there
    is no policy, so there is nothing to protect and nothing to learn from failing.
    """
    global _GUARD_INSTALLED
    if _GUARD_INSTALLED or not _prepared_shape() or _is_sqlite():
        return

    from sqlalchemy import event
    from sqlalchemy.orm import Session

    @event.listens_for(Session, "before_flush")
    def _refuse_unbound_tenant_writes(session, flush_context, instances):  # noqa: ANN001, ARG001
        if session.info.get("allow_unbound_write"):
            return
        bound = session.info.get("tenant_id")
        for obj in [*session.new, *session.dirty, *session.deleted]:
            tenant_id = getattr(obj, "tenant_id", None)
            if tenant_id is None:
                continue  # global rows (fx rates, reference data) carry no tenant
            model = type(obj).__name__
            if not bound:
                raise UnboundTenantWrite(
                    f"{model} is tenant-scoped and this session has no tenant bound: its write would "
                    f"be refused by row-level security, or worse, its read would have returned "
                    f"nothing and this row would be the first thing to notice. Open the session with "
                    f"tenant_db.bound_session(tenant_id) or call await tenant_db.bind(session, "
                    f"tenant_id) first."
                )
            if str(tenant_id) != str(bound):
                raise UnboundTenantWrite(
                    f"{model} carries tenant_id={tenant_id!r} but the session is bound to {bound!r}. "
                    f"A session writes only the tenant it is bound to; bind the other tenant instead "
                    f"of writing across tenants."
                )

    _GUARD_INSTALLED = True


def guard_is_installed() -> bool:
    return _GUARD_INSTALLED
