"""The admin email sender over HTTP: write-only secret, a real test send, and honest error shapes."""
from __future__ import annotations

from smtp_sink import SmtpSink
from sqlalchemy import select
from tenant_db import bound_session, tenant_id_for

from app.db.models.entities import AuditLog, Tenant, TenantEmailConfig
from app.db.session import SessionLocal

SECRET = "smtp-password-that-must-never-come-back"


async def _clear_config(email: str):
    # Every tenant's sender, each on a session bound to that tenant: an unbound delete matches no row
    # under the policies and raises nothing, which is how these rows survived into the next test.
    async with SessionLocal() as lookup:  # the tenant table is the one an unbound session may read
        tenant_ids = [row[0] for row in (await lookup.execute(select(Tenant.id))).all()]
    for tenant_id in tenant_ids:
        async with bound_session(tenant_id) as session:
            for row in (await session.execute(select(TenantEmailConfig))).scalars().all():
                await session.delete(row)
            await session.commit()
    return await tenant_id_for("nile")


async def _save_config(admin, host: str, port: int, secret: str = SECRET):
    body = {"host": host, "port": port, "from_address": "buyer@nile.example.com",
            "from_name": "شركة النيل", "username": "", "auth_type": "password",
            "secret": secret, "use_tls": False, "enabled": True}
    return await admin["client"].put("/api/v1/admin/email-config", json=body, headers=admin["headers"])


def test_the_read_endpoint_says_a_secret_is_set_and_never_returns_it(client, admin):
    import asyncio

    async def run():
        await _clear_config("admin")
        fresh = await client.get("/api/v1/admin/email-config", headers=admin["headers"])
        assert fresh.status_code == 200, fresh.text
        assert fresh.json()["configured"] is False and fresh.json()["secret_set"] is False
        saved = await _save_config(admin | {"client": client}, "127.0.0.1", 2525)
        assert saved.status_code == 200, saved.text
        assert saved.json()["secret_set"] is True
        assert SECRET not in saved.text, "the save response echoed the secret"
        read = await client.get("/api/v1/admin/email-config", headers=admin["headers"])
        assert read.status_code == 200
        assert read.json()["secret_set"] is True
        assert SECRET not in read.text, "the read endpoint returned the secret"
        assert read.json()["from_address"] == "buyer@nile.example.com"
        # A save without a secret keeps the stored one instead of clearing it.
        again = await _save_config(admin | {"client": client}, "127.0.0.1", 2525, secret="")
        assert again.json()["secret_set"] is True

    asyncio.get_event_loop().run_until_complete(run())


def test_a_test_send_with_no_sender_is_a_409_that_names_the_reason(client, admin):
    import asyncio

    async def run():
        await _clear_config("admin")
        resp = await client.post("/api/v1/admin/email-config/test", json={}, headers=admin["headers"])
        assert resp.status_code == 409, resp.text
        assert "email_not_configured" in resp.text

    asyncio.get_event_loop().run_until_complete(run())


def test_a_test_send_reaches_the_mail_server_and_is_audited(client, admin):
    import asyncio

    async def run():
        with SmtpSink() as sink:
            await _clear_config("admin")
            assert (await _save_config(admin | {"client": client}, sink.host, sink.port)).status_code == 200
            resp = await client.post("/api/v1/admin/email-config/test", json={}, headers=admin["headers"])
            assert resp.status_code == 200, resp.text
            body = resp.json()
            assert body["ok"] is True and body["to"] == admin["user"]["email"]
            assert body["message_id"]
        assert len(sink.messages) == 1, "the test email never reached the server"
        assert b"Test email from MANTIQ" in sink.messages[0]
        async with bound_session(slug="nile") as session:
            rows = list((await session.execute(
                select(AuditLog).where(AuditLog.action == "email_config.test_sent"))).scalars().all())
            assert rows, "the test send was not audited"

    asyncio.get_event_loop().run_until_complete(run())


def test_a_provider_refusal_is_a_502_carrying_the_provider_message(client, admin):
    import asyncio
    import socket

    async def run():
        await _clear_config("admin")
        # A port nothing listens on: the client gets a connection error, which must not read as success.
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        dead_port = sock.getsockname()[1]
        sock.close()
        assert (await _save_config(admin | {"client": client}, "127.0.0.1", dead_port)).status_code == 200
        resp = await client.post("/api/v1/admin/email-config/test", json={}, headers=admin["headers"])
        assert resp.status_code == 502, resp.text
        assert "email_provider_refused" in resp.text

    asyncio.get_event_loop().run_until_complete(run())
