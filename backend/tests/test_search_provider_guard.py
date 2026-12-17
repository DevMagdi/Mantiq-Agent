"""SEARCH_PROVIDER must never quietly become the synthetic supplier generator.

`SEARCH_PROVIDER=serpapi` with no `SEARCH_API_KEY` fell through `build_search_provider` to the fake
provider, whose whole job is to invent plausible company names from the query. In a real deployment
that meant the discovery screen filled with fabricated suppliers presented as search results - worse
than an error, because it looks like work. The factory now refuses in staging/production, says why in
dev, and treats a misspelt provider name as the configuration error it is in every environment.

The factory itself keeps its documented fallback for callers that hold no key by design
(`tests/test_adapters.py` covers it); the guard lives in the adapter registry, which is the only path
a deployment resolves its search provider through.
"""
from __future__ import annotations

import logging

import pytest

from app.adapters.base import registry
from app.adapters.search import (
    FakeSearchProvider,
    SerpApiSearchProvider,
    build_search_provider,
)
from app.core.config import settings
from app.core.providers import ProviderNotConfigured


@pytest.fixture
def search_settings(monkeypatch):
    """Set the search selection, then let the next `registry.build` see it."""

    def apply(provider: str, key: str = "", app_env: str = "dev") -> None:
        monkeypatch.setattr(settings, "search_provider", provider)
        monkeypatch.setattr(settings, "search_api_key", key)
        monkeypatch.setattr(settings, "app_env", app_env)
        monkeypatch.setattr(settings, "allow_fake_providers", False)
        registry.clear_overrides()

    yield apply
    registry.clear_overrides()


def test_production_refuses_a_named_provider_without_its_key(search_settings) -> None:
    search_settings("serpapi", key="", app_env="prod")

    with pytest.raises(ProviderNotConfigured) as raised:
        registry.resolve("search")

    assert "SEARCH_API_KEY" in str(raised.value)
    assert "SEARCH_PROVIDER=serpapi" in str(raised.value)


def test_staging_refuses_it_too(search_settings) -> None:
    search_settings("brave", key="", app_env="staging")

    with pytest.raises(ProviderNotConfigured):
        registry.resolve("search")


def test_development_still_runs_offline_and_says_so_out_loud(search_settings, caplog) -> None:
    search_settings("serpapi", key="")

    with caplog.at_level(logging.WARNING, logger="procureai.adapters"):
        provider = registry.resolve("search")

    assert isinstance(provider, FakeSearchProvider)
    assert any("SEARCH_API_KEY" in record.getMessage() for record in caplog.records), \
        "a silent fake is the defect; the log line is what makes it visible in dev"


def test_a_misspelt_provider_is_an_error_in_every_environment(search_settings) -> None:
    search_settings("serp_api", key="")

    with pytest.raises(ProviderNotConfigured) as raised:
        registry.resolve("search")

    assert "serp_api" in str(raised.value)


def test_the_adapter_itself_refuses_a_named_provider_with_no_key() -> None:
    """The guard belongs where the adapter is built, not only at startup: `registry` and the tenant
    integration path both call this, and any future caller gets the same answer."""
    with pytest.raises(ProviderNotConfigured) as raised:
        build_search_provider("serpapi", "")

    assert "SEARCH_API_KEY" in str(raised.value)
    # The documented offline path is unchanged: no selection at all is still the fake.
    assert isinstance(build_search_provider("fake", ""), FakeSearchProvider)


def test_a_configured_key_builds_the_real_client(search_settings) -> None:
    search_settings("serpapi", key="key-123")

    assert isinstance(registry.resolve("search"), SerpApiSearchProvider)
