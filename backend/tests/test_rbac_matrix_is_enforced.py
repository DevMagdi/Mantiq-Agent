"""The permission matrix must describe what the code actually enforces.

Three ways it drifted, all of them silent:
* a permission defined and never checked (a row a reader trusts that nothing enforces);
* a write route guarded only by a read permission (a read-only role could perform it);
* a route asking for a permission the matrix does not define (a typo that fails closed today and
  looks like a hole tomorrow).

This test reads the source, not a hand-maintained list, so a new route or a new permission is
covered the moment it is written.
"""
from __future__ import annotations

import ast
import pathlib
import re

from app.core.rbac import ALL_PERMISSIONS

API = pathlib.Path(__file__).resolve().parents[1] / "app" / "api" / "v1"
WRITE_METHODS = {"post", "put", "patch", "delete"}


def _routes():
    for path in sorted(API.glob("*.py")):
        src = path.read_text()
        tree = ast.parse(src)
        for node in tree.body:
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            verbs = []
            for dec in node.decorator_list:
                if isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute) \
                        and getattr(dec.func.value, "id", None) == "router":
                    verbs.append(dec.func.attr.lower())
            if not verbs:
                continue
            signature = ast.get_source_segment(src, node) or ""
            signature = signature.split(":\n")[0]
            perms = re.findall(r'require\(\s*((?:"[^"]+"\s*,?\s*)+)\)', signature)
            flat = [p for group in perms for p in re.findall(r'"([^"]+)"', group)]
            yield path.name, node.lineno, node.name, verbs, flat, src


def test_every_write_route_requires_a_write_permission():
    offenders = []
    for file, line, name, verbs, perms, _src in _routes():
        if not (set(verbs) & WRITE_METHODS):
            continue
        if not perms:
            continue  # public / token / webhook routes are covered by their own tests
        if all(perm.endswith(":read") for perm in perms):
            offenders.append(f"{file}:{line} {name} {'/'.join(verbs)} -> {perms}")
    assert not offenders, "a write route is guarded only by read permissions:\n" + "\n".join(offenders)


def test_every_permission_a_route_asks_for_exists_in_the_matrix():
    unknown = set()
    for _file, _line, _name, _verbs, perms, _src in _routes():
        unknown |= {perm for perm in perms if perm not in ALL_PERMISSIONS}
    assert not unknown, f"routes ask for permissions the matrix does not define: {sorted(unknown)}"


def test_every_permission_in_the_matrix_is_enforced_somewhere():
    """A permission nobody checks is a row that reads as a control and is not one."""
    app = pathlib.Path(__file__).resolve().parents[1] / "app"
    sources = "\n".join(p.read_text() for p in app.rglob("*.py") if p.name != "rbac.py")
    unenforced = [perm for perm in ALL_PERMISSIONS if f'"{perm}"' not in sources]
    assert not unenforced, (
        "these permissions are defined in the matrix and referenced nowhere in the code, so nothing "
        f"enforces them: {sorted(unenforced)}"
    )
