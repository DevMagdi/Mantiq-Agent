"""Worker tasks run one asyncio.run() each; the pooled connections must not outlive their loop (trial F8)."""
from __future__ import annotations

from app.workers import tasks


def test_each_task_disposes_the_engine_pool_when_its_loop_ends(monkeypatch):
    disposed: list[int] = []

    async def fake_dispose():
        disposed.append(1)

    monkeypatch.setattr("app.db.session.engine", type("E", (), {"dispose": staticmethod(fake_dispose)})())

    async def work():
        return {"ok": True}

    assert tasks._run(work()) == {"ok": True}
    assert tasks._run(work()) == {"ok": True}
    assert len(disposed) == 2, "the pool must be disposed after every task, even when the task succeeds"


def test_the_pool_is_disposed_when_a_task_raises(monkeypatch):
    disposed: list[int] = []

    async def fake_dispose():
        disposed.append(1)

    monkeypatch.setattr("app.db.session.engine", type("E", (), {"dispose": staticmethod(fake_dispose)})())

    async def boom():
        raise RuntimeError("task failed")

    try:
        tasks._run(boom())
    except RuntimeError:
        pass
    assert disposed == [1]
