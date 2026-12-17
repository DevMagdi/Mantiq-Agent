"""The LLM call timeout is a setting, not a constant buried in the provider (NFR-09).

A hard-coded 90s per attempt meant a slow local model or a throttled gateway could hold a request
for minutes with no way to tune it short of editing code. `LLM_TIMEOUT_SECONDS` now controls it and
reaches the HTTP client that actually makes the call.
"""
from __future__ import annotations

import pytest

from app.services.llm import providers
from app.services.llm.base import LLMMessage, LLMRequest
from app.core.config import Settings


class _Recorder:
    """Stands in for httpx.AsyncClient and records how it was constructed."""

    instances: list[_Recorder] = []

    def __init__(self, *args, **kwargs) -> None:
        self.kwargs = kwargs
        _Recorder.instances.append(self)

    async def __aenter__(self) -> _Recorder:
        raise RuntimeError("recorded-and-aborted")

    async def __aexit__(self, *exc) -> bool:
        return False


def test_the_default_timeout_is_90_seconds():
    assert Settings().llm_timeout_seconds == 90.0


def test_the_timeout_is_read_from_the_environment(monkeypatch):
    monkeypatch.setenv("LLM_TIMEOUT_SECONDS", "12.5")
    assert Settings().llm_timeout_seconds == 12.5


def test_the_openai_compatible_provider_keeps_the_configured_timeout():
    provider = providers.OpenAICompatibleProvider("key", "model", "http://127.0.0.1:1/v1", timeout=12.5)
    assert provider.timeout == 12.5


def test_the_anthropic_provider_keeps_the_configured_timeout():
    provider = providers.AnthropicProvider("key", "model", "http://127.0.0.1:1", timeout=7)
    assert provider.timeout == 7


@pytest.mark.parametrize("provider_class", [providers.OpenAICompatibleProvider,
                                            providers.AnthropicProvider])
async def test_the_http_client_uses_the_configured_timeout(monkeypatch, provider_class):
    _Recorder.instances = []
    monkeypatch.setattr(providers.httpx, "AsyncClient", _Recorder)
    provider = provider_class("key", "model", "http://127.0.0.1:1/v1", timeout=33.0)
    with pytest.raises(RuntimeError):
        await provider.complete(LLMRequest(task="t", messages=[LLMMessage("user", "hi")]))
    assert _Recorder.instances, "the provider must have built an HTTP client"
    assert _Recorder.instances[0].kwargs.get("timeout") == 33.0


def test_the_platform_default_provider_uses_the_setting(monkeypatch):
    from app.services.llm import settings as llm_settings

    monkeypatch.setattr(llm_settings, "llm_provider", "openai_compatible", raising=False)
    monkeypatch.setattr(llm_settings, "llm_api_key", "key", raising=False)
    monkeypatch.setattr(llm_settings, "llm_model", "model", raising=False)
    monkeypatch.setattr(llm_settings, "llm_base_url", "http://127.0.0.1:1/v1", raising=False)
    monkeypatch.setattr(llm_settings, "llm_timeout_seconds", 21.0, raising=False)

    from app.services.llm import default_provider

    assert default_provider().timeout == 21.0
