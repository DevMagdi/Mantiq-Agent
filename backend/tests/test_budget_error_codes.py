"""A budget refusal carries its own code; the route layer no longer reads the prose.

`app/api/v1/budget.py:_service_error` used to recover the translatable code by matching the message
text ("already covers that scope" -> budget_overlap, and so on). That made the message the contract:
rewording a refusal silently changed the code a screen showed, and any new refusal fell through to
the generic `budget_rule`. The code is now set where the rule is raised, and these tests hold both
ends: the raise sites name a code, the route passes it through untouched, and every code the service
can emit is one the frontend already translates.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from app.api.v1.budget import _service_error
from app.services import budget as budget_service

BACKEND = Path(__file__).resolve().parents[1]
BUDGET_TS = BACKEND.parent / "frontend" / "src" / "lib" / "budget.ts"
RAISE_SITES = ("app/services/budget.py", "app/services/po.py")


def _raise_sites() -> list[tuple[str, int, str]]:
    """(file, line, code) for every BudgetError/BudgetExceeded raise in the service layer."""
    found = []
    for relative in RAISE_SITES:
        path = BACKEND / relative
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Raise) or not isinstance(node.exc, ast.Call):
                continue
            func = node.exc.func
            name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
            if name not in {"BudgetError", "BudgetExceeded"}:
                continue
            code = next((kw.value.value for kw in node.exc.keywords
                         if kw.arg == "code" and isinstance(kw.value, ast.Constant)), None)
            found.append((relative, node.lineno, code))
    return found


def _frontend_codes() -> set[str]:
    source = BUDGET_TS.read_text(encoding="utf-8")
    block = re.search(r"KNOWN_ERRORS = new Set\(\[(.*?)\]\)", source, re.S)
    assert block, "KNOWN_ERRORS moved out of frontend/src/lib/budget.ts"
    return set(re.findall(r'"([a-z_]+)"', block.group(1)))


def test_every_raise_site_names_its_code():
    unnamed = [(f, line) for f, line, code in _raise_sites() if not code]
    assert not unnamed, f"a budget refusal with no code falls back silently: {unnamed}"


def test_every_code_the_service_can_raise_is_one_the_screen_translates():
    """The frontend map is the guard: a new code with no translation would show a generic sentence."""
    known = _frontend_codes()
    unknown = sorted({code for _, _, code in _raise_sites() if code} - known)
    assert not unknown, f"codes the service raises but the UI cannot translate: {unknown}"


def test_the_route_passes_the_carried_code_through_unchanged():
    error = _service_error(budget_service.BudgetError("a sentence nobody matched on", code="budget_overlap"))
    assert error.extra["code"] == "budget_overlap"
    assert str(error) == "a sentence nobody matched on"


def test_a_reworded_refusal_keeps_its_code():
    """The behaviour the substring matcher could not hold: prose changes, the code does not."""
    for prose in ("an envelope already covers that scope and period",
                  "this scope is taken for the period",
                  "overlap"):
        error = _service_error(budget_service.BudgetError(prose, code="budget_overlap"))
        assert error.extra["code"] == "budget_overlap"


def test_a_code_less_error_still_answers_with_the_generic_code():
    """An exception raised elsewhere with no code must not crash the route."""
    error = _service_error(budget_service.BudgetError("something the ledger refuses"))
    assert error.extra["code"] == "budget_rule"


@pytest.mark.parametrize("code", sorted({"budget_overlap", "budget_invalid_period",
                                         "budget_negative_amount", "budget_rule"}))
def test_each_code_reaches_the_client_unchanged(code):
    error = _service_error(budget_service.BudgetError("refused", code=code))
    assert error.extra["code"] == code
    assert error.status_code == 422


#: Codes the routes raise that the UI cannot translate yet. The frontend map is owned by another
#: agent; these five reach a screen as "Something went wrong. Try again." Reported, not fixed here.
#: The set is pinned: a sixth gap fails this test, and fixing one means deleting it from the set.
KNOWN_UI_GAPS = {
    "budget_override_unavailable",
    "budget_override_reason_required",
    "budget_override_amount_invalid",
    "budget_override_unknown_document",
    "budget_override_refused",
}

BUDGET_ROUTE = BACKEND / "app" / "api" / "v1" / "budget.py"


def _route_codes() -> set[str]:
    """Every code a budget route refuses with, which is where the override refusals live."""
    return set(re.findall(r'code="(budget[a-z_]*|requisition_[a-z_]*)"',
                          BUDGET_ROUTE.read_text(encoding="utf-8")))


def test_every_code_a_route_can_refuse_with_is_translated_or_a_known_gap():
    untranslated = _route_codes() - _frontend_codes()
    assert untranslated == KNOWN_UI_GAPS, (
        f"route codes the UI cannot translate changed: new {sorted(untranslated - KNOWN_UI_GAPS)}, "
        f"fixed {sorted(KNOWN_UI_GAPS - untranslated)} (remove a fixed one from KNOWN_UI_GAPS)"
    )
