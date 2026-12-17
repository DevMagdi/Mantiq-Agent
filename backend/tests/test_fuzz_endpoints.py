"""Hostile input must produce a refusal with a reason, never a 500.

Every mutating route is called with a battery of payloads a real client can send by accident or on
purpose: no body, an empty body, wrong types, negative and absurd numbers, a very long Arabic string,
right-to-left override characters, a null byte, deeply nested JSON, and path ids that are malformed,
non-existent or hostile. The rule under test is narrow and absolute: the answer is a 4xx with a
reason, or a 2xx when the payload happens to be legal. A 5xx means the request reached code that did
not expect it, which is the shape of most crashes and some leaks.
"""
from __future__ import annotations

import json
from urllib.parse import quote

import pytest

HOSTILE_BODIES = [
    None,                                                                    # no body at all
    {},                                                                      # empty object
    {"unexpected": {"nested": [1, 2, {"deeper": True}]}},                    # wrong shape
    {"amount": -1, "quantity": -5, "price": -0.01, "max_amount": "-1"},      # negative numbers
    {"amount": 1e308, "quantity": 10**30, "price": "1e400"},                 # absurd numbers
    {"name": "ا" * 5000, "title": "ا" * 5000, "body": "ا" * 5000},           # very long Arabic
    {"name": "a\u202eb\u202d", "title": "\u202eRTL\u202c", "text": "x\x00y"},  # bidi + null byte
    {"items": [[[[[[[[[[{"x": 1}]]]]]]]]]]},                                 # deep nesting
    {"id": "not-a-uuid", "supplier_id": "'; DROP TABLE supplier; --"},
]

HOSTILE_PATH_IDS = [
    "not-a-uuid",
    "'; DROP TABLE supplier; --",
    "%00",
    "ا" * 200,
    "00000000-0000-0000-0000-000000000000",
]


def _mutating_routes(*, with_ids: bool = False) -> list[tuple[str, str]]:
    """Write routes. With `with_ids`, only the ones whose path carries a parameter."""
    out = []
    for path, operations in json.loads(json.dumps(_schema()))["paths"].items():
        if ("{" in path) != with_ids:
            continue
        for verb in ("post", "put", "patch", "delete"):
            if verb in operations:
                out.append((verb, path))
    return sorted(out)


def _schema():
    from app.main import app

    return app.openapi()


@pytest.mark.parametrize("verb,path", _mutating_routes())
async def test_a_hostile_body_never_produces_a_500(client, admin, verb, path):
    failures = []
    for body in HOSTILE_BODIES:
        kwargs = {"headers": admin["headers"]}
        if body is not None:
            kwargs["json"] = body
        resp = await getattr(client, verb)(path, **kwargs)
        if resp.status_code >= 500:
            failures.append((body, resp.status_code, resp.text[:200]))
    assert not failures, f"{verb.upper()} {path} returned 5xx: {failures}"


def _id_routes() -> list[tuple[str, str]]:
    out = []
    for path, operations in _schema()["paths"].items():
        if "{" not in path:
            continue
        for verb in ("get", "post", "put", "patch", "delete"):
            if verb in operations:
                out.append((verb, path))
    return sorted(out)


@pytest.mark.parametrize("verb,path", _id_routes())
async def test_a_hostile_path_id_never_produces_a_500(client, admin, verb, path):
    failures = []
    for raw in HOSTILE_PATH_IDS:
        url = path
        encoded = quote(raw, safe="")
        while "{" in url:
            start = url.index("{")
            end = url.index("}", start)
            url = url[:start] + encoded + url[end + 1:]
        kwargs = {"headers": admin["headers"]}
        if verb in {"post", "put", "patch"}:
            kwargs["json"] = {}
        resp = await getattr(client, verb)(url, **kwargs)
        if resp.status_code >= 500:
            failures.append((raw, resp.status_code, resp.text[:200]))
    assert not failures, f"{verb.upper()} {path} returned 5xx for a hostile id: {failures}"
