"""Async engine/session with PostgreSQL tenant RLS context."""
from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.base import Base

_is_sqlite = settings.database_url.startswith("sqlite")

# PostgreSQL gets a real pool; the SQLite fallback uses aiosqlite's own pool arguments.
_ENGINE_ARGS: dict = {
    "echo": False,
    "pool_pre_ping": True,
    "connect_args": {"check_same_thread": False} if _is_sqlite else {},
}
if not _is_sqlite:
    _ENGINE_ARGS.update(
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_recycle=settings.db_pool_recycle_seconds,
        # Fail fast instead of hanging a request forever if the database stalls.
        connect_args={"server_settings": {"statement_timeout": str(settings.db_statement_timeout_ms)}},
    )
engine = create_async_engine(settings.database_url, **_ENGINE_ARGS)

if _is_sqlite:
    @event.listens_for(engine.sync_engine, "connect")
    def _sqlite_pragmas(dbapi_conn, _record):  # noqa: ANN001
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA journal_mode=WAL")
        # The fallback is not the supported database; under a load test many writers collide,
        # so wait for the write lock instead of failing immediately.
        cur.execute("PRAGMA busy_timeout=15000")
        cur.execute("PRAGMA synchronous=NORMAL")
        cur.close()

SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

#: The authentication lookup runs on its own engine when a deployment configures one (see
#: `settings.auth_database_url`): a least-privilege application role cannot read `app_user` before a
#: tenant is known, so the sign-in lookup needs a role allowed to look across tenants.
_auth_engine = (
    create_async_engine(settings.auth_database_url, **_ENGINE_ARGS)
    if settings.auth_database_url
    else engine
)
AuthSessionLocal = async_sessionmaker(_auth_engine, expire_on_commit=False, class_=AsyncSession)


@asynccontextmanager
async def auth_session_scope() -> AsyncIterator[AsyncSession]:
    """A session for the sign-in lookup only."""
    async with AuthSessionLocal() as session:
        yield session


@asynccontextmanager
async def session_scope(tenant_id: str | None = None) -> AsyncIterator[AsyncSession]:
    """Open a session, applying the tenant context for Postgres RLS."""
    async with SessionLocal() as session:
        if tenant_id and not _is_sqlite and settings.tenant_rls_enabled:
            # `SET LOCAL` does not take bind parameters; `set_config(..., is_local=true)` does, and it
            # is the same transaction-scoped setting.
            await session.execute(text("SELECT set_config('app.tenant_id', :tid, true)"),
                                  {"tid": tenant_id})
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def get_session() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency; tenant context is bound in `get_current_user`."""
    async with SessionLocal() as session:
        try:
            yield session
        finally:
            await session.close()


@event.listens_for(Session, "after_begin")
def _apply_tenant_context(session, transaction, connection):  # noqa: ANN001
    """Re-assert the tenant GUC on every transaction so RLS survives commits."""
    if _is_sqlite or not settings.tenant_rls_enabled:
        return
    tenant_id = session.info.get("tenant_id")
    if tenant_id:
        # `exec_driver_sql` would need the driver's own placeholder style ($1 on asyncpg); the
        # SQLAlchemy-level execute translates the named parameter for whichever driver is in use.
        connection.execute(text("SELECT set_config('app.tenant_id', :tid, true)"), {"tid": tenant_id})


async def create_schema_dev_only() -> None:
    """Dev/test convenience only. Production schema is Alembic (see migrations/)."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
