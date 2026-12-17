"""The route table, pinned in order, so a split cannot silently change where a request lands.

An include-order change can keep every path in the OpenAPI document and still route a request to a
different handler: `/rfqs/board` and `/rfqs/{rfq_id}` are both in the surface, and which one a GET
reaches depends on which was registered first. The 207-operation set cannot see that. Neither can a
request that happens to hit the fixed path first — reviewing the rfq split found exactly that class:
one of four deliberate breaks was unobservable through the API, because the two routers it swapped
share no path root.

So this pins what the API surface cannot: every route, in the order FastAPI will try them, with its
methods and its handler's qualified name. A split that moves a route, reorders two, or points a path
at another handler fails here by position.

FastAPI 0.168 keeps included routers lazy, so the table is expanded from the aggregated router by
following each include to the router it wraps, in order, and prepending the include prefix.

When the table changes on purpose, regenerate it from the same environment the suite runs in and
read the diff:

    ROUTE_TABLE_UPDATE=1 python -m pytest tests/test_api_route_table.py

(The snapshot is taken with accounting enabled, as conftest builds it, so it is 231 rows; a bare
`python -m tests.test_api_route_table` sees the deployment default and 205.)
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

from fastapi.routing import APIRoute

from app.api.router import api_router

SNAPSHOT = Path(__file__).with_name("route_table.json")


def _leaf_routes(router, prefix: str = "") -> list[list]:
    rows: list[list] = []
    for node in router.routes:
        if isinstance(node, APIRoute):
            rows.append([prefix + node.path, sorted(node.methods or []),
                         f"{node.endpoint.__module__}.{node.endpoint.__name__}"])
            continue
        context = getattr(node, "include_context", None)
        inner = getattr(node, "original_router", None) or getattr(context, "included_router", None)
        if inner is None:
            continue
        rows.extend(_leaf_routes(inner, prefix + (getattr(context, "prefix", "") or "")))
    return rows


def route_table() -> list[list]:
    return _leaf_routes(api_router)


def test_the_route_table_is_the_one_that_was_reviewed():
    actual = route_table()
    if os.environ.get("ROUTE_TABLE_UPDATE"):
        _update()
        return
    expected = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    assert actual, "the route table is empty — did the router aggregation change shape?"
    if len(actual) != len(expected):
        raise AssertionError(
            f"the route table changed length: {len(expected)} -> {len(actual)}. "
            "If the change is intended, regenerate with "
            "`python -m tests.test_api_route_table --update` and read the diff."
        )
    for position, (want, got) in enumerate(zip(expected, actual, strict=True)):
        if want != got:
            raise AssertionError(
                f"the route table changed at position {position}: expected {want}, got {got}. "
                "If the change is intended, regenerate with "
                "`python -m tests.test_api_route_table --update` and read the diff."
            )


def test_every_fixed_path_is_reachable_before_any_parameterised_route_that_could_shadow_it():
    """The ordering property behind the snapshot, asserted on its own terms.

    A fixed path that is registered after a parameterised route with the same shape can never be
    reached: `/rfqs/board` after `/rfqs/{rfq_id}` is a 404 for an RFQ called "board". This walks the
    table and fails if any fixed segment sits behind a pattern that would match it.
    """
    table = route_table()
    shadowed = []
    for index, (path, methods, _handler) in enumerate(table):
        if "{" in path:
            continue
        for earlier_path, earlier_methods, earlier_handler in table[:index]:
            if "{" not in earlier_path or not set(methods) & set(earlier_methods):
                continue
            pattern = "^" + re.sub(r"\{[^}]+\}", "[^/]+", earlier_path) + "$"
            if re.match(pattern, path):
                shadowed.append((path, earlier_path, earlier_handler))
    assert not shadowed, f"a fixed route is unreachable behind a parameterised one: {shadowed}"


def _update() -> None:
    SNAPSHOT.write_text(json.dumps(route_table(), indent=2, ensure_ascii=False) + "\n",
                        encoding="utf-8")
    print(f"wrote {SNAPSHOT}")


if __name__ == "__main__":
    if "--update" in sys.argv:
        _update()
    else:
        print(__doc__)
