"""The worker: it drains the outbox on a loop, survives a failed pass, and stops when told."""
from __future__ import annotations

import asyncio

from sqlalchemy import select
from tenant_db import bound_session

from app import outbox_worker
from app.db.models.entities import OutboxEvent, Tenant
from app.services import email_provider


async def test_the_loop_dispatches_and_stops_on_signal():
    stop = asyncio.Event()
    passes: list[int] = []
    original = outbox_worker.run_once

    async def counting() -> dict:
        passes.append(len(passes) + 1)
        if len(passes) >= 2:
            stop.set()
        return {"sent": 0, "retrying": 0, "dead": 0}

    outbox_worker.run_once = counting
    try:
        await asyncio.wait_for(outbox_worker.run_forever(interval=0.01, stop=stop), timeout=5)
    finally:
        outbox_worker.run_once = original
    assert len(passes) >= 2, "the worker stopped before doing any work"


async def test_a_failed_pass_does_not_kill_the_worker():
    stop = asyncio.Event()
    attempts: list[int] = []
    original = outbox_worker.run_once

    async def failing() -> dict:
        attempts.append(1)
        if len(attempts) == 1:
            raise email_provider.EmailError("the mail server is down")
        stop.set()
        return {"sent": 0, "retrying": 0, "dead": 0}

    outbox_worker.run_once = failing
    try:
        await asyncio.wait_for(outbox_worker.run_forever(interval=0.01, stop=stop), timeout=5)
    finally:
        outbox_worker.run_once = original
    assert len(attempts) == 2, "a failed pass stopped the loop instead of being retried"


async def test_the_worker_sends_a_real_queued_notification():
    from smtp_sink import SmtpSink

    from app.db.models.entities import User
    from app.services import email_config

    with SmtpSink() as sink:
        async with bound_session(slug="nile") as session:
            tenant = (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()
            from app.db.models.entities import TenantEmailConfig
            for row in (await session.execute(select(TenantEmailConfig))).scalars().all():
                await session.delete(row)
            await email_config.save(session, tenant, host=sink.host, port=sink.port,
                                    from_address="buyer@nile.example.com", from_name="شركة النيل",
                                    username="", secret="", use_tls=False)
            user = (await session.execute(select(User).where(User.email != ""))).scalars().first()
            event = OutboxEvent(tenant_id=tenant.id, topic="notification.email", status="pending",
                                attempts=0, payload={"user_id": user.id, "key": "approval.pending",
                                                     "values": {"reference": "PR-9"}})
            session.add(event)
            await session.commit()
            counts = await outbox_worker.run_once()
            assert counts["sent"] == 1, counts
            await session.refresh(event)
            assert event.status == "published"
        assert len(sink.messages) == 1
