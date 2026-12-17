"""The layering the architecture doc promises, held by a test instead of by habit.

`docs/ARCHITECTURE.md` puts the HTTP surface in ``app/api``, the business rules in ``app/services``
and the primitives in ``app/core``, and says the arrows point one way. Each of those three rules was
broken in the tree at some point: services imported ``app.api.ws.publish``, the policy engine and the
LLM client lived in ``app/agents`` which the services they guard import back, and ``app/core``
imported the ORM models. These tests sweep every module in the package rather than spot-checking, and
they resolve relative and aliased imports, because a test that only recognises the spelling it was
written against protects nothing.

The first version of this file compared `ast.ImportFrom.module` against the literal string
"app.api": `from ..api import ws` reports module "api" with level 2, and `from app import api`
reports module "app" with the name "api", so both walked straight through a green test. The resolver
below is tested against every one of those forms.
"""
from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
from pathlib import Path

from app.api import ws
from app.services import events

BACKEND = Path(__file__).resolve().parents[1]
APP = BACKEND / "app"
SERVICES = APP / "services"
CORE = APP / "core"


def module_path(path: Path) -> str:
    """`app/services/common.py` -> `app.services.common`; a package `__init__` maps to its package."""
    parts = list(path.relative_to(BACKEND).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def imported_modules(path: Path, source: str | None = None) -> set[str]:
    """Every absolute module a file imports, with relative levels and aliases resolved.

    `from ..api import ws` in `app/services/x.py` is `app.api.ws`; `from app import api` is
    `app.api`; `import app.api.ws as w` is `app.api.ws`.
    """
    tree = ast.parse(source if source is not None else path.read_text(encoding="utf-8"))
    package = module_path(path).split(".")[:-1]
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            base: list[str] = []
            if node.level:
                # level 1 is this module's package, level 2 its parent, and so on.
                base = package[: len(package) - (node.level - 1)]
            if node.module:
                base = base + node.module.split(".")
            if base:
                found.add(".".join(base))
            for alias in node.names:
                if alias.name != "*" and base:
                    found.add(".".join([*base, alias.name]))
    return found


def _into(directory: Path, prefixes: tuple[str, ...]) -> dict[str, list[str]]:
    """Modules under `directory` that import any of `prefixes`, with what they imported."""
    offenders: dict[str, list[str]] = {}
    for path in sorted(directory.rglob("*.py")):
        hits = sorted(m for m in imported_modules(path)
                      if any(m == prefix or m.startswith(prefix + ".") for prefix in prefixes))
        if hits:
            offenders[str(path.relative_to(BACKEND))] = hits
    return offenders


# ------------------------------------------------------------------ the resolver itself
def test_the_resolver_sees_every_spelling_of_the_same_import():
    """The hole the first version had: relative, package-name and aliased forms."""
    path = SERVICES / "example.py"
    cases = {
        "from app.api.ws import publish": {"app.api.ws", "app.api.ws.publish"},
        "import app.api.ws": {"app.api.ws"},
        "import app.api.ws as w": {"app.api.ws"},
        "from app import api": {"app", "app.api"},
        "from app.api import ws as hub": {"app.api", "app.api.ws"},
        "from ..api import ws": {"app.api", "app.api.ws"},
        "from ..api.ws import publish": {"app.api.ws", "app.api.ws.publish"},
        "from . import common": {"app.services", "app.services.common"},
        "from app.services import numbers": {"app.services", "app.services.numbers"},
    }
    for source, expected in cases.items():
        assert imported_modules(path, source) == expected, source


# ------------------------------------------------------------------ the three rules
def test_no_service_module_imports_the_api_layer():
    offenders = _into(SERVICES, ("app.api",))
    assert not offenders, f"services must not import the API layer: {offenders}"


def test_no_service_module_names_the_api_or_agent_package_in_a_string():
    """An import can be spelled as a string, and the AST scan cannot see it.

    `importlib.import_module("app.api.ws")`, `__import__("app.api.ws")` and a `"app.api.ws:publish"`
    plugin path all load the module without an import statement. Nothing in the tree does this
    today; the scan is here so that it cannot start without a red test.
    """
    offenders = {}
    for path in sorted(SERVICES.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        hits = sorted(set(re.findall(r"""["'](app\.(?:api|agents)[\w.]*)""", source)))
        if hits:
            offenders[str(path.relative_to(BACKEND))] = hits
    assert not offenders, f"a service names the API or agent package in a string: {offenders}"


def test_no_service_module_imports_the_agent_package():
    """The policy engine, the guardrails and the LLM client are rules services use, not orchestration."""
    offenders = _into(SERVICES, ("app.agents",))
    assert not offenders, f"services must not import the agent package: {offenders}"


def test_the_core_package_does_not_import_the_data_or_service_layer():
    offenders = _into(CORE, ("app.db", "app.services"))
    assert not offenders, f"app/core must not import the data or service layer: {offenders}"


def test_every_service_module_imports_without_the_api_package():
    """The sweep, in a fresh interpreter: importing each service module must not load app.api."""
    code = r"""
import importlib, json, pkgutil, sys
import app.services

leaks, failures = {}, {}
for info in pkgutil.iter_modules(app.services.__path__, "app.services."):
    before = set(sys.modules)
    try:
        importlib.import_module(info.name)
    except Exception as exc:  # a module that cannot import on its own is reported, not hidden
        failures[info.name] = f"{type(exc).__name__}: {exc}"
    new = {m for m in set(sys.modules) - before if m == "app.api" or m.startswith("app.api.")}
    if new:
        leaks[info.name] = sorted(new)
print(json.dumps({"leaks": leaks, "failures": failures,
                  "modules": len(list(pkgutil.iter_modules(app.services.__path__)))}))
"""
    result = subprocess.run([sys.executable, "-c", code], cwd=BACKEND, capture_output=True, text=True,
                            timeout=180)
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout.strip().splitlines()[-1])
    assert report["modules"] > 40, f"the sweep found only {report['modules']} service modules"
    assert report["failures"] == {}, f"a service module could not be imported on its own: {report['failures']}"
    assert report["leaks"] == {}, f"importing these service modules loaded the API package: {report['leaks']}"


# ------------------------------------------------------------------ the publish path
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


def test_the_rules_a_service_needs_live_in_the_service_layer():
    from app.services import guardrails, policy_engine

    assert callable(policy_engine.evaluate_outgoing)
    assert callable(guardrails.wrap_untrusted)
