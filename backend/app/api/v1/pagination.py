"""One pagination rule for every list endpoint.

A list route that takes ``page`` and ``page_size`` straight from the query string is two bugs waiting:

* ``page=0`` reaches the database as a negative ``OFFSET``. PostgreSQL answers with an error, not an
  empty page, so the caller gets a 500 for a request the API should have refused with a 422 — and on
  SQLite the same request silently returns page 1.
* ``page_size=100000`` turns a list screen into a full-table read, which is how a dashboard refresh
  becomes an outage once a tenant has real data.

The rule lives here so the routes cannot drift apart: ``page`` is 1-based and at least 1, and
``page_size`` is between 1 and ``MAX_PAGE_SIZE``. ``offset`` is derived from the two values that were
actually applied, so a clamped size can never be paired with an offset computed from the raw one.
"""
from __future__ import annotations

from dataclasses import dataclass

from fastapi import Query

#: The largest page any list endpoint will serve. The screens ask for at most 200 (BudgetsPage).
MAX_PAGE_SIZE = 200
DEFAULT_PAGE_SIZE = 25


@dataclass(frozen=True)
class Page:
    """An applied page: the number and size the query actually used."""

    number: int
    size: int

    @property
    def offset(self) -> int:
        return (self.number - 1) * self.size


def paged(default_size: int = DEFAULT_PAGE_SIZE):
    """Dependency factory returning a :class:`Page` bound to the request's query parameters."""

    def _params(page: int = Query(1, ge=1, description="1-based page number"),
                page_size: int = Query(default_size, ge=1, le=MAX_PAGE_SIZE)) -> Page:
        return Page(number=page, size=page_size)

    return _params
