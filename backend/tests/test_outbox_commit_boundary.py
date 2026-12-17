"""Why the outbox commits per event, inside the service, while every other service leaves it out.

`app/services/outbox_dispatch.py:dispatch` commits once per event rather than once per pass. That is
not an oversight in an otherwise route-owns-the-transaction codebase: the send has already left the
process when the commit happens, so a crash after the send and before the commit would make the next
pass send the whole batch again. The per-event commit is what keeps a failed pass from re-sending
messages that were already delivered.

These tests pin that property from a second session, which is the only place it is visible: an
in-session assertion would pass with a plain flush and prove nothing.
"""
from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import select, update
from tenant_db import bound_session
from test_outbox_dispatch import _event, _tenant, sink  # noqa: F401  (fixture)

from app.db.models.entities import OutboxEvent
from app.services import outbox_dispatch


async def test_a_delivered_event_is_committed_before_the_next_one_is_attempted(sink):  # noqa: F811
    """The first send must be durable even though the second raises in the same pass."""
    server, host, port = sink
    async with bound_session(slug="nile") as session:
        tenant, user = await _tenant(session, host, port)
        first = _event(tenant, user)
        second = _event(tenant, user)
        session.add_all([first, second])
        await session.commit()
        first_id, second_id = first.id, second.id
        # Isolate the pass: the seeded database carries other pending events, and this test is
        # about the two it owns.
        await session.execute(
            update(OutboxEvent)
            .where(OutboxEvent.status.in_(("pending", "retrying")),
                   OutboxEvent.id.notin_([first_id, second_id]))
            .values(status="expired")
        )
        await session.flush()

        async def crash_on_the_second(session, event):  # noqa: ANN001
            """A pass that dies mid-way: CancelledError is not caught, so dispatch never returns."""
            if event.id == second_id:
                raise asyncio.CancelledError
            return await outbox_dispatch.deliver_notification(session, event)

        with pytest.raises(asyncio.CancelledError):
            await outbox_dispatch.dispatch(session, handler=crash_on_the_second)

    # A fresh session sees only what was committed before the pass died: the delivered send must be
    # durable, and the event that was being attempted must still be pending.
    async with bound_session(slug="nile") as fresh:
        rows = {row.id: row.status for row in (await fresh.execute(
            select(OutboxEvent).where(OutboxEvent.id.in_([first_id, second_id]))
        )).scalars().all()}
        assert rows[first_id] == "published", "a delivered send was lost with the crashed pass"
        assert rows[second_id] == "pending"
    assert len(server.messages) == 1, "the failed event must not have been re-sent"


async def test_a_pass_that_sends_nothing_still_commits_its_expirations(sink):  # noqa: F811
    """The trailing commit is what persists a pass with no events in it (expired rows)."""
    from datetime import UTC, datetime, timedelta

    async with bound_session(slug="nile") as session:
        tenant, user = await _tenant(session, None)
        stale = _event(tenant, user)
        stale.created_at = datetime.now(UTC) - timedelta(days=30)
        session.add(stale)
        await session.commit()
        stale_id = stale.id
        counts = await outbox_dispatch.dispatch(session)
        assert counts["expired"] == 1, counts

    async with bound_session(slug="nile") as fresh:
        row = (await fresh.execute(select(OutboxEvent).where(OutboxEvent.id == stale_id))).scalar_one()
        assert row.status == "expired"
