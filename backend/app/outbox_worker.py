"""The process that actually sends what the outbox holds.

Nothing drained the outbox before this: an approval notification was written and never left the database.
Run it as its own process (`python -m app.outbox_worker`) next to the API, so a slow SMTP server cannot
slow a request, and so a restart of the API does not stop deliveries.

It exits cleanly on SIGTERM/SIGINT after the pass in flight, and it never raises out of the loop: a failed
pass is logged and the next one tries again, because a worker that dies on a bad SMTP server stops every
tenant's notifications.
"""
from __future__ import annotations

import asyncio
import logging
import signal

from app.db.session import active_tenant_ids, tenant_session
from app.services import outbox_dispatch

log = logging.getLogger("procureai.outbox.worker")

DEFAULT_INTERVAL_SECONDS = 15


async def run_once() -> dict:
    """One pass over every tenant's outbox.

    The outbox is a tenant table, so a session with no tenant bound sees no events at all — which is
    how this consumer spent its life delivering nothing. Each tenant therefore gets its own bound
    session, and the pass counts are summed for the log.
    """
    totals = {"sent": 0, "retrying": 0, "dead": 0, "deferred": 0, "expired": 0, "tenants": 0}
    for tenant_id in await active_tenant_ids():
        async with tenant_session(tenant_id) as session:
            counts = await outbox_dispatch.dispatch(session)
        totals["tenants"] += 1
        for key, value in counts.items():
            totals[key] = totals.get(key, 0) + int(value or 0)
    return totals


async def run_forever(interval: int = DEFAULT_INTERVAL_SECONDS, stop: asyncio.Event | None = None) -> None:
    stop = stop or asyncio.Event()
    log.info("outbox worker started, interval %ss", interval)
    while not stop.is_set():
        try:
            counts = await run_once()
            if counts["sent"] or counts["retrying"] or counts["dead"] or counts.get("deferred") \
                    or counts.get("expired"):
                log.info("outbox pass: %s", counts)
        except Exception:  # noqa: BLE001 - the loop must survive a failed pass
            log.exception("outbox pass failed; the next pass will retry")
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
        except TimeoutError:
            continue
    log.info("outbox worker stopped")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:  # pragma: no cover - Windows
            pass
    loop.run_until_complete(run_forever(stop=stop))


if __name__ == "__main__":
    main()
