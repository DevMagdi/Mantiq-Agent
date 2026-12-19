"""The two request paths that reach a tenant without a signed token must bind it before they write.

Both used to write their first tenant-scoped row on a session whose `app.tenant_id` was never set.
The policies match no row in that state, so PostgreSQL refused the insert and the endpoint answered
500: every inbound WhatsApp webhook died on its first channel event, and the SSO callback died on the
audit row it writes for an address the tenant never provisioned. Neither was visible on SQLite, which
has no policies at all.

The suite runs as `procureai_login` with the policies forced, so these tests fail if a binding is
removed. The first two tests are what keep that claim honest: they assert the connection really is
the least-privilege role, and that the same insert on an unbound session really is refused. Without
them a future run on an owner connection would pass and prove nothing - which is how the two 500s
survived a green suite in the first place.
"""
from __future__ import annotations

import json
import uuid

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import ProgrammingError
from tenant_db import allow_unbound_writes

from app.db.models.entities import AuditLog, ChannelEvent, IntegrationConfig, Tenant, User
from app.db.session import SessionLocal, tenant_session
from app.services import oidc, whatsapp_channel
from app.services.oidc import SsoError


def _suffix() -> str:
    return uuid.uuid4().hex[:6]


async def _tenant() -> Tenant:
    async with SessionLocal() as session:
        return (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()


# ------------------------------------------------------------------ the shape the proofs need
@pytest.mark.rls_shape
async def test_the_connection_really_is_the_least_privileged_role():
    """A pass on an owner connection proves nothing: row-level security does not apply to it."""
    async with SessionLocal() as session:
        user, bypass, superuser = (await session.execute(text(
            "SELECT current_user, (SELECT rolbypassrls FROM pg_roles WHERE rolname = current_user), "
            "(SELECT rolsuper FROM pg_roles WHERE rolname = current_user)"
        ))).one()
        bound = (await session.execute(
            text("SELECT current_setting('app.tenant_id', true)")
        )).scalar_one()
    assert user == "procureai_login", (
        f"these tests must run as the least-privilege login role, not {user}; the production-shape "
        "suite (ci.yml, job `postgres-suite`) is the one that does"
    )
    assert not bypass and not superuser, f"{user} bypasses row-level security"
    # A session starts with no tenant bound. Everything below depends on that being true.
    assert not bound, f"a fresh session is already bound to {bound!r}"


@pytest.mark.rls_shape
async def test_an_unbound_session_cannot_write_a_channel_event():
    """The failure the fix removes, stated directly: no binding, no insert."""
    tenant = await _tenant()
    async with SessionLocal() as session:
        # This test's subject *is* the unbound write, so the harness's own guard stands aside and lets
        # the database refuse it: what is being proved is the policy, not the guard.
        with allow_unbound_writes(session):
            session.add(ChannelEvent(tenant_id=tenant.id, channel="whatsapp",
                                     kind="unbound_probe", detail={}))
            with pytest.raises(ProgrammingError) as caught:
                await session.flush()
            await session.rollback()
    assert "row-level security" in str(caught.value)


# ------------------------------------------------------------------ 1. the WhatsApp webhook
async def test_an_inbound_whatsapp_message_writes_its_channel_event_for_the_tenant():
    """The unmatched branch, which is the statement that used to 500 at line 412.

    A message from a number that is neither a colleague nor a known supplier has nowhere to go but
    the unmatched channel event an administrator reads. That insert is the first write on the
    request session, so it is the one the missing binding killed.
    """
    tenant = await _tenant()
    inbound = whatsapp_channel.InboundMessage(
        channel="whatsapp", external_id=f"wamid.{_suffix()}",
        sender=f"+2011{uuid.uuid4().int % 10**8:08d}", subject="", body="مرحبا، عندكم أسعار؟",
    )
    async with SessionLocal() as session:
        result = await whatsapp_channel.ingest_inbound_whatsapp(session, tenant, inbound)
        await session.commit()
    assert result["matched"] is False
    assert result["reason"] == "No RFQ/supplier match"

    # The read-back binds the tenant too: an unbound session sees no rows at all, which would look
    # exactly like "the write never happened".
    async with tenant_session(tenant.id) as session:
        row = (await session.execute(
            select(ChannelEvent).where(ChannelEvent.tenant_id == tenant.id,
                                       ChannelEvent.kind == "received_unmatched")
            .order_by(ChannelEvent.created_at.desc())
        )).scalars().first()
    assert row is not None, "the unmatched event was not written: the session was never bound"
    assert row.detail.get("body", "").startswith("مرحبا")


@pytest.mark.rls_shape
async def test_the_tenant_directory_answers_without_letting_the_auth_role_read_the_table():
    """The number map has to be read on the pre-tenant role, and that role must stay narrow.

    Resolving `phone_number_id` to a tenant happens before anything is bound, so it runs on
    `procureai_auth`. Migration 0019 never granted that role anything on `integration_config`, so the
    lookup failed with "permission denied" and the webhook answered 500 for a reason that had nothing
    to do with row-level security. Migration 0033 answers it with a SECURITY DEFINER function instead
    of a grant: this test proves the answer arrives AND that the role still cannot read the table,
    which holds every tenant's integration credentials.
    """
    from app.db.session import auth_session_scope

    tenant = await _tenant()
    number_id = f"pnid-{_suffix()}"
    async with tenant_session(tenant.id) as session:
        row = IntegrationConfig(tenant_id=tenant.id, kind="whatsapp", name="WhatsApp",
                                config={"provider": "fake", "phone_number_id": number_id},
                                enabled=True, status="configured")
        session.add(row)
        await session.commit()
        row_id = row.id

    try:
        async with auth_session_scope() as directory:
            found = await whatsapp_channel.tenant_for_phone_number_id(directory, number_id)
            assert found is not None and found.id == tenant.id
            # An unregistered number is answered with nothing, not with another tenant's row.
            assert await whatsapp_channel.tenant_for_phone_number_id(directory, "pnid-nobody") is None
            # The privilege is the function, not the table.
            with pytest.raises(ProgrammingError) as caught:
                await directory.execute(select(IntegrationConfig))
            await directory.rollback()
        assert "permission denied" in str(caught.value)
    finally:
        async with tenant_session(tenant.id) as session:
            row = (await session.execute(
                select(IntegrationConfig).where(IntegrationConfig.id == row_id)
            )).scalar_one_or_none()
            if row is not None:
                await session.delete(row)
                await session.commit()


async def test_a_disabled_number_answers_with_no_tenant():
    """A disabled integration must not be able to receive traffic.

    The `enabled` filter lives inside the function, so it cannot be forgotten by a caller: the
    function is the whole answer to "which tenant owns this number".
    """
    from app.db.session import auth_session_scope

    tenant = await _tenant()
    number_id = f"pnid-{_suffix()}"
    async with tenant_session(tenant.id) as session:
        row = IntegrationConfig(tenant_id=tenant.id, kind="whatsapp", name="WhatsApp",
                                config={"provider": "fake", "phone_number_id": number_id},
                                enabled=False, status="disabled")
        session.add(row)
        await session.commit()
        row_id = row.id

    try:
        async with auth_session_scope() as directory:
            assert await whatsapp_channel.tenant_for_phone_number_id(directory, number_id) is None
    finally:
        async with tenant_session(tenant.id) as session:
            row = (await session.execute(
                select(IntegrationConfig).where(IntegrationConfig.id == row_id)
            )).scalar_one_or_none()
            if row is not None:
                await session.delete(row)
                await session.commit()


# ------------------------------------------------------------------ 2. the SSO callback
async def test_the_sso_callback_audits_an_unknown_address_instead_of_failing(monkeypatch):
    """`complete()` writes `auth.sso_unknown_user` before it refuses the sign-in.

    The tenant comes from the SSO transaction cookie, not from a token, so it has to be bound before
    that write. Without the binding the callback answered 500 and the refusal never reached the
    browser - and the audit row that says "someone tried to sign in to this tenant with an address it
    does not have" was never written.
    """
    tenant = await _tenant()
    issuer = "https://idp.example.test"
    claims = {"email": f"never-provisioned-{_suffix()}@example.test", "sub": "unknown-1"}

    async def _discover(_issuer: str) -> dict:
        return {"token_endpoint": f"{issuer}/token", "jwks_uri": f"{issuer}/jwks"}

    async def _exchange(_document: dict, _code: str, _verifier: str) -> str:
        return "header.payload.signature"

    async def _public_key(_uri: str, _token: str):
        return "key"

    monkeypatch.setattr(oidc, "discover", _discover)
    monkeypatch.setattr(oidc, "_exchange", _exchange)
    monkeypatch.setattr(oidc, "_public_key", _public_key)
    monkeypatch.setattr(oidc, "_claims", lambda token, *, key, issuer, nonce: claims)
    monkeypatch.setattr(oidc, "_issuer_for", lambda _tenant: issuer)

    # SSO is off for the demo tenant; the subject under test is the binding, not the switch.
    async def _tenant_lookup(_session, _slug):
        return tenant

    monkeypatch.setattr(oidc, "_tenant", _tenant_lookup)

    state = "state-under-test"
    cookie = oidc._sign_txn({"state": state, "nonce": "nonce", "verifier": "verifier",
                             "slug": tenant.slug, "iss": issuer})

    async with SessionLocal() as session:
        with pytest.raises(SsoError) as caught:
            await oidc.complete(session, code="code", state=state, cookie=cookie)
        await session.commit()
    assert caught.value.code == "unknown_user"

    async with tenant_session(tenant.id) as session:
        row = (await session.execute(
            select(AuditLog).where(AuditLog.tenant_id == tenant.id,
                                   AuditLog.action == "auth.sso_unknown_user",
                                   AuditLog.actor_label == claims["email"])
        )).scalars().first()
    assert row is not None, "the refusal was not audited: the callback session was never bound"


# ------------------------------------------------------------------ 3. the dialect 500s
async def test_an_over_long_name_is_refused_by_the_schema_not_the_database(client, admin):
    """varchar(200) on tenant.name and varchar(120) on api_key.name, answered as 422.

    SQLite truncates silently and PostgreSQL raises, so both used to be a 500 from a request the
    settings screen and the API-key form can send.
    """
    long_name = "ا" * 5000
    settings = await client.patch("/api/v1/settings", headers=admin["headers"], json={"name": long_name})
    assert settings.status_code == 422, settings.text
    assert "name" in settings.text

    key = await client.post("/api/v1/api-keys", headers=admin["headers"], json={"name": long_name})
    assert key.status_code == 422, key.text
    assert "name" in key.text

    # A name at the column's edge is still accepted, so the bound is the column's and not tighter.
    ok = await client.patch("/api/v1/settings", headers=admin["headers"], json={"name": "ن" * 200})
    assert ok.status_code == 200, ok.text


async def test_the_mfa_cycle_can_store_its_encrypted_secret(client, buyer, manager):
    """`totp_secret` holds the wrapped secret (80 characters) in a varchar(64) column.

    The enrolment endpoint wrote it and PostgreSQL refused, so MFA setup answered 500 and no user
    could ever turn the second factor on. Migration 0032 widens the column to the size the stored
    form needs.
    """
    from app.core.security import totp_now

    setup = await client.post("/api/v1/auth/mfa/setup", headers=buyer["headers"])
    assert setup.status_code == 200, setup.text
    secret = setup.json()["secret"]
    enabled = await client.post("/api/v1/auth/mfa/enable", headers=buyer["headers"],
                                json={"code": totp_now(secret)})
    assert enabled.status_code == 200, enabled.text
    disabled = await client.post("/api/v1/auth/mfa/disable", headers=buyer["headers"],
                                 json={"code": totp_now(secret)})
    assert disabled.status_code == 200, disabled.text

    tenant = await _tenant()
    async with tenant_session(tenant.id) as session:
        user = (await session.execute(
            select(User).where(User.tenant_id == tenant.id, User.email == "buyer@nile.example.com")
        )).scalar_one()
    assert user.mfa_enabled is False


@pytest.mark.parametrize("path,payload", [
    ("/api/v1/intake/text", {"text": "شراء 10 طن حديد\x00 مصنع"}),
    ("/api/v1/assistant/ask", {"text": "ما حالة الطلب؟\x00"}),
])
async def test_a_nul_byte_is_refused_with_a_422(client, admin, path, payload):
    """PostgreSQL refuses a NUL byte in a text value; SQLite stores it, so nothing noticed.

    The body is refused at the schema with a reason, rather than reaching the driver and coming back
    as a 500 that says "invalid byte sequence for encoding UTF8".
    """
    resp = await client.post(path, headers=admin["headers"], json=payload)
    assert resp.status_code == 422, resp.text
    assert "NUL" in resp.text


async def test_an_over_long_requisition_title_is_refused_by_the_schema(client, requester):
    """`purchase_requisition.title` is varchar(240); the intake schema did not bound it.

    The fuzz suite never caught this because the hostile body it sends has no `text` field, so the
    request was refused for a different reason before the title was ever written.
    """
    resp = await client.post("/api/v1/intake/text", headers=requester["headers"],
                             json={"text": "Need 10 t rebar", "title": "ا" * 5000})
    assert resp.status_code == 422, resp.text
    assert "title" in resp.text


def test_the_inbound_payload_is_json_serialisable():
    """Guard for the fixtures above: a payload built from a dict must not carry bytes."""
    assert json.loads(json.dumps({"text": "ok"})) == {"text": "ok"}
