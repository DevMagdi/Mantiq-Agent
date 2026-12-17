"""A hanging mail server is bounded by a named timeout, and one slow pass cannot silence the worker.

The dispatcher exists so a notification actually leaves the process. If a mail server accepts the
connection and then says nothing, an unbounded send is a worker that stops quietly - the exact failure the
component is meant to prevent. These tests put the number on it.
"""
from __future__ import annotations

import asyncio
import socket
import threading
import time
import uuid

from sqlalchemy import select
from tenant_db import bound_session

from app.db.models.entities import OutboxEvent, Tenant, User
from app.services import email_config, email_provider, outbox_dispatch
from app.services.email_provider import SenderConfig


class _HangingServer:
    """Accepts connections and never speaks: the client must give up on its own timeout."""

    def __init__(self) -> None:
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.host, self.port = self.sock.getsockname()[:2]
        self.held: list[socket.socket] = []
        self._stop = False
        self._thread = threading.Thread(target=self._serve, daemon=True)

    def _serve(self) -> None:
        while not self._stop:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            self.held.append(conn)  # keep it open, say nothing

    def __enter__(self) -> _HangingServer:
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:  # noqa: ANN002
        self._stop = True
        for conn in self.held:
            conn.close()
        self.sock.close()


def test_the_send_timeout_is_a_named_number():
    assert email_provider.SMTP_TIMEOUT_SECONDS == 20
    assert SenderConfig(host="h", port=25, from_address="a@b.example").timeout == 20
    # A pass gives up after a bounded number of sends rather than an unbounded number of them.
    assert outbox_dispatch.PASS_DEADLINE_SECONDS == 60


async def test_a_hanging_server_cannot_hold_a_pass_past_the_timeout(monkeypatch):
    with _HangingServer() as hang:
        async with bound_session(slug="nile") as session:
            tenant = (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()
            user = (await session.execute(select(User).where(User.email != ""))).scalars().first()
            event = OutboxEvent(tenant_id=tenant.id, topic="notification.email", status="pending",
                                attempts=0, payload={"user_id": user.id, "key": "approval.pending",
                                                     "values": {"reference": "PR-HANG"}})
            session.add(event)
            await session.commit()

            async def hanging_sender(session, tenant):  # noqa: ANN001
                return SenderConfig(host=hang.host, port=hang.port, from_address="buyer@nile.example.com",
                                    from_name="Nile", use_tls=False, timeout=1)

            monkeypatch.setattr(email_config, "sender_for", hanging_sender)
            started = time.monotonic()
            counts = await outbox_dispatch.dispatch(session)
            elapsed = time.monotonic() - started
            assert elapsed < 5, f"the pass took {elapsed:.1f}s against a 1s timeout"
            assert counts["retrying"] == 1, counts
            await session.refresh(event)
            assert event.status == "retrying" and event.attempts == 1
            assert event.last_error, "the failure was recorded without a reason"
            # The loop is still alive: a second pass runs and returns.
            second = await outbox_dispatch.dispatch(session)
            assert second["retrying"] == 0 and second["deferred"] == 0


async def test_a_pass_stops_claiming_work_when_it_runs_out_of_time():
    """A slow send must not make one pass swallow the whole queue: the rest is deferred to the next pass."""
    async with bound_session(slug="nile") as session:
        tenant = (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()
        user = (await session.execute(select(User).where(User.email != ""))).scalars().first()
        for _ in range(3):
            session.add(OutboxEvent(tenant_id=tenant.id, topic="notification.email", status="pending",
                                    attempts=0, payload={"user_id": user.id, "key": "po.sent",
                                                         "values": {"reference": uuid.uuid4().hex[:6]}}))
        await session.commit()

        async def slow_handler(session, event):  # noqa: ANN001
            await asyncio.sleep(1.0)

        started = time.monotonic()
        counts = await outbox_dispatch.dispatch(session, handler=slow_handler, deadline_seconds=1.5)
        elapsed = time.monotonic() - started
        assert elapsed < 3.5, f"the pass took {elapsed:.1f}s against a 1.5s deadline"
        assert counts["deferred"] >= 1, f"nothing was deferred: {counts}"
        assert counts["sent"] + counts["deferred"] == 3, counts
        # The deferred events are untouched and still pending, so the next pass picks them up.
        pending = list((await session.execute(
            select(OutboxEvent).where(OutboxEvent.status == "pending"))).scalars().all())
        assert len(pending) == counts["deferred"]
