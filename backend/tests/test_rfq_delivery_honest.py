"""What happens to a supplier message: a server takes it, or the row says it did not.

The product used to record every RFQ invitation as `sent` because a fake adapter answered `ok=True`
in memory. These tests pin the replacement: the tenant's own mailbox is the transport, the attempt is
recorded with the server's answer, and a message no server accepted is never shown as sent — not on
the message row, not on the invitation, not on the RFQ board, not in the API, not in the notification.
"""
from __future__ import annotations

import email
import os
import socketserver
import threading
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from smtp_sink import SmtpSink
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from tenant_db import bind, bound_session, tenant_id_for

from app.core.config import settings
from app.db.models.entities import (
    RFQ,
    ChannelEvent,
    ChannelMessage,
    Notification,
    OutboxEvent,
    RFQLine,
    RFQSupplier,
    Supplier,
    Tenant,
    TenantEmailConfig,
)
from app.services import email_delivery, po_send
from app.services import rfq as rfq_service
from app.services.suppliers import upsert_contact

FROM_ADDRESS = "buyer@nile.example.com"


@pytest.fixture(autouse=True)
async def _clean_scenes():
    """Remove what these tests created, so a later test in the run sees the tenant as it found it.

    The dispatch assertions need committed rows, and a scene left behind changes what the seeded-story
    and board tests walk over. Everything here is created under an `RFQ-DLV-` code.

    `channel_event` is deliberately left alone. Migrations 0016 and 0019 revoke UPDATE and DELETE on
    it from `procureai_app` - "a conversation trail and an AI transcript are evidence: append-only for
    the app role" - and the least-privilege suite runs as that role, so a cleanup that deleted those
    rows would be asking the product to break a promise it keeps on purpose. What these tests leave
    there is the trail they produced, which is the point of it.
    """
    yield
    from app.db.models.entities import RFQ as _RFQ
    from app.db.models.entities import MessageThread as _Thread
    from app.db.models.entities import RFQLine as _Line
    from app.db.models.entities import RFQSupplier as _Invitation
    from app.db.models.entities import Supplier as _Supplier
    from app.db.models.entities import SupplierContact as _Contact
    from app.db.models.entities import WebFormToken as _Token

    async with bound_session(slug="nile") as session:
        rfqs = [row for row in (await session.execute(select(_RFQ))).scalars().all()
                if (row.code or "").startswith("RFQ-DLV-")]
        for rfq in rfqs:
            for row in (await session.execute(
                select(ChannelMessage).where(ChannelMessage.rfq_id == rfq.id))).scalars().all():
                await session.delete(row)
            for row in (await session.execute(
                select(_Token).where(_Token.rfq_id == rfq.id))).scalars().all():
                await session.delete(row)
            for row in (await session.execute(
                select(_Invitation).where(_Invitation.rfq_id == rfq.id))).scalars().all():
                await session.delete(row)
            for row in (await session.execute(
                select(_Line).where(_Line.rfq_id == rfq.id))).scalars().all():
                await session.delete(row)
            for row in (await session.execute(
                select(_Thread).where(_Thread.rfq_id == rfq.id))).scalars().all():
                await session.delete(row)
            await session.delete(rfq)
        await session.flush()
        for supplier in (await session.execute(select(_Supplier))).scalars().all():
            if not (supplier.name or "").startswith("Delivery Supplier"):
                continue
            for row in (await session.execute(
                select(_Contact).where(_Contact.supplier_id == supplier.id))).scalars().all():
                await session.delete(row)
            await session.delete(supplier)
        await session.commit()


# ------------------------------------------------------------------ helpers
async def _clear_sender(session) -> None:
    """The suite's autouse fixture gives every test a mailbox; these tests choose their own."""
    for row in (await session.execute(select(TenantEmailConfig))).scalars().all():
        await session.delete(row)
    await session.commit()


async def _sender(session, tenant, host: str, port: int, *, use_tls: bool = False,
                  enabled: bool = True) -> None:
    from app.services import email_config

    await email_config.save(session, tenant, host=host, port=port, from_address=FROM_ADDRESS,
                            from_name="شركة النيل", username="", secret="", use_tls=use_tls,
                            enabled=enabled)
    await session.commit()


async def _scene(session, *, phone: str = "") -> dict:
    """One RFQ with one invited supplier that has an email address on file."""
    tenant = (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()
    suffix = uuid.uuid4().hex[:6]
    supplier = Supplier(tenant_id=tenant.id, name=f"Delivery Supplier {suffix}",
                        name_ar=f"مورد التسليم {suffix}", status="approved",
                        preferred_language="ar", preferred_channel="email")
    rfq = RFQ(tenant_id=tenant.id, code=f"RFQ-DLV-{suffix}", title=f"Delivery RFQ {suffix}",
              status="draft", currency="EGP", deadline=datetime.now(UTC) + timedelta(days=10),
              payment_terms="Net 30", incoterm="DAP", delivery_location="Sadat City")
    session.add_all([supplier, rfq])
    await session.flush()
    await upsert_contact(session, tenant, supplier, name="Delivery Contact",
                         email=f"delivery.{suffix}@delta.example.com",
                         phone=phone or f"+2010{uuid.uuid4().int % 10**6:06d}")
    session.add(RFQLine(tenant_id=tenant.id, rfq_id=rfq.id, line_no=1, description="Rebar 12mm",
                        quantity=500, uom="t"))
    invitation = RFQSupplier(tenant_id=tenant.id, rfq_id=rfq.id, supplier_id=supplier.id,
                             status="invited", channel="email")
    session.add(invitation)
    await session.flush()
    return {"tenant": tenant, "rfq": rfq, "supplier": supplier, "invitation": invitation,
            "address": f"delivery.{suffix}@delta.example.com"}


def _message_id(raw: bytes) -> str:
    return (email.message_from_bytes(raw).get("Message-ID") or "").strip()


# ------------------------------------------------------------------ a real delivery
async def test_an_rfq_invitation_leaves_the_process_with_its_document():
    with SmtpSink() as sink:
        async with bound_session(slug="nile") as session:
            scene = await _scene(session)
            await _sender(session, scene["tenant"], sink.host, sink.port)
            result = await rfq_service.dispatch_rfq(session, scene["tenant"], scene["rfq"],
                                                    actor_id=None)
            await session.commit()
            assert result["sent"] == 1 and result["not_sent"] == 0, result

            message = (await session.execute(
                select(ChannelMessage).where(ChannelMessage.rfq_id == scene["rfq"].id)
            )).scalars().one()
            assert message.status == "sent" and message.delivery_status == "sent"
            assert message.sent_at is not None
            assert message.extra["delivery"]["outcome"] == "sent"
            assert message.extra["delivery"]["transport"] == "tenant_smtp"

            await session.refresh(scene["invitation"])
            assert scene["invitation"].comm_status == "sent"
            assert scene["invitation"].sent_at is not None
            events = list((await session.execute(
                select(ChannelEvent).where(ChannelEvent.message_id == message.id)
            )).scalars().all())
            assert any(event.kind == "sent" for event in events)

        # The bytes the server received are the proof, not the row.
        assert sink.messages, "no message reached the SMTP server"
        raw = sink.messages[0]
        assert scene["rfq"].code.encode() in raw
        assert f"To: {scene['address']}".encode() in raw
        assert FROM_ADDRESS.encode() in raw
        parsed = email.message_from_bytes(raw)
        attachments = [part for part in parsed.walk() if part.get_filename()]
        assert len(attachments) == 1, [part.get_filename() for part in attachments]
        document = attachments[0]
        assert document.get_content_type() == "application/pdf"
        assert document.get_filename() == f"{scene['rfq'].code}.pdf"
        assert document.get_payload(decode=True).startswith(b"%PDF")
        # The recorded id is the one on the wire, so a receipt can ever match it.
        assert _message_id(raw)
        async with bound_session(slug="nile") as session:
            stored = (await session.execute(
                select(ChannelMessage).where(ChannelMessage.rfq_id == scene["rfq"].id)
            )).scalars().one()
            assert stored.provider_message_id == _message_id(raw)


# ------------------------------------------------------------------ nothing configured
async def test_without_a_mailbox_every_surface_says_not_sent(client, buyer, manager):
    async with bound_session(slug="nile") as session:
        scene = await _scene(session)
        await _clear_sender(session)
        # No tenant mailbox and no platform mailbox: the honest answer is "not configured".
        assert settings.email_provider == "fake"
        state = await email_delivery.state(session, scene["tenant"])
        assert state["configured"] is False and state["reason"]

        result = await rfq_service.dispatch_rfq(session, scene["tenant"], scene["rfq"],
                                                actor_id=None)
        await session.commit()
        assert result["sent"] == 0 and result["not_sent"] == 1, result

        message = (await session.execute(
            select(ChannelMessage).where(ChannelMessage.rfq_id == scene["rfq"].id)
        )).scalars().one()
        assert message.status == "not_sent"
        assert message.delivery_status == "not_configured"
        assert message.sent_at is None
        assert message.provider_message_id == ""
        assert message.extra["delivery"]["outcome"] == "not_configured"

        await session.refresh(scene["invitation"])
        assert scene["invitation"].comm_status != "sent"
        assert scene["invitation"].sent_at is None
        await session.refresh(scene["rfq"])
        assert scene["rfq"].sent_at is None
        assert "sent" not in (scene["rfq"].stage_history or [])
        assert "sent" not in {stage.get("stage") for stage in (scene["rfq"].stage_history or [])}

        # The outbox says what happened, instead of publishing `message.sent` for a message that
        # never left.
        topics = {row.topic: row for row in (await session.execute(
            select(OutboxEvent).where(OutboxEvent.tenant_id == scene["tenant"].id)
        )).scalars().all()}
        assert "message.sent" not in topics
        assert topics["message.not_sent"].status == "dead"
        assert topics["message.not_sent"].last_error

        # The buyer is told, in a warning, and the copy does not read like a receipt.
        notes = list((await session.execute(
            select(Notification).where(Notification.tenant_id == scene["tenant"].id,
                                       Notification.kind == "rfq_not_sent")
        )).scalars().all())
        assert notes and notes[0].severity == "warning"
        assert "not sent" in notes[0].title.lower()

        rfq_id = scene["rfq"].id

    # ... and the API payloads carry the same answer, not the intent.
    channels = await client.get(f"/api/v1/rfqs/{rfq_id}/channels", headers=manager["headers"])
    assert channels.status_code == 200, channels.text
    body = channels.json()
    assert body["email"]["configured"] is False
    row = body["items"][0]
    assert row["comm_status"] == "not_sent"
    assert row["delivery_outcome"] == "not_configured"
    assert row["delivery_error"]

    messages = await client.get(f"/api/v1/rfqs/{rfq_id}/messages", headers=manager["headers"])
    item = messages.json()["items"][0]
    assert item["status"] == "not_sent" and item["delivery_status"] == "not_configured"
    assert item["delivery"]["outcome"] == "not_configured"
    assert item["sent_at"] is None


# ------------------------------------------------------------------ a dead server
async def test_a_dead_smtp_port_records_failed_with_the_reason(client, buyer, manager):
    async with bound_session(slug="nile") as session:
        scene = await _scene(session)
        await _clear_sender(session)
        await _sender(session, scene["tenant"], "127.0.0.1", 1)   # nothing listens on port 1
        result = await rfq_service.dispatch_rfq(session, scene["tenant"], scene["rfq"],
                                                actor_id=None)
        await session.commit()
        assert result["sent"] == 0, result

        message = (await session.execute(
            select(ChannelMessage).where(ChannelMessage.rfq_id == scene["rfq"].id)
        )).scalars().one()
        assert message.status == "failed" and message.delivery_status == "failed"
        assert message.sent_at is None
        assert message.provider_message_id == ""
        assert message.extra["delivery"]["outcome"] == "failed"
        assert message.extra["delivery"]["error"]
        assert message.extra["delivery"]["transport"] == "tenant_smtp"

        await session.refresh(scene["invitation"])
        assert scene["invitation"].sent_at is None and scene["invitation"].comm_status != "sent"
        await session.refresh(scene["rfq"])
        assert "sent" not in {stage.get("stage") for stage in (scene["rfq"].stage_history or [])}
        rfq_id = scene["rfq"].id

    channels = await client.get(f"/api/v1/rfqs/{rfq_id}/channels", headers=manager["headers"])
    row = channels.json()["items"][0]
    assert row["comm_status"] == "failed"
    assert row["delivery_outcome"] == "failed"
    assert row["delivery_error"]
    assert channels.json()["email"]["configured"] is True


# ------------------------------------------------------------------ a refused recipient
class _Refusing(socketserver.StreamRequestHandler):
    """Accepts the conversation and refuses every recipient, the way a relay refuses a bad address."""

    def handle(self) -> None:  # noqa: ANN001
        self.wfile.write(b"220 refusing.example ESMTP\r\n")
        in_data = False
        while True:
            line = self.rfile.readline()
            if not line:
                return
            if in_data:
                if line in (b".\r\n", b".\n"):
                    in_data = False
                    self.wfile.write(b"250 2.0.0 OK queued\r\n")
                continue
            verb = line.decode("utf-8", "replace").strip().split(" ", 1)[0].upper()
            if verb == "EHLO":
                self.wfile.write(b"250-refusing.example\r\n250 OK\r\n")
            elif verb == "RCPT":
                self.wfile.write(b"550 5.1.1 No such recipient here\r\n")
            elif verb == "DATA":
                in_data = True
                self.wfile.write(b"354 End data with <CR><LF>.<CR><LF>\r\n")
            elif verb == "QUIT":
                self.wfile.write(b"221 Bye\r\n")
                return
            else:
                self.wfile.write(b"250 2.0.0 OK\r\n")


class _RefusingServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


async def test_a_refused_recipient_is_a_failure_not_a_send():
    server = _RefusingServer(("127.0.0.1", 0), _Refusing)
    port = server.socket.getsockname()[1]
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05},
                              daemon=True)
    thread.start()
    try:
        async with bound_session(slug="nile") as session:
            scene = await _scene(session)
            await _clear_sender(session)
            await _sender(session, scene["tenant"], "127.0.0.1", port)
            result = await rfq_service.dispatch_rfq(session, scene["tenant"], scene["rfq"],
                                                    actor_id=None)
            await session.commit()
            assert result["sent"] == 0, result
            message = (await session.execute(
                select(ChannelMessage).where(ChannelMessage.rfq_id == scene["rfq"].id)
            )).scalars().one()
            assert message.status == "failed" and message.delivery_status == "failed"
            assert message.sent_at is None
            assert "550" in message.extra["delivery"]["error"] or "recipient" in (
                message.extra["delivery"]["error"].lower())
    finally:
        server.shutdown()
        server.server_close()


# ------------------------------------------------------------------ the mailbox is the product's
async def test_one_mailbox_feeds_the_supplier_path_and_the_purchase_order_path():
    """The two stacks that never met: the sender saved on /admin/email-config is the one both use."""
    with SmtpSink() as sink:
        async with bound_session(slug="nile") as session:
            scene = await _scene(session)
            await _clear_sender(session)
            # Before the mailbox exists, neither path may claim it can send.
            state = await email_delivery.state(session, scene["tenant"])
            assert state["configured"] is False
            po = await _purchase_order(session, scene)
            assert (await po_send.can_send(session, scene["tenant"], po))["allowed"] is False

            await _sender(session, scene["tenant"], sink.host, sink.port)
            state = await email_delivery.state(session, scene["tenant"])
            assert state["configured"] is True and state["transport"] == "tenant_smtp"
            assert state["from_address"] == FROM_ADDRESS
            allowed = await po_send.can_send(session, scene["tenant"], po)
            assert allowed["allowed"] is True, allowed
            await session.commit()


async def _purchase_order(session, scene):  # noqa: ANN001
    from decimal import Decimal

    from app.db.models.entities import PurchaseOrder

    po = PurchaseOrder(tenant_id=scene["tenant"].id, code=f"PO-DLV-{uuid.uuid4().hex[:6]}",
                       rfq_id="", supplier_id=scene["supplier"].id, amount=Decimal("1000"),
                       currency="EGP", status="issued", lines=[])
    session.add(po)
    await session.flush()
    return po


# ------------------------------------------------------------------ a half-filled form
async def test_a_mailbox_that_is_not_finished_is_refused_at_save(client, admin):
    missing_host = await client.put("/api/v1/admin/email-config", headers=admin["headers"], json={
        "host": "", "port": 587, "from_address": FROM_ADDRESS, "enabled": True})
    assert missing_host.status_code == 422, missing_host.text
    bad_address = await client.put("/api/v1/admin/email-config", headers=admin["headers"], json={
        "host": "smtp.nile.example.com", "port": 587, "from_address": "not-an-address",
        "enabled": True})
    assert bad_address.status_code == 422, bad_address.text
    bad_port = await client.put("/api/v1/admin/email-config", headers=admin["headers"], json={
        "host": "smtp.nile.example.com", "port": 0, "from_address": FROM_ADDRESS,
        "enabled": True})
    assert bad_port.status_code == 422, bad_port.text


async def test_a_disabled_mailbox_is_not_configured_rather_than_a_silent_skip():
    with SmtpSink() as sink:
        async with bound_session(slug="nile") as session:
            scene = await _scene(session)
            await _clear_sender(session)
            await _sender(session, scene["tenant"], sink.host, sink.port, enabled=False)
            state = await email_delivery.state(session, scene["tenant"])
            assert state["configured"] is False
            result = await rfq_service.dispatch_rfq(session, scene["tenant"], scene["rfq"],
                                                    actor_id=None)
            await session.commit()
            assert result["sent"] == 0
        assert sink.messages == [], "a disabled mailbox must not send anything"


# ------------------------------------------------------------------ a half-filled mailbox
async def test_a_username_with_no_credential_is_refused_at_save_and_never_sends(client, admin):
    """The admin form cannot leave a mailbox that looks configured and then crashes a dispatch."""
    refused = await client.put("/api/v1/admin/email-config", headers=admin["headers"], json={
        "host": "smtp.nile.example.com", "port": 587, "from_address": FROM_ADDRESS,
        "username": "rfq@nile.example.com", "auth_type": "password", "secret": "",
        "use_tls": True, "enabled": True,
    })
    assert refused.status_code == 422, refused.text
    assert "credential" in refused.text.lower()

    async with bound_session(slug="nile") as session:
        tenant = (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()
        await _clear_sender(session)
        # The state a legacy row could still hold: a username, no stored secret.
        from app.services import email_config

        row = await email_config.save(session, tenant, host="smtp.nile.example.com", port=587,
                                      from_address=FROM_ADDRESS, username="rfq@nile.example.com",
                                      secret="", use_tls=True)
        await session.commit()
        assert row.secret_ciphertext == ""
        state = await email_delivery.state(session, tenant)
        assert state["configured"] is False and "credential" in state["reason"]

        scene = await _scene(session)
        result = await rfq_service.dispatch_rfq(session, scene["tenant"], scene["rfq"],
                                                actor_id=None)
        await session.commit()
        assert result["sent"] == 0, result
        message = (await session.execute(
            select(ChannelMessage).where(ChannelMessage.rfq_id == scene["rfq"].id)
        )).scalars().one()
        assert message.status == "not_sent" and message.delivery_status == "not_configured"


async def test_the_deployment_mailbox_is_used_when_the_tenant_has_none(monkeypatch):
    """EMAIL_PROVIDER=smtp with SMTP_* is a real transport, and half a credential is not."""
    with SmtpSink() as sink:
        async with bound_session(slug="nile") as session:
            scene = await _scene(session)
            await _clear_sender(session)
            monkeypatch.setattr(settings, "email_provider", "smtp")
            monkeypatch.setattr(settings, "smtp_host", sink.host)
            monkeypatch.setattr(settings, "smtp_port", sink.port)
            monkeypatch.setattr(settings, "smtp_from", "platform@nile.example.com")
            monkeypatch.setattr(settings, "smtp_use_tls", False)
            monkeypatch.setattr(settings, "smtp_user", "")
            state = await email_delivery.state(session, scene["tenant"])
            assert state["configured"] is True and state["transport"] == "platform_smtp"
            result = await rfq_service.dispatch_rfq(session, scene["tenant"], scene["rfq"],
                                                    actor_id=None)
            await session.commit()
            assert result["sent"] == 1, result
        assert sink.messages and b"platform@nile.example.com" in sink.messages[0]

        # A username with no password is half a mailbox, not a configured one.
        async with bound_session(slug="nile") as session:
            tenant = (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()
            monkeypatch.setattr(settings, "smtp_user", "platform@nile.example.com")
            monkeypatch.setattr(settings, "smtp_password", "")
            state = await email_delivery.state(session, tenant)
            assert state["configured"] is False


# ------------------------------------------------------------------ TLS
def test_tls_is_required_unless_the_port_is_a_plaintext_one():
    from app.services.email_provider import SenderConfig, default_use_tls

    assert default_use_tls(465) is True and default_use_tls(587) is True
    assert default_use_tls(25) is False and default_use_tls(1025) is False
    assert SenderConfig(host="h", port=465, from_address="a@b.example").tls_mode == "ssl"
    assert SenderConfig(host="h", port=587, from_address="a@b.example").tls_mode == "starttls"
    assert SenderConfig(host="h", port=25, from_address="a@b.example",
                        use_tls=False).tls_mode == "none"


async def test_a_server_without_starttls_fails_the_send_instead_of_taking_the_password_in_the_clear():
    """The sink offers no STARTTLS: the send must fail, not fall back to plaintext."""
    with SmtpSink() as sink:
        async with bound_session(slug="nile") as session:
            scene = await _scene(session)
            await _clear_sender(session)
            await _sender(session, scene["tenant"], sink.host, sink.port, use_tls=True)
            result = await rfq_service.dispatch_rfq(session, scene["tenant"], scene["rfq"],
                                                    actor_id=None)
            await session.commit()
            assert result["sent"] == 0, result
            message = (await session.execute(
                select(ChannelMessage).where(ChannelMessage.rfq_id == scene["rfq"].id)
            )).scalars().one()
            assert message.status == "failed" and message.delivery_status == "failed"
            assert "STARTTLS" in message.extra["delivery"]["error"]
        assert sink.messages == [], "the message must not be handed over without TLS"


# ------------------------------------------------------------------ manual channels
async def test_a_web_form_link_is_manual_not_sent():
    async with bound_session(slug="nile") as session:
        scene = await _scene(session)
        await _clear_sender(session)
        result = await rfq_service.dispatch_rfq(session, scene["tenant"], scene["rfq"],
                                                actor_id=None,
                                                channels={scene["supplier"].id: "web_form"})
        await session.commit()
        assert result["sent"] == 0 and result["not_sent"] == 1, result
        message = (await session.execute(
            select(ChannelMessage).where(ChannelMessage.rfq_id == scene["rfq"].id)
        )).scalars().one()
        assert message.channel == "web_form"
        assert message.status == "manual" and message.delivery_status == "manual"
        events = list((await session.execute(
            select(ChannelEvent).where(ChannelEvent.message_id == message.id)
        )).scalars().all())
        assert [event.kind for event in events] == ["manual"], [e.kind for e in events]
        assert message.body.startswith("http")
        topics = {row.topic for row in (await session.execute(
            select(OutboxEvent).where(OutboxEvent.tenant_id == scene["tenant"].id)
        )).scalars().all()}
        assert "message.sent" not in topics and "message.manual" in topics
        from app.services.channels import comm_status_for

        await session.refresh(scene["invitation"])
        assert comm_status_for(scene["invitation"], [message]) == "manual"


# ------------------------------------------------------------------ the third email path
async def test_a_password_reset_goes_through_the_tenant_mailbox_and_reports_the_truth(client):
    with SmtpSink() as sink:
        async with bound_session(slug="nile") as session:
            tenant = (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()
            await _clear_sender(session)
            asked = await client.post("/api/v1/auth/password-reset/request",
                                      json={"email": "buyer@nile.example.com"})
            assert asked.status_code == 200, asked.text
            # No enumeration: a known and an unknown address answer the same, so the truth about the
            # attempt lives in the audit trail rather than in the response.
            assert asked.json()["sent"] is True
            unknown = await client.post("/api/v1/auth/password-reset/request",
                                        json={"email": "nobody@nile.example.com"})
            assert unknown.status_code == 200
            assert unknown.json() == {"sent": True,
                                      "message": asked.json()["message"]}
            from app.db.models.entities import AuditLog

            trail = list((await session.execute(
                select(AuditLog).where(AuditLog.action == "auth.password_reset_requested")
                .order_by(AuditLog.created_at.desc())
            )).scalars().all())
            assert trail and trail[0].after["outcome"] == "not_configured", trail[:1]

            await _sender(session, tenant, sink.host, sink.port)
            again = await client.post("/api/v1/auth/password-reset/request",
                                      json={"email": "buyer@nile.example.com"})
            assert again.status_code == 200, again.text
            assert again.json()["sent"] is True
            from app.db.models.entities import AuditLog

            trail = list((await session.execute(
                select(AuditLog).where(AuditLog.action == "auth.password_reset_requested")
                .order_by(AuditLog.created_at.desc())
            )).scalars().all())
            assert trail[0].after["outcome"] == "sent", trail[:1]
        assert sink.messages, "the reset link must leave through the tenant's mailbox"
        assert b"buyer@nile.example.com" in sink.messages[0]


# ------------------------------------------------------------------ a manual leg is not a failure
async def test_a_form_link_is_announced_as_ready_to_share_not_as_a_failure():
    """The buyer must be told to share the link, not that the RFQ went nowhere."""
    async with bound_session(slug="nile") as session:
        scene = await _scene(session)
        await _clear_sender(session)
        await rfq_service.dispatch_rfq(session, scene["tenant"], scene["rfq"], actor_id=None,
                                       channels={scene["supplier"].id: "web_form"})
        await session.commit()
        notes = [note for note in (await session.execute(
            select(Notification).where(Notification.tenant_id == scene["tenant"].id)
        )).scalars().all() if scene["rfq"].id in (note.link or "")]
        kinds = {note.kind for note in notes}
        assert "message_failed" not in kinds and "message_not_sent" not in kinds, kinds
        manual = next(note for note in notes if note.kind == "rfq_manual")
        assert "ready to share" in manual.title
        assert "no channel was available" not in (manual.body or "").lower()
        assert manual.severity == "info"

        outbox = list((await session.execute(
            select(OutboxEvent).where(OutboxEvent.tenant_id == scene["tenant"].id,
                                      OutboxEvent.topic == "message.manual")
        )).scalars().all())
        assert outbox and outbox[0].status == "published" and outbox[0].published_at is not None


async def test_a_call_script_is_a_manual_outcome_rather_than_an_unreachable_channel():
    """A supplier with a phone is reachable by voice: the platform writes the script and says so."""
    async with bound_session(slug="nile") as session:
        scene = await _scene(session)
        await _clear_sender(session)
        scene["supplier"].preferred_channel = "voice"
        from app.services.messaging import set_opt_in

        await set_opt_in(session, scene["tenant"].id, scene["supplier"].id, "voice", "opted_in",
                         source="test")
        await session.flush()
        result = await rfq_service.dispatch_rfq(session, scene["tenant"], scene["rfq"], actor_id=None,
                                                channels={scene["supplier"].id: "voice"})
        await session.commit()
        leg = result["results"][0]
        assert leg["channel"] == "voice", leg
        assert leg["outcome"] == "manual", leg
        assert result["manual"] == 1 and result["sent"] == 0, result
        message = (await session.execute(
            select(ChannelMessage).where(ChannelMessage.rfq_id == scene["rfq"].id)
        )).scalars().one()
        assert message.channel == "voice"
        assert message.status == "manual" and message.delivery_status == "manual"
        events = list((await session.execute(
            select(ChannelEvent).where(ChannelEvent.message_id == message.id)
        )).scalars().all())
        assert [event.kind for event in events] == ["manual"], [e.kind for e in events]


# ------------------------------------------------------------------ the one-time correction
def _migration_0044():
    """The migration module itself, so the replay below runs its own statements and not a copy."""
    import importlib.util

    path = Path(__file__).resolve().parents[1] / "migrations" / "versions" / (
        "0044_honest_delivery_backfill.py")
    spec = importlib.util.spec_from_file_location("backfill", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def test_the_backfill_clears_a_message_the_fake_adapter_stamped_sent():
    """Rows written before this fix are corrected by migration 0044, not left with green ticks.

    The replay runs on the owner connection where the run has one. Migration 0044 is owner-level DML
    by nature - it is `UPDATE channel_event`, and migrations 0016 and 0019 revoke UPDATE and DELETE on
    that table from `procureai_app` because the conversation trail is append-only for the application
    role. Replaying it inside a bound application session therefore asks the product to break a
    promise it keeps on purpose, and PostgreSQL answers `permission denied for table channel_event`.
    A migration is not the application role's work, so the statements run on the DSN the migrations
    run on, in the same transaction as the scene they correct, and roll back with it.

    On SQLite there is no owner to cross to - one role, no privileges, no policies - so the bound
    application session replays them, which is safe there and only there.
    """

    module = _migration_0044()
    owner_url = os.environ.get("OWNER_DATABASE_URL", "")
    if not owner_url:
        async with bound_session(slug="nile") as session:
            await _assert_the_backfill_corrects_the_legacy_rows(session, module)
        return

    engine = create_async_engine(owner_url)
    try:
        async with AsyncSession(engine) as session:
            # Bound, not unbound: the owner bypasses the policies, but the harness's write guard still
            # refuses a tenant-scoped write on a session with no tenant, and these rows do belong to
            # one. Binding keeps the scene scoped to the tenant it belongs to.
            await bind(session, await tenant_id_for("nile"))
            await _assert_the_backfill_corrects_the_legacy_rows(session, module)
    finally:
        await engine.dispose()


async def _assert_the_backfill_corrects_the_legacy_rows(session, module) -> None:  # noqa: ANN001
    """The scene, the replay and every assertion, on whichever connection the test opened."""
    scene = await _scene(session)
    thread_id = "thread-legacy"
    session.add(ChannelMessage(
        tenant_id=scene["tenant"].id, thread_id=thread_id, rfq_id=scene["rfq"].id,
        supplier_id=scene["supplier"].id, direction="outbound", channel="email",
        subject="RFQ", body="legacy", status="sent", delivery_status="sent",
        sent_at=datetime.now(UTC), provider_message_id="email_4ce6c429b7250be6"))
    scene["invitation"].sent_at = datetime.now(UTC)
    scene["invitation"].comm_status = "sent"
    await session.flush()

    from app.services.channels import comm_status_for

    legacy = (await session.execute(
        select(ChannelMessage).where(ChannelMessage.rfq_id == scene["rfq"].id)
    )).scalars().one()
    session.add(ChannelEvent(tenant_id=scene["tenant"].id, rfq_id=scene["rfq"].id,
                             supplier_id=scene["supplier"].id, thread_id=thread_id,
                             message_id=legacy.id, channel="email", kind="sent"))
    await session.flush()
    assert comm_status_for(scene["invitation"], [legacy]) == "sent"

    for statement in module.statements():
        await session.execute(statement)
    await session.flush()
    await session.refresh(legacy)
    await session.refresh(scene["invitation"])
    assert legacy.status == "not_sent" and legacy.delivery_status == "not_configured"
    assert legacy.sent_at is None and legacy.provider_message_id == ""
    assert scene["invitation"].sent_at is None
    assert comm_status_for(scene["invitation"], [legacy]) == "not_sent"
    events = list((await session.execute(
        select(ChannelEvent).where(ChannelEvent.message_id == legacy.id)
    )).scalars().all())
    assert [event.kind for event in events] == ["not_sent"], [e.kind for e in events]

    # A message a real transport accepted is untouched.
    real = ChannelMessage(
        tenant_id=scene["tenant"].id, thread_id=thread_id, rfq_id=scene["rfq"].id,
        supplier_id=scene["supplier"].id, direction="outbound", channel="email",
        subject="RFQ", body="real", status="sent", delivery_status="sent",
        sent_at=datetime.now(UTC), provider_message_id="<20261218.abc@nile.example.com>")
    session.add(real)
    await session.flush()
    for statement in module.statements():
        await session.execute(statement)
    await session.flush()
    await session.refresh(real)
    assert real.status == "sent" and real.delivery_status == "sent"
    # Rolled back on purpose: the migration's statements are global, and a test must not rewrite
    # anything but the rows it created.
    await session.rollback()
