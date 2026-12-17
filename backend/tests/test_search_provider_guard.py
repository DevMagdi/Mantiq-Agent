"""Supplier discovery refuses missing or invalid search configuration instead of inventing results."""

from __future__ import annotations

import pytest

from app.adapters.base import registry
from app.adapters.search import (
    BraveSearchProvider,
    FakeSearchProvider,
    SerpApiSearchProvider,
    build_search_provider,
)
from app.core.config import settings
from app.core.providers import ProviderNotConfigured
from app.services.integrations import build_from


@pytest.fixture
def search_settings(monkeypatch):
    """Set the search selection, then let the next `registry.build` see it."""

    def apply(provider: str, key: str = "", app_env: str = "dev", *,
              allow_fake: bool = False, allow_fake_providers: bool = False) -> None:
        monkeypatch.setattr(settings, "search_provider", provider)
        monkeypatch.setattr(settings, "search_api_key", key)
        monkeypatch.setattr(settings, "app_env", app_env)
        monkeypatch.setattr(settings, "allow_fake_search", allow_fake)
        monkeypatch.setattr(settings, "allow_fake_providers", allow_fake_providers)
        registry.clear_overrides()

    yield apply
    registry.clear_overrides()


@pytest.mark.parametrize("app_env", ["dev", "test", "staging", "prod"])
@pytest.mark.parametrize("provider", ["serpapi", "brave"])
def test_missing_key_never_returns_supplier_data_in_any_environment(
    search_settings, app_env: str, provider: str,
) -> None:
    search_settings(provider, key="", app_env=app_env, allow_fake=True, allow_fake_providers=True)

    with pytest.raises(ProviderNotConfigured) as raised:
        registry.resolve("search")

    assert "SEARCH_API_KEY" in str(raised.value)
    assert f"SEARCH_PROVIDER={provider}" in str(raised.value)


def test_fake_supplier_fixtures_need_explicit_local_opt_in(search_settings) -> None:
    search_settings("fake", allow_fake=False)
    with pytest.raises(ProviderNotConfigured, match="ALLOW_FAKE_SEARCH=true"):
        registry.resolve("search")

    search_settings("fake", allow_fake=True)
    assert isinstance(registry.resolve("search"), FakeSearchProvider)


@pytest.mark.parametrize("app_env", ["staging", "prod", "production"])
def test_fake_supplier_fixtures_are_unreachable_in_strict_environments(search_settings, app_env: str) -> None:
    search_settings("fake", app_env=app_env, allow_fake=True, allow_fake_providers=True)

    with pytest.raises(ProviderNotConfigured, match="disabled in staging and production"):
        registry.resolve("search")


def test_an_empty_provider_selection_is_not_an_implicit_fake(search_settings) -> None:
    search_settings("", allow_fake=True)

    with pytest.raises(ProviderNotConfigured, match="unsupported SEARCH_PROVIDER"):
        registry.resolve("search")


def test_a_misspelt_provider_is_an_error_in_every_environment(search_settings) -> None:
    search_settings("serp_api", key="", app_env="dev", allow_fake=True)

    with pytest.raises(ProviderNotConfigured) as raised:
        registry.resolve("search")

    assert "serp_api" in str(raised.value)


def test_the_adapter_itself_refuses_a_named_provider_with_no_key() -> None:
    """Guard every caller, not only the platform registry path."""
    with pytest.raises(ProviderNotConfigured) as raised:
        build_search_provider("serpapi", "")

    assert "SEARCH_API_KEY" in str(raised.value)


def test_a_configured_key_builds_the_real_client(search_settings) -> None:
    search_settings("serpapi", key="key-123")

    assert isinstance(registry.resolve("search"), SerpApiSearchProvider)


def test_tenant_search_provider_resolution_uses_the_same_factory() -> None:
    assert isinstance(build_from("search", "brave", {}, {"api_key": "brave-key"}),
                      BraveSearchProvider)
    with pytest.raises(ProviderNotConfigured, match="unsupported SEARCH_PROVIDER=typo"):
        build_from("search", "typo", {}, {"api_key": "key"})
    with pytest.raises(ProviderNotConfigured, match="SEARCH_API_KEY"):
        build_from("search", "brave", {}, {})


async def test_api_refusal_is_an_actionable_error_not_an_empty_search(client, admin, search_settings) -> None:
    search_settings("serpapi", key="", app_env="test", allow_fake=True)

    response = await client.post(
        "/api/v1/suppliers/discovery", headers=admin["headers"],
        json={"query": "rebar distributors", "country": "EG"},
    )

    assert response.status_code == 503
    body = response.json()
    assert body["code"] == "provider_not_configured"
    assert "SEARCH_API_KEY" in body["detail"]
    assert "set SEARCH_API_KEY" in body["detail"]
    assert "candidates" not in body
