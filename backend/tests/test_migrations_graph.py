"""The migration graph must have exactly one head, and no two files may claim the same slot.

Two branches that each add a migration numbered off the same parent do not conflict in git: they are
different files with different names, so the merge is clean. The tree then has two heads, alembic
refuses to upgrade, and every test that touches the schema errors before it asserts anything - a run
that reports 45 percent errors and not one failing assertion to point at. The database caught that
one, and it should have been caught here.

The check runs at import, before the harness migrates anything, because that is the whole point: on a
broken graph the session fixture fails first and every test in the suite reports the same alembic
error. Here it reports which two files collided, while the rest of the run has not started.
"""
from __future__ import annotations

import ast
from collections import defaultdict
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

BACKEND = Path(__file__).resolve().parents[1]
VERSIONS = BACKEND / "migrations" / "versions"


def _declared(path: Path) -> tuple[str | None, object]:
    """The `revision` and `down_revision` a migration declares, read without importing it.

    Read from the source rather than through alembic, so a duplicate revision id is reported as a
    duplicate instead of whatever alembic raises while building its map.
    """
    found: dict[str, object] = {}
    for node in ast.parse(path.read_text()).body:
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
            name, value = node.target.id, node.value
        elif (isinstance(node, ast.Assign) and len(node.targets) == 1
              and isinstance(node.targets[0], ast.Name)):
            name, value = node.targets[0].id, node.value
        else:
            continue
        if name in {"revision", "down_revision"}:
            found[name] = ast.literal_eval(value)
    return found.get("revision"), found.get("down_revision")  # type: ignore[return-value]


def _migrations() -> list[Path]:
    return sorted(path for path in VERSIONS.glob("*.py") if path.name != "__init__.py")


def _missing_revisions() -> list[str]:
    return [path.name for path in _migrations() if not _declared(path)[0]]


def _duplicate_revisions() -> dict[str, list[str]]:
    by_revision: dict[str, list[str]] = defaultdict(list)
    for path in _migrations():
        revision, _down = _declared(path)
        if revision:
            by_revision[revision].append(path.name)
    return {revision: names for revision, names in by_revision.items() if len(names) > 1}


def _branches() -> dict[str, list[str]]:
    """Migrations hanging off the same parent.

    A merge revision legitimately declares several parents; what is never right is two migrations
    hanging off the same one, because that is what leaves the tree with two heads.
    """
    by_parent: dict[str, list[str]] = defaultdict(list)
    for path in _migrations():
        revision, down = _declared(path)
        if revision is None:
            continue
        parents = down if isinstance(down, (tuple, list)) else (down,)
        for parent in parents:
            if parent is not None:
                by_parent[str(parent)].append(path.name)
    return {parent: names for parent, names in by_parent.items() if len(names) > 1}


def _heads() -> tuple[list[str], str]:
    """The graph's heads, and alembic's own complaint if it cannot even build the map."""
    config = Config(str(BACKEND / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND / "migrations"))
    try:
        return list(ScriptDirectory.from_config(config).get_heads()), ""
    except Exception as exc:  # noqa: BLE001 - any failure here means the graph cannot be walked
        return [], str(exc)


def _problems() -> list[str]:
    found: list[str] = []
    if missing := _missing_revisions():
        found.append(f"these migrations declare no revision, so alembic cannot place them: {missing}")
    if duplicates := _duplicate_revisions():
        found.append(
            "two migration files claim the same revision id, and alembic cannot tell them apart: "
            f"{duplicates}"
        )
    if branches := _branches():
        found.append(
            "two migrations hang off the same parent, so the graph branches and needs a merge "
            f"revision before it can have one head: {branches}"
        )
    heads, complaint = _heads()
    if complaint:
        found.append(f"alembic cannot walk the migration graph: {complaint}")
    elif len(heads) != 1:
        found.append(
            f"the migration graph has {len(heads)} heads {heads}. A second head means two branches "
            "each added a migration off the same parent; alembic refuses to upgrade, and every test "
            "that touches the schema errors before it asserts anything."
        )
    return found


def test_the_migration_graph_is_linear() -> None:
    """The same check that runs at import, as a test so a green run shows it was made."""
    problems = _problems()
    assert not problems, "\n".join(problems)


def test_the_migration_directory_is_the_one_being_checked() -> None:
    files = _migrations()
    assert len(files) > 30, f"only {len(files)} migration files found under {VERSIONS}"


def test_the_graph_has_exactly_one_head() -> None:
    heads, complaint = _heads()
    assert not complaint, complaint
    assert len(heads) == 1, f"expected one head, found {len(heads)}: {heads}"


def test_no_two_migrations_share_a_revision_or_a_parent() -> None:
    assert not _duplicate_revisions(), (
        f"duplicate revision ids: {_duplicate_revisions()}")
    assert not _branches(), f"two migrations hang off one parent: {_branches()}"


# The point of this module is to fail before anything else runs. On a graph with two heads the
# session fixture cannot migrate, so every test in the suite reports the same alembic error and none
# of them says which two files collided. This does.
_AT_IMPORT = _problems()
if _AT_IMPORT:
    raise AssertionError("the migration graph is broken:\n  " + "\n  ".join(_AT_IMPORT))
