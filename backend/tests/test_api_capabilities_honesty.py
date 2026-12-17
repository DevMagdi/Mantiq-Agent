"""The capabilities payload must not claim a capability the deployment does not have.

``/meta/capabilities`` reported ``voice_calling`` as ``settings.telephony_provider != "fake" or True``
— a tautology. It was always true, so the operator's action list said voice calling was live while
every call went to the scripted fake adapter. The answer now needs both halves: the tenant's feature
flag and a telephony provider that is not the fake.
"""
from __future__ import annotations

from app.core.config import settings


async def test_voice_calling_is_false_while_the_provider_is_the_fake(client, admin):
    assert settings.telephony_provider == "fake"
    body = (await client.get("/api/v1/meta/capabilities", headers=admin["headers"])).json()
    assert body["features"]["voice_calling"] is False


async def test_voice_calling_follows_a_real_provider(client, admin, monkeypatch):
    monkeypatch.setattr(settings, "telephony_provider", "twilio")
    body = (await client.get("/api/v1/meta/capabilities", headers=admin["headers"])).json()
    assert body["features"]["voice_calling"] is True
