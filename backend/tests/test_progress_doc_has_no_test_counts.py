"""docs/PROGRESS.md must not claim a test count.

The status file said "813 tests, 0 failures" and "ruff check app tests # clean" while the suite was
running 982 tests and ruff reported three errors. Nobody caught it, because a number written into a
document is not checked by anything and does not move when the code does.

The rule this test enforces: the status file names the command that produces the numbers and lets the
command print them. A count in prose is a claim that will be wrong by the next phase.
"""
from __future__ import annotations

import re
from pathlib import Path

DOC = Path(__file__).resolve().parents[2] / "docs" / "PROGRESS.md"

# "813 tests", "89 frontend tests", "28 specs", "982 passed" - a count attached to a test noun.
COUNT_CLAIM = re.compile(r"\b\d{2,4}\s+(?:backend\s+|frontend\s+|unit\s+)?(?:tests|specs|journeys)\b", re.IGNORECASE)


def test_progress_doc_names_commands_instead_of_counting_tests():
    text = DOC.read_text(encoding="utf-8")
    claims = COUNT_CLAIM.findall(text)
    assert not claims, (
        "docs/PROGRESS.md states test counts, which go stale silently: "
        f"{claims}. Name the command that prints the count instead."
    )


def test_progress_doc_still_lists_the_verification_commands():
    """The other half of the rule: no counts means the commands must be there to run."""
    text = DOC.read_text(encoding="utf-8")
    for command in ("pytest tests", "ruff check app tests", "npm run typecheck", "npm run e2e"):
        assert command in text, f"docs/PROGRESS.md no longer tells a reader to run: {command}"
