"""Celery task contracts (NFR-OPS-2).

The broker is not available in this environment, so every task is exercised in eager mode against
the real database. That still proves the part that matters: the task opens a session, calls the
service, commits, and returns a JSON-serialisable summary.

Two things make that work on PostgreSQL and stay invisible on the SQLite fallback. A task runs its
coroutine on an event loop of its own (`_run` in app/workers/tasks.py), and an asyncpg connection
belongs to the loop that opened it, so the pool is emptied at every loop boundary here; the tasks
themselves do the same when they finish. And a task reads tenant by tenant on a session the
application binds, so the assertions below read the rows back the same way instead of through a
session that would see nothing.
"""
from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import select
from tenant_db import bound_session, tenant_id_for

from app.db.session import engine
from app.workers import tasks
from app.workers.celery_app import celery_app


def _drop_pool() -> None:
    """Forget the connections an earlier event loop left checked in.

    The session-scoped loop the rest of the suite runs on keeps its connections in the pool, and a
    task's fresh loop would check one of them out and die with "attached to a different loop" - the
    failure the RLS job avoids by asking for one loop per session. `close=False` because a connection
    can only be closed on the loop that opened it, and that loop is gone by the time this runs.
    """
    asyncio.run(engine.dispose(close=False))


@pytest.fixture(autouse=True)
def _no_connection_outlives_its_loop():
    _drop_pool()
    yield
    _drop_pool()


def _run_in_its_own_loop(coro):
    """Run one coroutine on a fresh loop and leave the pool empty, the way `_run` does for a task."""
    async def _wrapped():
        await engine.dispose(close=False)  # nothing stale may be checked out on this loop
        try:
            return await coro
        finally:
            await engine.dispose()  # close what this loop opened, on this loop

    return asyncio.run(_wrapped())


def test_beat_schedule_wires_every_operational_job():
    schedule = celery_app.conf.beat_schedule
    assert {"rfq-reminders", "approval-escalations", "retention-purge", "fx-refresh",
            "discovery-sweep"} <= set(schedule)
    registered = {name for name in celery_app.tasks if name.startswith("procureai.")}
    assert registered == {entry["task"] for entry in schedule.values()}, \
        "every scheduled entry must point at a registered task"


def test_tasks_are_byte_string_serialisable_and_named():
    for task in (tasks.rfq_reminders, tasks.escalate_approvals, tasks.retention_purge,
                 tasks.fx_refresh, tasks.discovery_sweep):
        assert task.name.startswith("procureai.")
        assert task.serializer == "json"


def test_rfq_reminders_runs_and_reports_counts():
    summary = tasks.rfq_reminders.apply().get()
    assert set(summary) == {"tenants", "reminders", "closed"}
    assert summary["tenants"] >= 1
    assert summary["reminders"] >= 0


def test_approval_escalation_runs():
    summary = tasks.escalate_approvals.apply().get()
    assert summary["escalated"] >= 0


def test_retention_purge_runs():
    summary = tasks.retention_purge.apply().get()
    assert set(summary) == {"notifications_purged", "erasure_records"}


def test_fx_refresh_returns_a_quote_per_supported_currency():
    summary = tasks.fx_refresh.apply().get()
    assert summary["provider"] in {"static", "fx"}
    assert summary["quotes"]["EGP"]
    assert float(summary["quotes"]["EGP"]) > 0


def test_discovery_sweep_marks_stale_jobs_failed():
    from datetime import UTC, datetime, timedelta

    from app.db.models.entities import DiscoveryJob

    async def _seed() -> str:
        tenant_id = await tenant_id_for("nile")
        async with bound_session(tenant_id) as session:
            job = DiscoveryJob(tenant_id=tenant_id, query="stale sweep probe", country="EG",
                               provider="fake", status="running", max_results=5,
                               created_at=datetime.now(UTC) - timedelta(hours=2))
            session.add(job)
            await session.commit()
            return job.id

    job_id = _run_in_its_own_loop(_seed())
    summary = tasks.discovery_sweep.apply().get()
    assert summary["marked_failed"] >= 1

    async def _read() -> str:
        tenant_id = await tenant_id_for("nile")
        async with bound_session(tenant_id) as session:
            job = (await session.execute(select(DiscoveryJob).where(DiscoveryJob.id == job_id))).scalar_one()
            return job.status

    assert _run_in_its_own_loop(_read()) == "failed"
