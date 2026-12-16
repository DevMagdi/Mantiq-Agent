"""Sending the order to the supplier: one audit row, matching columns, and a failure that does not lie."""
from __future__ import annotations

import asyncore
import smtpd
import threading
import uuid
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.db.models.entities import AuditLog, PurchaseOrder, Supplier, SupplierContact, Tenant
from app.db.session import SessionLocal
from app.services import email_config, email_provider, po_send


class _Sink(smtpd.SMTPServer):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.messages: list[bytes] = []

    def process_message(self, peer, mailfrom, rcpttos, data, **kwargs):  # noqa: ANN001
        self.messages.append(data)
        return None


@pytest.fixture()
def sink():
    server = _Sink(("127.0.0.1", 0), None)
    host, port = server.socket.getsockname()[:2]
    threading.Thread(target=asyncore.loop, kwargs={"timeout": 0.2}, daemon=True).start()
    try:
        yield server, host, port
    finally:
        server.close()


async def _fixture(session, host: str | None, port: int = 25):
    tenant = (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()
    supplier = Supplier(tenant_id=tenant.id, name=f"Send {uuid.uuid4().hex[:6]}", status="active",
                        country="EG", city="Cairo")
    session.add(supplier)
    await session.flush()
    from app.core.crypto import encrypt_text
    email, key_id = await encrypt_text(session, tenant, "supplier@delta.example.com")
    session.add(SupplierContact(tenant_id=tenant.id, supplier_id=supplier.id, name="Delta Sales",
                                email=email, key_id=key_id, is_primary=True))
    po = PurchaseOrder(tenant_id=tenant.id, code=f"PO-SEND-{uuid.uuid4().hex[:6]}", rfq_id="",
                       supplier_id=supplier.id, amount=Decimal("1000"), currency="EGP",
                       status="issued", lines=[{"description": "Cement", "quantity": "10",
                                                "uom": "bag", "unit_price": "100",
                                                "line_total": "1000", "line_no": 1}])
    session.add(po)
    await session.flush()
    if host:
        await email_config.save(session, tenant, host=host, port=port, from_address="buyer@nile.example.com",
                                from_name="شركة النيل", username="", secret="", use_tls=False)
    await session.commit()
    return tenant, po


async def test_sending_a_purchase_order_writes_one_audit_row_and_the_columns(sink):
    server, host, port = sink
    async with SessionLocal() as session:
        tenant, po = await _fixture(session, host, port)
        result = await po_send.send_purchase_order(session, tenant, po, actor_id=None)
        await session.commit()
        assert result["ok"] is True, result
        assert po.sent_to == "supplier@delta.example.com"
        assert po.sent_at is not None and po.send_count == 1
        assert po.last_send_error == ""
        trail = list((await session.execute(
            select(AuditLog).where(AuditLog.entity_id == po.id,
                                   AuditLog.action == "po.sent_to_supplier"))).scalars().all())
        assert len(trail) == 1, [row.action for row in trail]
        assert trail[0].after["to"] == po.sent_to
    assert server.messages, "the message never reached the SMTP server"
    raw = server.messages[0]
    assert b"application/pdf" in raw.lower(), "the order PDF was not attached"
    assert b"PO-SEND-" in raw


async def test_a_failed_send_writes_the_audit_row_and_does_not_advance_sent_at():
    async with SessionLocal() as session:
        tenant, po = await _fixture(session, "127.0.0.1", 1)  # nothing listens on port 1
        result = await po_send.send_purchase_order(session, tenant, po, actor_id=None)
        await session.commit()
        assert result["ok"] is False, result
        assert po.sent_at is None and po.send_count == 0
        assert po.last_send_error
        trail = list((await session.execute(
            select(AuditLog).where(AuditLog.entity_id == po.id))).scalars().all())
        assert [row.action for row in trail] == ["po.send_failed"], [row.action for row in trail]


async def test_a_tenant_without_a_sender_cannot_send_and_the_reason_is_available(sink):
    _server, host, port = sink
    async with SessionLocal() as session:
        # Another test in this suite may have configured the same tenant; remove it so "no sender" is
        # actually the state under test.
        from app.db.models.entities import TenantEmailConfig
        for row in (await session.execute(select(TenantEmailConfig))).scalars().all():
            await session.delete(row)
        await session.commit()
        tenant, po = await _fixture(session, None)
        with pytest.raises(email_provider.NotConfigured):
            await po_send.send_purchase_order(session, tenant, po, actor_id=None)
        check = await po_send.can_send(session, tenant, po)
        assert check["allowed"] is False and "not configured" in check["reason"], check
