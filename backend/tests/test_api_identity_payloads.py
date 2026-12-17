"""Two identity payloads that used to answer 500 for a client mistake.

* ``POST /users`` read ``roles[0]`` as the primary role, so an empty list raised IndexError inside the
  handler: a 500, not a 422, and the audit line for the attempt was never written.
* ``POST /limits`` built ``Decimal(payload.max_amount)`` directly, so ``"abc"`` raised InvalidOperation
  (500) and ``"-5"`` was stored as an approval ceiling nobody could ever approve against.

Both are payload contracts, so both are refused before the handler runs.
"""
from __future__ import annotations

import uuid


def _user(**overrides) -> dict:
    payload = {
        "email": f"new-{uuid.uuid4().hex[:8]}@nile.example.com",
        "full_name": "New Colleague",
        "roles": ["buyer"],
    }
    payload.update(overrides)
    return payload


async def test_a_user_without_a_role_is_refused(client, admin):
    response = await client.post("/api/v1/users", headers=admin["headers"],
                                 json=_user(roles=[]))
    assert response.status_code == 422, response.text


async def test_a_user_with_a_role_is_still_created(client, admin):
    response = await client.post("/api/v1/users", headers=admin["headers"], json=_user())
    assert response.status_code == 201, response.text


async def test_an_unreadable_approval_limit_is_refused(client, admin):
    response = await client.post("/api/v1/limits", headers=admin["headers"],
                                 json={"role_code": "buyer", "max_amount": "abc"})
    assert response.status_code == 422, response.text


async def test_a_negative_approval_limit_is_refused(client, admin):
    response = await client.post("/api/v1/limits", headers=admin["headers"],
                                 json={"role_code": "buyer", "max_amount": "-5"})
    assert response.status_code == 422, response.text


async def test_a_readable_approval_limit_is_still_stored(client, admin):
    response = await client.post("/api/v1/limits", headers=admin["headers"],
                                 json={"role_code": "buyer", "max_amount": "250000",
                                       "category_code": f"cat-{uuid.uuid4().hex[:6]}"})
    assert response.status_code == 201, response.text
