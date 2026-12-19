"""The refresh endpoint's CSRF check must not be optional for the caller.

``POST /auth/refresh`` compared the CSRF cookie with the header only when the cookie was present:

    if csrf_cookie and csrf_cookie != csrf_header:
        raise Forbidden(...)

A request that simply did not send the cookie therefore skipped the check, and the refresh token — the
credential the whole session rests on — was rotated on that request. The comparison now requires both
halves to be present and equal.
"""
from __future__ import annotations

from conftest import DEMO_PASSWORD

CSRF_COOKIE = "procureai_csrf"
REFRESH_COOKIE = "procureai_refresh"


async def _login(client) -> None:
    response = await client.post("/api/v1/auth/login",
                                 json={"email": "admin@pilot.procureai", "password": DEMO_PASSWORD})
    assert response.status_code == 200, response.text


async def test_a_refresh_without_the_csrf_cookie_is_refused(client):
    await _login(client)
    csrf = client.cookies.get(CSRF_COOKIE)
    assert csrf, "the login must set the CSRF cookie"
    client.cookies.delete(CSRF_COOKIE)

    response = await client.post("/api/v1/auth/refresh", headers={"x-csrf-token": csrf})

    assert response.status_code == 403, response.text


async def test_a_refresh_without_the_csrf_header_is_refused(client):
    await _login(client)
    response = await client.post("/api/v1/auth/refresh")
    assert response.status_code == 403, response.text


async def test_a_refresh_with_a_mismatched_csrf_token_is_refused(client):
    await _login(client)
    response = await client.post("/api/v1/auth/refresh", headers={"x-csrf-token": "not-the-cookie"})
    assert response.status_code == 403, response.text


async def test_a_refresh_with_both_halves_matching_rotates_the_session(client):
    await _login(client)
    csrf = client.cookies.get(CSRF_COOKIE)

    response = await client.post("/api/v1/auth/refresh", headers={"x-csrf-token": csrf})

    assert response.status_code == 200, response.text
    assert response.json()["access_token"]


async def test_the_spent_refresh_token_stops_working_after_a_rotation(client):
    """Rotation is single use: the token that was just exchanged must not be usable a second time.

    The row is what makes that true (`revoked_at` is stamped by the rotation), so this only passes
    when the refresh endpoint can actually find the session row on the connection a deployment uses.
    """
    await _login(client)
    csrf = client.cookies.get(CSRF_COOKIE)
    spent = client.cookies.get(REFRESH_COOKIE)
    assert spent, "the login must set the refresh cookie"

    rotated = await client.post("/api/v1/auth/refresh", headers={"x-csrf-token": csrf})
    assert rotated.status_code == 200, rotated.text
    fresh = client.cookies.get(REFRESH_COOKIE)
    assert fresh and fresh != spent, "a rotation must hand back a new refresh token"

    # Put the spent token back and try it again, with a valid CSRF pair for the request itself.
    # The jar is cleared first: a client that keeps the fresh cookie would send that one instead and
    # the replay would pass on a token that was never spent, which is what this test is not about.
    client.cookies.clear()
    client.cookies.set(REFRESH_COOKIE, spent, path="/api/v1/auth")
    client.cookies.set(CSRF_COOKIE, csrf, path="/")
    replay = await client.post("/api/v1/auth/refresh", headers={"x-csrf-token": csrf})
    assert replay.status_code == 401, replay.text
    assert "revoked" in replay.json()["detail"].lower()


async def test_reusing_a_spent_token_revokes_the_whole_session_family(client):
    """A replay means someone else may hold this session, so every live session of the user goes.

    Refusing the spent token alone would leave the thief's own session working: the token that was
    rotated in the first exchange is still valid, and it is the one an attacker would keep using.
    """
    await _login(client)
    csrf = client.cookies.get(CSRF_COOKIE)
    spent = client.cookies.get(REFRESH_COOKIE)
    rotated = await client.post("/api/v1/auth/refresh", headers={"x-csrf-token": csrf})
    assert rotated.status_code == 200, rotated.text
    fresh = client.cookies.get(REFRESH_COOKIE)

    client.cookies.clear()
    client.cookies.set(REFRESH_COOKIE, spent, path="/api/v1/auth")
    client.cookies.set(CSRF_COOKIE, csrf, path="/")
    assert (await client.post("/api/v1/auth/refresh", headers={"x-csrf-token": csrf})).status_code == 401

    # The token handed out by the rotation is dead too: the family was revoked, not just the replay.
    client.cookies.clear()
    client.cookies.set(REFRESH_COOKIE, fresh, path="/api/v1/auth")
    client.cookies.set(CSRF_COOKIE, csrf, path="/")
    after = await client.post("/api/v1/auth/refresh", headers={"x-csrf-token": csrf})
    assert after.status_code == 401, after.text
    assert "revoked" in after.json()["detail"].lower()
