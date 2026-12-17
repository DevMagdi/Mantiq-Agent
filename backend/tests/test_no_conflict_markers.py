"""No source file carries a merge-conflict marker.

A marker that lands inside a docstring or a comment compiles, imports and passes every test
in this suite, so nothing goes red while a file carries two versions of the same sentence.
That is exactly what happened to ``app/services/rfq.py``: ``<<<<<<< HEAD`` sat in a
docstring for several commits and the only symptom was that the module documented itself
twice. The markers are never legitimate code, so the check is textual and runs over every
Python file the deployment ships.
"""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
# Matched against the stripped line, not the raw one: git writes markers at column 0, but a marker
# pasted into an indented docstring or a nested block keeps its text and loses its column, and that
# is exactly the case that sat in app/services/rfq.py.
MARKER = re.compile(r"^(?:<{7}|>{7})(?:\s|$)")
SCANNED = ("app", "migrations", "scripts", "tests")


def _python_files() -> list[Path]:
    files: list[Path] = []
    for folder in SCANNED:
        base = ROOT / folder
        if base.exists():
            files.extend(sorted(base.rglob("*.py")))
    return files


def markers_in(path: Path) -> list[tuple[int, str]]:
    """Every conflict marker in a file, indented or not."""
    return [
        (number, line)
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1)
        if MARKER.match(line.strip())
    ]


def test_no_python_file_carries_a_conflict_marker() -> None:
    offenders: list[str] = []
    for path in _python_files():
        for number, line in markers_in(path):
            offenders.append(f"{path.relative_to(ROOT)}:{number}: {line.strip()[:60]}")
    assert not offenders, "merge-conflict markers in shipped source:\n" + "\n".join(offenders)


def test_a_marker_at_column_zero_is_found(tmp_path: Path) -> None:
    planted = tmp_path / "planted.py"
    planted.write_text("def f():\n    pass\n<<<<<<< HEAD\n    x = 1\n=======\n    x = 2\n>>>>>>> other\n", encoding="utf-8")
    # The opening and closing markers are unambiguous; a bare `=======` is not, because a docstring
    # can underline a heading with it, so the scan does not treat it as a marker on its own.
    assert [number for number, _ in markers_in(planted)] == [3, 7]


def test_an_indented_marker_is_found(tmp_path: Path) -> None:
    # The shape that was actually in the source: a marker inside an indented docstring, which
    # compiles and therefore never went red.
    planted = tmp_path / "planted.py"
    planted.write_text(
        "def f():\n"
        '    """Doc.\n'
        "\n"
        "    <<<<<<< HEAD\n"
        "    the first version of the sentence\n"
        "    =======\n"
        "    the second version\n"
        "    >>>>>>> other\n"
        '    """\n',
        encoding="utf-8",
    )
    assert [number for number, _ in markers_in(planted)] == [4, 8]


def test_the_scan_actually_reads_files() -> None:
    # A guard that scans nothing passes forever. This is the positive control: the file the
    # markers were found in has to be in the set.
    assert any(path.name == "rfq.py" and path.parent.name == "services" for path in _python_files())


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__]))
