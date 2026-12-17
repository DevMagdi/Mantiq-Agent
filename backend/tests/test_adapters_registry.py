"""The adapter factory on its own, not through whichever provider an API test happened to configure.

`app/adapters/registry.py:build` was a 200-line if-ladder over provider names: every branch was
independently meaningful, and none of them had a test that called it directly. The branches are now
one builder per adapter behind `_BUILDERS`, which makes the table itself testable: every name the
rest of the app asks for resolves, an unknown name fails the same way it always did, and a fake
selection in a real deployment is refused with the variable named.
"""
from __future__ import annotations

import pytest

from app.adapters import registry as adapter_registry
from app.core.config import settings
from app.core.providers import ProviderNotConfigured

#: The adapters the application asks the registry for. A new one has to be added here on purpose.
EXPECTED = {"email", "whatsapp", "sms", "telephony", "ocr", "stt", "search", "erp", "fx",
            "payment", "storage"}


def test_the_registry_builds_every_adapter_the_app_asks_for():
    assert set(adapter_registry._BUILDERS) == EXPECTED


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_each_builder_returns_a_client(name):
    client = adapter_registry.build(name)
    assert client is not None
    assert hasattr(client, "name") or client.__class__.__name__.endswith(("Provider", "Connector",
                                                                          "Gateway", "Storage"))


def test_an_unknown_adapter_fails_the_way_it_always_did():
    with pytest.raises(KeyError) as raised:
        adapter_registry.build("nope")
    assert raised.value.args == ("Unknown adapter: nope",)


@pytest.mark.parametrize("name", ["email", "whatsapp", "sms", "telephony", "ocr", "stt", "payment"])
def test_a_fake_selection_is_refused_in_a_real_deployment(monkeypatch, name):
    """The rule the factory exists for: no silent fake in staging or production."""
    monkeypatch.setattr(settings, "app_env", "prod")
    monkeypatch.setattr(settings, "allow_fake_providers", False)
    monkeypatch.setattr(settings, "email_provider", "fake")
    monkeypatch.setattr(settings, "whatsapp_provider", "fake")
    monkeypatch.setattr(settings, "sms_provider", "fake")
    monkeypatch.setattr(settings, "telephony_provider", "fake")
    monkeypatch.setattr(settings, "ocr_provider", "fake")
    monkeypatch.setattr(settings, "stt_provider", "fake")
    monkeypatch.setattr(settings, "payment_provider", "fake")
    with pytest.raises(ProviderNotConfigured):
        adapter_registry.build(name)


def test_dev_keeps_the_deterministic_fakes(monkeypatch):
    """The other half of the same rule: the offline pipeline still runs."""
    monkeypatch.setattr(settings, "app_env", "dev")
    monkeypatch.setattr(settings, "whatsapp_provider", "fake")
    assert adapter_registry.build("whatsapp").__class__.__name__.startswith("Fake")
