"""Prove on real PostgreSQL that one outbox row is delivered exactly once by two racing workers.

The suite runs on SQLite, which has no row locks, so it cannot show that `FOR UPDATE SKIP LOCKED` does its
job. That is the difference between a dispatcher that sends a notification twice and one that does not, so
this check does it on PostgreSQL, with two sessions claiming the same row at the same time.

  phase 1  claim WITHOUT the row lock (the shape the code would have if the lock were dropped):
           both workers take the row -> two deliveries -> FAIL
  phase 2  claim as shipped, SKIP LOCKED: one worker takes it, the other sees nothing -> one delivery -> PASS

    DATABASE_URL='postgresql+asyncpg://postgres@/outboxconc?host=/tmp/pgdata' python scripts/outbox_concurrency_check.py
"""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import uuid

BASE = os.environ.get("DATABASE_URL", "")
if not BASE.startswith("postgresql"):
    print(f"REFUSING: this check needs PostgreSQL, got {BASE.split(':')[0] or 'nothing'}")
    raise SystemExit(2)
os.environ["DATABASE_URL"] = BASE
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tests"))

from smtp_sink import SmtpSink  # noqa: E402
from sqlalchemy import select, text  # noqa: E402
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine  # noqa: E402

from app.db.models.entities import (  # noqa: E402
    OutboxEvent,
    Tenant,
    User,
)
from app.services import email_config, outbox_dispatch  # noqa: E402


def alembic(*args: str) -> str:
    env = {**os.environ, "MIGRATION_ALLOW_MISSING_EXTENSIONS": "1"}
    result = subprocess.run([sys.executable, "-m", "alembic", *args], capture_output=True, text=True,
                            env=env)
    if result.returncode != 0:
        print(result.stdout[-3000:])
        print(result.stderr[-3000:])
        raise SystemExit(f"alembic {' '.join(args)} failed")
    return result.stdout


async def main() -> int:
    print("== migrations on PostgreSQL")
    alembic("upgrade", "head")
    heads = alembic("heads").strip()
    print("alembic heads:", heads)
    assert heads.count("(head)") == 1, f"more than one head: {heads}"

    engine = create_async_engine(BASE, future=True)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    failures = 0

    with SmtpSink() as sink:
        async with session_factory() as session:
            tenant = Tenant(name=f"Outbox {uuid.uuid4().hex[:6]}", slug=f"outbox-{uuid.uuid4().hex[:8]}",
                            plan_code="growth", status="active", currency="EGP",
                            timezone="Africa/Cairo", settings={})
            session.add(tenant)
            await session.flush()
            user = User(tenant_id=tenant.id, email=f"owner-{uuid.uuid4().hex[:6]}@outbox.example.com",
                        full_name="Outbox Owner", primary_role="admin", roles=["admin"],
                        is_superadmin=False, is_active=True, hashed_password="")
            session.add(user)
            await session.flush()
            await email_config.save(session, tenant, host=sink.host, port=sink.port,
                                    from_address="buyer@outbox.example.com", from_name="Outbox",
                                    username="", secret="", use_tls=False)
            event = OutboxEvent(tenant_id=tenant.id, topic="notification.email", status="pending",
                                attempts=0, payload={"user_id": user.id, "key": "approval.pending",
                                                     "values": {"reference": "PR-CONC"}})
            session.add(event)
            await session.commit()
            tenant_id, event_id = tenant.id, event.id

        async def race(label: str, disable_lock: bool) -> int:
            """Two workers claim at the same time; return how many messages left the process."""
            before = len(sink.messages)
            original_claim = outbox_dispatch.claim

            async def unlocked_claim(session, limit=50):  # noqa: ANN001
                now = __import__("datetime").datetime.now(__import__("datetime").UTC)
                query = (select(OutboxEvent)
                         .where(OutboxEvent.status.in_(("pending", "retrying")),
                                (OutboxEvent.available_at.is_(None)) | (OutboxEvent.available_at <= now))
                         .order_by(OutboxEvent.created_at).limit(limit))
                return list((await session.execute(query)).scalars().all())

            if disable_lock:
                outbox_dispatch.claim = unlocked_claim

            async def slow_handler(session, ev):  # noqa: ANN001
                await asyncio.sleep(0.3)  # hold the row long enough for the other worker to race it
                await outbox_dispatch.deliver_notification(session, ev)

            async def worker() -> dict:
                async with session_factory() as session:
                    return await outbox_dispatch.dispatch(session, handler=slow_handler)

            try:
                results = await asyncio.gather(worker(), worker())
            finally:
                outbox_dispatch.claim = original_claim
            delivered = len(sink.messages) - before
            print(f"{label}: workers reported {results}, deliveries={delivered}")
            return delivered

        async def reset() -> None:
            async with session_factory() as session:
                row = (await session.execute(select(OutboxEvent).where(OutboxEvent.id == event_id))).scalar_one()
                row.status, row.attempts, row.published_at = "pending", 0, None
                await session.commit()

        delivered = await race("phase 1 (no row lock, the failure case)", disable_lock=True)
        if delivered == 1:
            print("phase 1: UNEXPECTED - the unlocked claim delivered once; the check cannot show the lock matters")
            failures += 1
        else:
            print(f"phase 1: FAIL as expected - {delivered} deliveries for one row without the lock")
        await reset()

        delivered = await race("phase 2 (SKIP LOCKED, as shipped)", disable_lock=False)
        if delivered != 1:
            print(f"phase 2: FAIL - {delivered} deliveries for one row")
            failures += 1
        else:
            print("phase 2: PASS - exactly one delivery for one row")

        async with session_factory() as session:
            row = (await session.execute(select(OutboxEvent).where(OutboxEvent.id == event_id))).scalar_one()
            print(f"final event state: status={row.status} attempts={row.attempts} "
                  f"published_at={row.published_at}")
            if row.status != "published":
                failures += 1
            count = (await session.execute(text("SELECT count(*) FROM outbox_event WHERE id = :i"),
                                           {"i": event_id})).scalar_one()
            assert count == 1
            await session.execute(text("DELETE FROM tenant_email_config WHERE tenant_id = :t"), {"t": tenant_id})
            await session.commit()

    await engine.dispose()
    print("RESULT:", "PASS" if failures == 0 else f"FAIL ({failures} problem(s))")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
