"""Print the API surface as a sorted `METHOD path` list, so a structural change can prove it moved
structure and not the API.

The use it exists for: splitting a god module of routes into several modules is only safe if the path
set is identical before and after. Comparing that by eye across 300 routes is how a route quietly
changes shape.

    python scripts/openapi_paths.py > /tmp/before.txt
    ... move the routes ...
    python scripts/openapi_paths.py > /tmp/after.txt
    diff /tmp/before.txt /tmp/after.txt && echo "the API did not move"

`--operations` also prints the operation id and the response codes, which catches a handler that
moved module and lost a status it used to return.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.main import create_app  # noqa: E402


def surface(*, operations: bool) -> list[str]:
    schema = create_app().openapi()
    rows: list[str] = []
    for path, methods in schema.get("paths", {}).items():
        for method, operation in methods.items():
            if method in {"parameters", "summary", "description"}:
                continue
            if operations:
                codes = ",".join(sorted(operation.get("responses", {})))
                rows.append(f"{method.upper():7s} {path:60s} {operation.get('operationId', '')} [{codes}]")
            else:
                rows.append(f"{method.upper():7s} {path}")
    return sorted(rows)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--operations", action="store_true",
                        help="include operation ids and response codes")
    parser.add_argument("--json", action="store_true", help="print the raw path/method map as JSON")
    args = parser.parse_args()
    if args.json:
        print(json.dumps(create_app().openapi().get("paths", {}), indent=2, sort_keys=True))
        return 0
    rows = surface(operations=args.operations)
    print("\n".join(rows))
    print(f"\n{len(rows)} operations", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
