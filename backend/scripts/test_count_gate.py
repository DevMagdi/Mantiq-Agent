"""Fail the run when a test module lost tests, or when the run skipped any.

A single total is the wrong gate. One module gaining tests hides another module losing them, and a file
that stops being collected - a bad import, a renamed fixture, a marker that no longer matches - still
leaves a green total behind. This compares a junit report against a committed per-file baseline, prints
the table it compared, and exits non-zero on a shortfall or on a skip.

Usage (from `backend/`, as the `postgres-suite` job runs it):

    pytest tests --junitxml=report.xml ...
    python scripts/test_count_gate.py --report report.xml --baseline tests/test-counts.json

A module that gains tests is fine and is reported as a positive delta: new tests are how a suite
grows. Losing one is not.
"""
from __future__ import annotations

import argparse
import json
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path


def module_name(case: ET.Element) -> str:
    """The test module a case belongs to: the last segment of its dotted classname."""
    classname = case.get("classname", "")
    return classname.split(".")[-1] or "<unknown>"


def read_report(report: Path) -> tuple[Counter, int, int]:
    root = ET.parse(report).getroot()
    suite = root.find("testsuite") if root.tag == "testsuites" else root
    if suite is None:
        raise SystemExit(f"{report}: no <testsuite> in the report")
    counts: Counter = Counter()
    skipped = 0
    for case in suite.iter("testcase"):
        counts[module_name(case)] += 1
        if case.find("skipped") is not None:
            skipped += 1
    return counts, sum(counts.values()), skipped


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", required=True, type=Path, help="junit xml from this run")
    parser.add_argument("--baseline", required=True, type=Path,
                        help="committed per-file counts (tests/test-counts.json)")
    parser.add_argument("--allow-skips", action="store_true",
                        help="report skips without failing (not used by the production-shape job)")
    args = parser.parse_args(argv)

    baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
    expected: dict[str, int] = baseline["files"]
    counts, total, skipped = read_report(args.report)

    width = max([len(name) for name in [*expected, *counts]] + [6])
    print(f"{'module':<{width}}  {'baseline':>8}  {'this run':>8}  {'delta':>6}")
    print("-" * (width + 28))
    shortfalls: list[str] = []
    for name in sorted(set(expected) | set(counts)):
        want = expected.get(name, 0)
        got = counts.get(name, 0)
        delta = got - want
        flag = ""
        if got < want:
            shortfalls.append(f"{name}: {want} -> {got} ({delta})")
            flag = "  SHORT"
        elif got > want:
            flag = "  new"
        print(f"{name:<{width}}  {want:>8}  {got:>8}  {delta:>+6}{flag}")
    print("-" * (width + 28))
    print(f"{'total':<{width}}  {baseline['total']:>8}  {total:>8}  {total - baseline['total']:>+6}")
    print(f"skipped: {skipped}")

    failed = False
    if shortfalls:
        failed = True
        print("\nThese modules collected fewer tests than the baseline:", file=sys.stderr)
        for line in shortfalls:
            print(f"  {line}", file=sys.stderr)
        print("A module that silently loses tests still leaves a green total behind; fix the "
              "collection or lower the baseline in the same commit that removes the tests.",
              file=sys.stderr)
    if skipped and not args.allow_skips:
        failed = True
        print(f"\n{skipped} test(s) skipped. This job exists to run everything: a skip here means a "
              f"test that never ran in the production shape.", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
