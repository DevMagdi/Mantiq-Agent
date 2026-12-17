"""The ETA's document serialization, implemented exactly as published.

The signature is not over the JSON text: it is over a canonical string built from the document's
field names and values, so that a change of whitespace, key order in transit or number formatting
cannot invalidate a signature. The algorithm is the one on
https://sdk.invoicing.eta.gov.eg/document-serialization-approach/:

1. walk the document recursively from its root;
2. uppercase every property name;
3. take every value exactly as it appears in the document (`0.0` stays `0.0`, not `0`);
4. wrap every property name and every simple value in double quotes;
5. for a JSON array, write the array's name once and then the name again before each element;
6. (XML only) escape double quotes in values. JSON already stores them escaped, so no step here.

The one thing this module adds is a JSON writer that keeps Decimal values as the digits they were
built with, so the payload that is hashed and the payload that is sent are the same bytes.
"""
from __future__ import annotations

import json
from decimal import Decimal
from typing import Any


def scalar_text(value: Any) -> str:
    """The value as it appears in the document, without reformatting."""
    if isinstance(value, Decimal):
        # `str(Decimal("100.00000"))` is "100.00000": the trailing zeros are part of the value the
        # ETA's canonicalization preserves, and changing them changes the hash.
        return format(value, "f")
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if value is None:
        return "null"
    return str(value)


def _json_text(value: Any, out: list[str]) -> None:
    if isinstance(value, dict):
        out.append("{")
        first = True
        for key, item in value.items():
            if not first:
                out.append(",")
            first = False
            out.append(json.dumps(str(key), ensure_ascii=False))
            out.append(":")
            _json_text(item, out)
        out.append("}")
        return
    if isinstance(value, (list, tuple)):
        out.append("[")
        for index, item in enumerate(value):
            if index:
                out.append(",")
            _json_text(item, out)
        out.append("]")
        return
    if isinstance(value, str):
        out.append(json.dumps(value, ensure_ascii=False))
        return
    out.append(scalar_text(value))


def dumps_document(document: dict) -> str:
    """The request body for one document: valid JSON, Decimal preserved digit for digit."""
    out: list[str] = []
    _json_text(document, out)
    return "".join(out)


def _canonical(value: Any, out: list[str], *, root: bool = False) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if root and key == "signatures":
                # The issuer signature covers the document *without* its signature section. The
                # service-provider signature would cover the issuer's too; this build writes one.
                continue
            name = str(key).upper()
            out.append(f'"{name}"')
            if isinstance(item, (list, tuple)):
                for element in item:
                    # JSON arrays repeat the array name before each element (step 5).
                    out.append(f'"{name}"')
                    _canonical(element, out)
            elif isinstance(item, dict):
                _canonical(item, out)
            else:
                out.append(f'"{scalar_text(item)}"')
        return
    if isinstance(value, (list, tuple)):
        for element in value:
            _canonical(element, out)
        return
    out.append(f'"{scalar_text(value)}"')


def canonical_string(document: dict) -> str:
    """The string whose UTF-8 bytes are hashed and signed."""
    out: list[str] = []
    _canonical(document, out, root=True)
    return "".join(out)


def canonical_bytes(document: dict) -> bytes:
    return canonical_string(document).encode("utf-8")
