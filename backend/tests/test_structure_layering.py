"""The layering the architecture doc promises, held by a test instead of by habit.

`docs/ARCHITECTURE.md` puts the HTTP surface in ``app/api`` and the business rules in
``app/services``, and says services carry no HTTP concerns. Two service modules imported
``app.api.ws.publish``, so the service layer could not be imported without FastAPI's WebSocket
router, and a service call dragged a route module into its dependency graph. The publish helper now
lives beside the event bus in ``app/services/events.py``; these tests keep the arrow pointing one way
and keep a single publish path.
"""
from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

from app.api import ws
from app.services import events

BACKEND = Path(__file__).resolve().parents[1]
SERVICES = BACKEND / "app" / "services"


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
        elif isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
    return found


def test_no_service_module_imports_the_api_layer():
    offenders = {}
    for path in sorted(SERVICES.rglob("*.py")):
        api_imports = sorted(
            module for module in _imported_modules(path)
            if module == "app.api" or module.startswith("app.api.")
        )
        if api_imports:
            offenders[path.name] = api_imports
    assert not offenders, f"services must not import the API layer: {offenders}"


def test_the_service_layer_imports_without_the_api_package():
    """A service import must not pull in the route modules, even transitively."""
    code = (
        "import sys; import app.services.common, app.services.extraction; "
        "print(any(m == 'app.api' or m.startswith('app.api.') for m in sys.modules))"
    )
    result = subprocess.run([sys.executable, "-c", code], cwd=BACKEND, capture_output=True, text=True,
                            timeout=120)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "False", "importing a service module loaded the API package"


def test_publish_hands_the_event_to_the_bus(monkeypatch):
    seen: list[tuple[str, str, dict]] = []
    monkeypatch.setattr(events.bus, "publish_soon", lambda tenant, event, payload: seen.append(
        (tenant, event, payload)))
    events.publish("tenant-1", "offer.extracted", {"rfq_id": "r1"})
    assert seen == [("tenant-1", "offer.extracted", {"rfq_id": "r1"})]


def test_the_same_event_published_twice_is_delivered_twice(monkeypatch):
    """Double-fire: a retried send must not be swallowed by the publish helper."""
    seen: list[str] = []
    monkeypatch.setattr(events.bus, "publish_soon", lambda tenant, event, payload: seen.append(event))
    events.publish("tenant-1", "notification.created", {"id": "n1"})
    events.publish("tenant-1", "notification.created", {"id": "n1"})
    assert seen == ["notification.created", "notification.created"]


def test_publish_outside_a_running_loop_is_a_no_op():
    """Sync service code can publish with no event loop: it must not raise."""
    events.publish("tenant-1", "offer.extracted", {"rfq_id": "r1"})


def test_there_is_exactly_one_publish_path():
    """The hub keeps its own broadcast; it must not grow a second fire-and-forget wrapper."""
    assert not hasattr(ws, "publish"), "app.api.ws.publish came back — use app.services.events.publish"
    assert callable(events.publish)


def test_no_service_module_imports_the_agent_package():
    """The policy engine and the guardrails are domain rules the agent orchestrates, not the reverse.

    They lived in `app/agents/`, which the services they guard import back, so the arrow pointed both
    ways at package level. Moving them to `app/services/` leaves `app/agents/` as orchestration that
    depends on the rules, which is the direction the architecture claims.
    """
    offenders = {}
    for path in sorted(SERVICES.rglob("*.py")):
        agent_imports = sorted(
            module for module in _imported_modules(path)
            if module == "app.agents" or module.startswith("app.agents.")
        )
        if agent_imports:
            offenders[path.name] = agent_imports
    assert not offenders, f"services must not import the agent package: {offenders}"


def test_the_rules_a_service_needs_live_in_the_service_layer():
    from app.services import guardrails, policy_engine

    assert callable(policy_engine.evaluate_outgoing)
    assert callable(guardrails.wrap_untrusted)


CORE = BACKEND / "app" / "core"


def test_the_core_package_does_not_import_the_data_or_service_layer():
    """`app/core` is the primitives every other layer may use: config, errors, tokens, rate limits.

    Two modules there reached into the ORM — `core/audit.py` wrote AuditLog rows and walked hash
    chains, `core/crypto.py` read and wrote the tenant's wrapped key on the Tenant row — so core
    could not be imported without the model graph, and the package arrow pointed both ways (db
    imports core.config). Both are database work and now live in app/services.
    """
    offenders = {}
    for path in sorted(CORE.rglob("*.py")):
        imports = sorted(module for module in _imported_modules(path)
                         if module.split(".")[:2] in (["app", "db"], ["app", "services"]))
        if imports:
            offenders[path.name] = imports
    assert not offenders, f"app/core must not import the data or service layer: {offenders}"
