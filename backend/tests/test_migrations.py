"""The migration chain has one head, and this branch's revisions sit in it in order.

Two agents adding migrations in the same night is how a repository ends up with two heads and a deploy
that fails on `alembic upgrade head`. This pins the shape of the chain without running it, so the failure
is a test rather than a deploy.
"""
from __future__ import annotations

import ast
from pathlib import Path

VERSIONS = Path(__file__).resolve().parents[1] / "migrations" / "versions"


def _revisions() -> dict[str, str | None]:
    found: dict[str, str | None] = {}
    for path in sorted(VERSIONS.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        revision = None
        down = None
        for node in tree.body:
            if not isinstance(node, ast.AnnAssign) or not isinstance(node.target, ast.Name):
                continue
            value = node.value
            if node.target.id == "revision" and isinstance(value, ast.Constant):
                revision = value.value
            elif node.target.id == "down_revision":
                down = value.value if isinstance(value, ast.Constant) else None
        assert revision, f"{path.name} has no revision id"
        assert revision not in found, f"duplicate revision id {revision} in {path.name}"
        found[revision] = down
    return found


def test_the_chain_has_exactly_one_head():
    revisions = _revisions()
    assert len(revisions) > 25, f"only {len(revisions)} revisions found; the walk is not finding them"
    referenced = {down for down in revisions.values() if down}
    heads = [rev for rev in revisions if rev not in referenced]
    assert len(heads) == 1, f"more than one migration head: {sorted(heads)}"


def test_every_revision_links_to_a_revision_that_exists():
    revisions = _revisions()
    missing = {down for down in revisions.values() if down and down not in revisions}
    assert not missing, f"down_revision points at a revision that is not in the tree: {sorted(missing)}"
    roots = [rev for rev, down in revisions.items() if not down]
    assert len(roots) == 1, f"more than one root revision: {roots}"


def test_the_email_and_outbox_revisions_follow_their_predecessors():
    revisions = _revisions()
    assert revisions.get("0028_purchase_order_sending") == "0027_tenant_email_config"
    assert revisions.get("0029_outbox_last_error") == "0028_purchase_order_sending"
