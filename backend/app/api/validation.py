"""Shared field rules for request bodies.

Two things belong here rather than in one schema each, because the rule is about the *database*, not
about a route:

* **NUL bytes.** PostgreSQL refuses a text value containing ``\\x00`` outright ("invalid byte sequence
  for encoding UTF8: 0x00"), so a body with a null byte in it reached the driver and came back to the
  client as a 500. SQLite stores the same value happily, which is why this was invisible for the whole
  life of the suite. A client that sends one gets a 422 naming the field instead.
* **Column lengths.** A value longer than the column is truncated silently by SQLite and rejected by
  PostgreSQL with `StringDataRightTruncation`, again as a 500. Where a caller supplies the value, the
  bound belongs in the schema so the answer is a 422.

`CleanText` is the annotated type to use for any free-text field that is stored: it refuses a NUL byte
rather than silently deleting it, because a body that contains one was not typed by a person and the
client should hear that its request was not accepted.
"""
from __future__ import annotations

from typing import Annotated

from pydantic import AfterValidator

NUL = "\x00"


def no_nul_bytes(value: str) -> str:
    """Refuse a string carrying a NUL byte; PostgreSQL cannot store it."""
    if value is not None and NUL in value:
        raise ValueError("contains a NUL byte (\\u0000), which cannot be stored")
    return value


#: A stored free-text field: str, with a NUL byte refused as a validation error (422).
CleanText = Annotated[str, AfterValidator(no_nul_bytes)]
