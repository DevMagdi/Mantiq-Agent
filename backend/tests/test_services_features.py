"""The feature-flag resolver on its own, not through the screen that happens to call it.

`app/services/features.py` decides whether a gated capability may be used: the deployment switch in
settings AND the tenant flag must both say yes. It was covered only transitively — by API tests that
turned the flags on globally in conftest — so the "why is this off" half was never tested at all.

These are the four states the resolver exists to keep apart, plus the validation that stops a typo
from silently disabling a control.
"""
from __future__ import annotations

import pytest

from app.core.config import settings
from app.db.models.entities import Tenant
from app.services import features


def _tenant(flags: dict | None = None) -> Tenant:
    return Tenant(id="t1", name="Nile", slug="nile", settings={"features": flags} if flags else {})


@pytest.fixture
def operator_on(monkeypatch):
    for attribute in ("whatsapp_enabled", "voice_ai_enabled", "voice_assistant_enabled"):
        monkeypatch.setattr(settings, attribute, True)


def test_both_layers_must_agree(operator_on, monkeypatch):
    assert features.is_enabled(_tenant(), "whatsapp") is True
    assert features.is_enabled(_tenant({"whatsapp": False}), "whatsapp") is False
    monkeypatch.setattr(settings, "whatsapp_enabled", False)
    assert features.is_enabled(_tenant(), "whatsapp") is False, "an operator switch must win"


def test_a_tenant_cannot_switch_on_what_the_operator_turned_off(operator_on, monkeypatch):
    monkeypatch.setattr(settings, "voice_ai_enabled", False)
    assert features.is_enabled(_tenant({"voice_ai_calls": True}), "voice_ai_calls") is False


def test_the_screen_is_told_which_layer_said_no(operator_on, monkeypatch):
    rows = {row["key"]: row for row in features.describe(_tenant({"whatsapp": False}))}
    assert rows["whatsapp"]["enabled"] is False
    assert rows["whatsapp"]["reason"] == "disabled_by_tenant"
    assert rows["whatsapp"]["global_allowed"] is True
    monkeypatch.setattr(settings, "whatsapp_enabled", False)
    rows = {row["key"]: row for row in features.describe(_tenant())}
    assert rows["whatsapp"]["reason"] == "disabled_by_operator"


def test_an_unknown_flag_is_refused_rather_than_stored(operator_on):
    tenant = _tenant()
    with pytest.raises(ValueError) as raised:
        features.apply(tenant, {"whatsap": True})
    assert "Unknown feature flag" in str(raised.value)
    assert tenant.settings == {}, "a typo must not reach the stored settings"


def test_a_non_boolean_is_refused(operator_on):
    with pytest.raises(ValueError):
        features.apply(_tenant(), {"whatsapp": "yes"})


def test_asking_for_an_unknown_flag_by_name_raises(operator_on):
    with pytest.raises(KeyError):
        features.is_enabled(_tenant(), "nope")


def test_a_stored_non_boolean_is_ignored_rather_than_trusted(operator_on):
    """Old rows or a hand-edited settings blob must not turn a feature on with a string."""
    tenant = _tenant({"whatsapp": "false"})
    assert features.tenant_flags(tenant)["whatsapp"] is features.DEFAULT_FLAGS["whatsapp"]
