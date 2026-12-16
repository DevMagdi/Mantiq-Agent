"""Nothing in the app or the tests imports a module that a current Python removed.

`asyncore` and `smtpd` were removed in Python 3.12. The suite used both to stand up a local SMTP server,
so on 3.12 it could not even be collected - and a module that cannot import is the first sign the code
underneath has the same dependency. This test walks every import in `app/` and `tests/` and fails on any
module from the removed list, so the guard holds on every interpreter, not just the one CI happens to use.
"""
from __future__ import annotations

import ast
from pathlib import Path

REMOVED_IN_312 = {
    "asyncore", "asynchat", "smtpd", "distutils", "imp", "cgi", "cgitb", "crypt", "imghdr",
    "mailcap", "msilib", "nis", "nntplib", "ossaudiodev", "pipes", "sndhdr", "spwd", "sunau",
    "telnetlib", "uu", "xdrlib", "lib2to3", "chunk", "audioop",
}

ROOT = Path(__file__).resolve().parents[1]


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.add(node.module.split(".")[0])
    return names


def test_no_module_imports_something_python_312_removed():
    offenders: list[str] = []
    scanned = 0
    for folder in ("app", "tests"):
        for path in (ROOT / folder).rglob("*.py"):
            scanned += 1
            for name in _imports(path) & REMOVED_IN_312:
                offenders.append(f"{path.relative_to(ROOT)} imports {name}")
    assert scanned > 50, f"only {scanned} files scanned; the walk is not finding the source"
    assert not offenders, "modules removed in Python 3.12 are still imported: " + "; ".join(offenders)
