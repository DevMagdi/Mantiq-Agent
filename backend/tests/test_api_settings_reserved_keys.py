"""Tenant settings must not be able to overwrite what the platform keeps there.

``GET /settings`` hides ``wrapped_dek`` and ``password_resets`` from the response, which is an
admission that those keys live in the same dictionary. ``PATCH /settings`` merged whatever the caller
sent, so a ``settings:update`` user could replace ``wrapped_dek`` — the key that encrypts every secret
the tenant stores — and leave the tenant's own integration credentials undecryptable. The GET hid the
key; the PATCH happily rewrote it.

Both halves now read one constant, and these tests pin them together.
"""
from __future__ import annotations

from sqlalchemy import select
from tenant_db import bound_session

from app.db.models.entities import Tenant


async def _nile_settings() -> dict:
    async with bound_session(slug="nile") as session:
        tenant = (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()
        return dict(tenant.settings or {})


async def test_a_reserved_key_is_refused_and_left_untouched(client, admin):
    before = await _nile_settings()
    response = await client.patch("/api/v1/settings", headers=admin["headers"],
                                  json={"settings": {"wrapped_dek": "attacker-supplied"}})
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "settings_key_reserved"
    after = await _nile_settings()
    assert after.get("wrapped_dek") == before.get("wrapped_dek")


async def test_a_reserved_key_cannot_ride_along_with_a_legitimate_one(client, admin):
    response = await client.patch("/api/v1/settings", headers=admin["headers"],
                                  json={"settings": {"country": "EG", "password_resets": {}}})
    assert response.status_code == 422, response.text


async def test_an_ordinary_setting_still_merges(client, admin):
    response = await client.patch("/api/v1/settings", headers=admin["headers"],
                                  json={"settings": {"default_incoterm": "CIF"}})
    assert response.status_code == 200, response.text
    assert (await _nile_settings())["default_incoterm"] == "CIF"


async def test_the_reserved_keys_are_never_returned(client, admin):
    body = (await client.get("/api/v1/settings", headers=admin["headers"])).json()
    assert "wrapped_dek" not in body["settings"]
    assert "password_resets" not in body["settings"]
