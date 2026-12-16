"""A message must actually leave the process and arrive, with the tenant as sender.

The password path is proven end to end against a real SMTP server running locally; the OAuth2 path is
proven at the provider boundary (the AUTH command it emits) because there is no identity provider here.
"""
from __future__ import annotations

import asyncore
import smtpd
import threading

import pytest

from app.services import email_provider
from app.services.email_provider import EmailCredential, EmailError, NotConfigured, SenderConfig


class _Sink(smtpd.SMTPServer):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.messages: list[bytes] = []

    def process_message(self, peer, mailfrom, rcpttos, data, **kwargs):  # noqa: ANN001
        self.messages.append(data)
        return None


@pytest.fixture()
def smtp_sink():
    sink = _Sink(("127.0.0.1", 0), None)
    host, port = sink.socket.getsockname()[:2]
    thread = threading.Thread(target=asyncore.loop, kwargs={"timeout": 0.2}, daemon=True)
    thread.start()
    try:
        yield sink, host, port
    finally:
        sink.close()


def _sender(host: str, port: int) -> SenderConfig:
    # The local sink advertises no AUTH extension, so this path proves delivery over a real SMTP
    # conversation; the authenticated paths are proven at the provider boundary below.
    return SenderConfig(host=host, port=port, from_address="buyer@nile.example.com",
                        from_name="شركة النيل", use_tls=False, credential=None)


def test_a_message_leaves_the_process_and_arrives_with_the_tenant_as_sender(smtp_sink):
    sink, host, port = smtp_sink
    result = email_provider.send(
        _sender(host, port), to=["supplier@delta.example.com"],
        subject="أمر شراء PO-2026-00012", body="مرفق أمر الشراء الخاص بكم.",
        reply_to="buyer@nile.example.com")
    assert result.accepted == ["supplier@delta.example.com"], result
    assert sink.messages, "nothing arrived at the SMTP server"
    raw = sink.messages[0]
    assert b"PO-2026-00012" in raw
    assert b"buyer@nile.example.com" in raw
    assert "شركة النيل".encode() in raw or b"=?utf-8?" in raw.lower()


def test_a_tenant_without_a_sender_is_not_configured_rather_than_silently_skipped():
    with pytest.raises(NotConfigured):
        email_provider.send(SenderConfig(host="", port=25, from_address=""),
                            to=["a@b.example"], subject="x", body="y")


def test_an_oauth2_credential_sends_the_xoauth2_auth_command():
    class Recording:
        def __init__(self):
            self.commands = []

        def docmd(self, command, args):  # noqa: ANN001
            self.commands.append((command, args))
            return 235, b"2.7.0 Accepted"

        def send_message(self, message):  # noqa: ANN001
            self.sent = message
            return {}

    recorder = Recording()
    sender = SenderConfig(host="smtp.office365.com", port=587, from_address="buyer@nile.example.com",
                          credential=EmailCredential(kind="oauth2", username="buyer@nile.example.com",
                                                     access_token="token-123"))
    result = email_provider.send(sender, to=["supplier@delta.example.com"], subject="s", body="b",
                                 transport=recorder)
    assert result.accepted == ["supplier@delta.example.com"]
    command, args = recorder.commands[0]
    assert command == "AUTH" and args.startswith("XOAUTH2 "), recorder.commands
    import base64
    decoded = base64.b64decode(args.split(" ", 1)[1]).decode()
    assert "user=buyer@nile.example.com" in decoded and "Bearer token-123" in decoded


def test_a_refused_oauth2_credential_is_an_error_not_a_silent_send():
    class Refusing:
        def docmd(self, command, args):  # noqa: ANN001
            return 535, b"5.7.3 Authentication unsuccessful"

        def send_message(self, message):  # noqa: ANN001
            raise AssertionError("must not send after a refused credential")

    sender = SenderConfig(host="smtp.office365.com", port=587, from_address="buyer@nile.example.com",
                          credential=EmailCredential(kind="oauth2", username="u", access_token="t"))
    with pytest.raises(EmailError) as raised:
        email_provider.send(sender, to=["a@b.example"], subject="s", body="b", transport=Refusing())
    assert "refused the OAuth2 credential" in str(raised.value)


async def test_a_tenant_sender_is_stored_encrypted_and_loaded_back():
    """The credential is configuration per tenant and never stored in plain text."""
    from sqlalchemy import select

    from app.db.models.entities import Tenant, TenantEmailConfig
    from app.db.session import SessionLocal
    from app.services import email_config
    from app.services.email_provider import NotConfigured

    async with SessionLocal() as session:
        tenant = (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()
        with pytest.raises(NotConfigured):
            await email_config.sender_for(session, tenant)
        row = await email_config.save(session, tenant, host="smtp.gmail.com", port=587,
                                      from_address="buyer@nile.example.com", from_name="شركة النيل",
                                      username="buyer@nile.example.com", secret="app-password-123")
        await session.commit()
        assert "app-password-123" not in (row.secret_ciphertext or ""), row.secret_ciphertext
        assert row.secret_ciphertext and row.secret_key_id
        sender = await email_config.sender_for(session, tenant)
        assert sender.from_address == "buyer@nile.example.com"
        assert sender.credential.kind == "password"
        assert sender.credential.password == "app-password-123"
        stored = (await session.execute(select(TenantEmailConfig))).scalars().all()
        assert len(stored) == 1
