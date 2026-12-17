"""No source file carries a merge-conflict marker.

A marker that lands inside a docstring or a comment compiles, imports and passes every test
in this suite, so nothing goes red while a file carries two versions of the same sentence.
That is exactly what happened to ``app/services/rfq.py``: ``<<<<<<< HEAD`` sat in a
docstring for several commits and the only symptom was that the module documented itself
twice. The markers are never legitimate code, so the check is textual and runs over every
Python file the deployment ships.
"""

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MARKERS = ("<<<<<<< ", ">>>>>>> ")
SCANNED = ("app", "migrations", "scripts", "tests")


def _python_files() -> list[Path]:
    files: list[Path] = []
    for folder in SCANNED:
        base = ROOT / folder
        if base.exists():
            files.extend(sorted(base.rglob("*.py")))
    return files


def test_no_python_file_carries_a_conflict_marker() -> None:
    offenders: list[str] = []
    for path in _python_files():
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if line.startswith(MARKERS):
                offenders.append(f"{path.relative_to(ROOT)}:{number}: {line[:60]}")
    assert not offenders, "merge-conflict markers in shipped source:\n" + "\n".join(offenders)


def test_the_scan_actually_reads_files() -> None:
    # A guard that scans nothing passes forever. This is the positive control: the file the
    # markers were found in has to be in the set.
    assert any(path.name == "rfq.py" and path.parent.name == "services" for path in _python_files())


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__]))
