"""Every list endpoint applies one pagination rule: ``page >= 1`` and a bounded ``page_size``.

Before this rule each route parsed ``page`` and ``page_size`` itself, with no bound at all:

* ``page=0`` reached SQL as a negative ``OFFSET``. PostgreSQL refuses that statement, so a caller who
  mistyped a page number got a 500 ("an unexpected error occurred") instead of a 422.
* ``page_size=100000`` went straight to ``LIMIT``, so one list request could read a whole table.
* the purchase-order list clamped the LIMIT to 200 but computed the OFFSET from the raw
  ``page_size``, so page 2 of a large request skipped rows it never returned.

The rule now lives in ``app/api/v1/pagination.py`` and these tests pin it on every route that takes a
page, so a new list endpoint that parses the query string by hand fails here.
"""
from __future__ import annotations

import pytest

ENDPOINTS = [
    "/api/v1/rfqs",
    "/api/v1/requests",
    "/api/v1/suppliers",
    "/api/v1/purchase-orders",
    "/api/v1/audit",
    "/api/v1/agent-runs",
]


@pytest.mark.parametrize("path", ENDPOINTS)
async def test_page_zero_is_refused_not_answered_with_a_500(client, admin, path):
    response = await client.get(f"{path}?page=0", headers=admin["headers"])
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "validation_failed"


@pytest.mark.parametrize("path", ENDPOINTS)
async def test_an_unbounded_page_size_is_refused(client, admin, path):
    response = await client.get(f"{path}?page_size=100000", headers=admin["headers"])
    assert response.status_code == 422, response.text


@pytest.mark.parametrize("path", ENDPOINTS)
async def test_the_response_reports_the_page_it_applied(client, admin, path):
    response = await client.get(f"{path}?page=2&page_size=5", headers=admin["headers"])
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["page"] == 2
    assert body["page_size"] == 5
    assert len(body["items"]) <= 5


async def test_the_largest_allowed_page_is_served(client, admin):
    response = await client.get("/api/v1/rfqs?page=1&page_size=200", headers=admin["headers"])
    assert response.status_code == 200, response.text
    assert response.json()["page_size"] == 200
