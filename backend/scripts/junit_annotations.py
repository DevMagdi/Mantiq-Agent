"""Emit one GitHub Actions error annotation per failing or erroring test in a JUnit report.

A red run's public record is its check-run annotations. The job log and its step fragments are not
downloadable without a session, so a pytest job that fails otherwise says only "Process completed with
exit code 1" and the test that failed cannot be named from CI at all: the two reds that prompted
this had to be reproduced locally for that reason alone. The run already writes a JUnit report
(`--junitxml=report.xml` on the pytest step); this turns every failure and error in it into an
`::error` workflow command carrying the file, the test id and the first line of the message, the way
the browser job's Playwright step annotates its own failures.

It reports, and it never decides. The step that runs it is `if: always()` with `continue-on-error`, and
this exits 0 whatever it finds, including when there is no report at all: a job that died before pytest
ran has nothing to annotate, and saying nothing is the right thing to say.
"""
from __future__ import annotations

import argparse
import os
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

#: The children of a <testcase> that make it a red one, in the order they are worth reporting.
FAILURE_KINDS = ("failure", "error")

#: GitHub surfaces at most ten error annotations per step. A suite that fails in more places than
#: that would lose the rest silently, so the tenth names what is left instead of one more test.
MAX_ANNOTATIONS = 10


def escape_data(text: str) -> str:
    """Escape a workflow-command body: GitHub reads %, CR and LF there."""
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def escape_property(text: str) -> str:
    """Escape a workflow-command property: the body escapes, plus the characters that separate them."""
    return escape_data(text).replace(":", "%3A").replace(",", "%2C")


def repo_prefix() -> str:
    """The path from the checkout root to the directory pytest ran in, with a trailing slash.

    The report names a test relative to the directory the run started in (`tests/test_x.py`), while an
    annotation's `file` is relative to the repository root (`backend/tests/test_x.py`). Without the
    prefix the annotation points at a path that does not exist, and a reader follows a dead link.
    """
    workspace = os.environ.get("GITHUB_WORKSPACE")
    if not workspace:
        return ""
    try:
        relative = Path.cwd().resolve().relative_to(Path(workspace).resolve())
    except ValueError:
        return ""
    return "" if str(relative) == "." else f"{relative.as_posix()}/"


def test_file(case: ET.Element, prefix: str = "") -> str:
    """The test's file. pytest writes it on the case; the dotted classname is the fallback."""
    named = case.get("file")
    if named:
        return f"{prefix}{named}"
    classname = case.get("classname", "")
    return f"{prefix}{classname.replace('.', '/')}.py" if classname else ""


def test_id(case: ET.Element, prefix: str = "") -> str:
    """`tests/test_x.py::test_y[param]`, which is what a person pastes to reproduce the failure."""
    path = test_file(case, prefix)
    name = case.get("name", "")
    return f"{path}::{name}" if path else name


def first_line(text: str) -> str:
    """The first non-empty line of a message or a traceback."""
    for line in (text or "").splitlines():
        if line.strip():
            return line.strip()
    return ""


def red_outcome(case: ET.Element) -> tuple[str, ET.Element] | None:
    """The failure or error element of a case, or None when it passed or was skipped."""
    for kind in FAILURE_KINDS:
        element = case.find(kind)
        if element is not None:
            return kind, element
    return None


def red_cases(report: Path) -> list[tuple[str, str, str, str]]:
    """(file, line, test id, first line of the message) for every failing or erroring test."""
    root = ET.parse(report).getroot()
    prefix = repo_prefix()
    found = []
    for case in root.iter("testcase"):
        red = red_outcome(case)
        if red is None:
            continue
        kind, element = red
        message = (first_line(element.get("message", "")) or first_line(element.text or "")
                   or kind)
        found.append((test_file(case, prefix), case.get("line", ""),
                      test_id(case, prefix), message))
    return found


def command(path: str, line: str, title: str, message: str) -> str:
    """One `::error` workflow command."""
    properties = []
    if path:
        properties.append(f"file={escape_property(path)}")
    if line:
        properties.append(f"line={escape_property(line)}")
    properties.append(f"title={escape_property(title)}")
    return f"::error {','.join(properties)}::{escape_data(message)}"


def annotations(report: Path) -> list[str]:
    """One `::error` per failing or erroring test, in report order, within GitHub's ten per step."""
    found = red_cases(report)
    if len(found) <= MAX_ANNOTATIONS:
        return [command(*case) for case in found]
    kept = found[:MAX_ANNOTATIONS - 1]
    rest = [case[2] for case in found[MAX_ANNOTATIONS - 1:]]
    summary = (f"{len(rest)} more tests failed and are not annotated one by one, because GitHub "
               f"shows at most {MAX_ANNOTATIONS} error annotations per step: {', '.join(rest)}")
    return [*(command(*case) for case in kept),
            command("", "", f"{len(rest)} more failing tests", summary)]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, default=Path("report.xml"),
                        help="the JUnit XML the pytest step wrote (default: report.xml)")
    args = parser.parse_args(argv)

    # Inert on purpose when there is nothing to read: a job that failed before pytest ran, or a step
    # that never asked for a report, must not produce an annotation about a file that is not there.
    if not args.report.is_file():
        return 0
    try:
        commands = annotations(args.report)
    except ET.ParseError as exc:
        # A report that cannot be read is worth saying once, and it is still not a verdict: the job's
        # own step already carries the failure this file was meant to describe.
        print(f"::warning file={escape_property(str(args.report))}::"
              f"the JUnit report could not be parsed, so no test is named from it: {exc}")
        return 0
    for emitted in commands:
        print(emitted)
    return 0


if __name__ == "__main__":
    sys.exit(main())
