"""Scheduled procurement jobs.

Every task is idempotent and safe to re-run: they query for work that is due, act, and return a
small JSON-serialisable summary that shows up in the Celery result backend and in the logs.

Each task works **one tenant at a time, in a session bound to that tenant**. Under the row-level
security policies the application role runs with, a session that is not bound to a tenant reads
zero rows from every tenant table — so a job that loops over tenants in one unbound session does
nothing at all, silently, and looks like a quiet night in the logs.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from sqlalchemy import select

from app.db.models.entities import DiscoveryJob, Tenant
from app.db.session import active_tenant_ids, tenant_session
from app.workers.celery_app import celery_app

log = logging.getLogger("procureai.workers")


def _run(coro: Any) -> Any:
    """Run one task's coroutine on its own event loop.

    Every task calls asyncio.run(), which creates a fresh loop. The async engine keeps a pool, and a pooled
    asyncpg connection stays bound to the loop that opened it, so the second task in a worker process failed
    with "attached to a different loop" on PostgreSQL (SQLite hides this). The pool is therefore disposed
    when the task finishes, so no connection outlives its loop.
    """
    from app.db.session import engine

    async def _guarded() -> Any:
        try:
            return await coro
        finally:
            await engine.dispose()

    return asyncio.run(_guarded())


@celery_app.task(name="procureai.rfq_reminders")
def rfq_reminders() -> dict[str, Any]:
    """Send the reminder cadence for every tenant and auto-close expired RFQs."""

    async def _inner() -> dict[str, Any]:
        from app.services.rfq import send_reminders

        totals = {"tenants": 0, "reminders": 0, "closed": 0}
        for tenant_id in await active_tenant_ids():
            async with tenant_session(tenant_id) as session:
                tenant = await session.get(Tenant, tenant_id)
                if tenant is None:
                    continue
                result = await send_reminders(session, tenant)
                await session.commit()
            totals["tenants"] += 1
            totals["reminders"] += int(result.get("reminders_sent", 0))
            totals["closed"] += int(result.get("rfqs_closed", 0))
        return totals

    summary = _run(_inner())
    log.info("rfq_reminders %s", summary)
    return summary


@celery_app.task(name="procureai.escalate_approvals")
def escalate_approvals() -> dict[str, Any]:
    """Escalate approvals whose SLA has expired and reschedule them."""

    async def _inner() -> dict[str, Any]:
        from app.services.approval import escalate_overdue

        escalated = 0
        for tenant_id in await active_tenant_ids():
            async with tenant_session(tenant_id) as session:
                tenant = await session.get(Tenant, tenant_id)
                if tenant is None:
                    continue
                escalated += await escalate_overdue(session, tenant)
                await session.commit()
        return {"escalated": escalated}

    summary = _run(_inner())
    log.info("escalate_approvals %s", summary)
    return summary


@celery_app.task(name="procureai.retention_purge")
def retention_purge() -> dict[str, Any]:
    """Apply retention windows and execute due erasure requests."""

    async def _inner() -> dict[str, Any]:
        from app.services.privacy import purge_expired

        totals = {"notifications_purged": 0, "erasure_records": 0}
        for tenant_id in await active_tenant_ids():
            async with tenant_session(tenant_id) as session:
                tenant = await session.get(Tenant, tenant_id)
                if tenant is None:
                    continue
                result = await purge_expired(session, tenant)
                await session.commit()
            totals["notifications_purged"] += int(result.get("notifications_purged", 0))
            totals["erasure_records"] += int(result.get("erasure_records", 0))
        return totals

    summary = _run(_inner())
    log.info("retention_purge %s", summary)
    return summary


@celery_app.task(name="procureai.fx_refresh")
def fx_refresh() -> dict[str, Any]:
    """Snapshot the FX table for every tenant.

    The landed-cost maths and the offer ranking read `fx_rate` rows; before this the task fetched the
    provider's quotes, returned them in its summary and wrote nothing, so the "daily snapshot" never
    existed and every comparison used whatever rate the last on-demand lookup happened to fetch.
    """

    async def _inner() -> dict[str, Any]:
        from app.adapters.base import registry
        from app.db.models.entities import FxRate
        from app.db.base import utcnow

        provider = registry.resolve("fx")
        quotes: dict[str, str] = {}
        for quote in ("EGP", "SAR", "AED", "EUR", "GBP"):
            rate = await provider.rate("USD", quote)
            if rate:
                quotes[quote] = str(rate.rate)
        written = 0
        now = utcnow()
        for tenant_id in await active_tenant_ids():
            async with tenant_session(tenant_id) as session:
                for quote, value in quotes.items():
                    session.add(FxRate(tenant_id=tenant_id, base="USD", quote=quote,
                                       rate=value, as_of=now, source=getattr(provider, "name", "daily")))
                    written += 1
                await session.commit()
        return {"provider": getattr(provider, "name", "unknown"), "quotes": quotes, "rows_written": written}

    summary = _run(_inner())
    log.info("fx_refresh %s", summary)
    return summary


@celery_app.task(name="procureai.discovery_sweep")
def discovery_sweep() -> dict[str, Any]:
    """Restart discovery jobs left running by a crashed worker."""

    async def _inner() -> dict[str, Any]:
        from datetime import UTC, datetime, timedelta

        stale_before = datetime.now(UTC) - timedelta(minutes=30)
        restarted = 0
        for tenant_id in await active_tenant_ids():
            async with tenant_session(tenant_id) as session:
                rows = list((await session.execute(
                    select(DiscoveryJob).where(DiscoveryJob.status == "running",
                                               DiscoveryJob.created_at < stale_before)
                )).scalars().all())
                for job in rows:
                    job.status = "failed"
                    job.error = job.error or "worker restart: job exceeded 30 minutes"
                    job.finished_at = datetime.now(UTC)
                    restarted += 1
                await session.commit()
        return {"marked_failed": restarted}

    summary = _run(_inner())
    log.info("discovery_sweep %s", summary)
    return summary




__all__ = ["celery_app", "discovery_sweep", "escalate_approvals", "fx_refresh", "retention_purge",
           "rfq_reminders"]
