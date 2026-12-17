"""Route-level hardening: what a read returns, who may export PII, and which transitions exist.

* ``GET /rfqs/{id}`` returned each invitation's ``token`` — the signed web-form capability — to every
  holder of ``rfq:read``, including the requester role. Anyone with it could submit a quote as the
  supplier. Nothing in the UI reads the field.
* ``GET /data-export`` needed only ``settings:read``, which every role holds, so a warehouse user could
  export any data subject's bundle.
* ``PATCH /rfqs/{id}`` accepted any ``stage`` and enabled ``mode: "auto"`` with ``rfq:update`` alone.
* the approval inbox's ``can_decide`` said an administrator could decide a step the service refuses.
* ``GET /purchase-orders/{id}/lifecycle`` wrote and committed on a read.
"""
from __future__ import annotations

from conftest import rfq_fixture
from sqlalchemy import func, select
from tenant_db import bound_session

from app.db.models.entities import RFQ, P2PStageEvent, Tenant


async def _rfq() -> RFQ:
    async with bound_session(slug="nile") as session:
        tenant = (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()
        return (await session.execute(
            select(RFQ).where(RFQ.tenant_id == tenant.id).order_by(RFQ.created_at))).scalars().first()


async def test_the_rfq_detail_does_not_hand_out_web_form_tokens(client, buyer, requester):
    rfq_id, _supplier, _name = await rfq_fixture(client, buyer, requester, title="Token check")
    detail = await client.get(f"/api/v1/rfqs/{rfq_id}", headers=buyer["headers"])
    assert detail.status_code == 200, detail.text
    for invitation in detail.json()["suppliers"]:
        assert "token" not in invitation, "a web-form capability must not travel in a read response"


async def test_a_requester_cannot_export_a_data_subject_bundle(client, requester):
    response = await client.get("/api/v1/data-export", headers=requester["headers"],
                                params={"subject_email": "someone@example.com"})
    assert response.status_code == 403, response.text


async def test_an_administrator_can_still_export(client, admin):
    response = await client.get("/api/v1/data-export", headers=admin["headers"],
                                params={"subject_email": "someone@example.com"})
    assert response.status_code == 200, response.text


async def test_a_closed_rfq_cannot_be_reopened_by_a_patch(client, manager):
    rfq = await _rfq()
    async with bound_session(slug="nile") as session:
        row = (await session.execute(select(RFQ).where(RFQ.id == rfq.id))).scalar_one()
        row.status = "closed"
        await session.commit()
    response = await client.patch(f"/api/v1/rfqs/{rfq.id}", headers=manager["headers"],
                                  json={"stage": "sent"})
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "rfq_stage_transition_refused"


async def test_auto_negotiation_needs_its_own_permission(client, buyer):
    rfq = await _rfq()
    response = await client.patch(f"/api/v1/rfqs/{rfq.id}", headers=buyer["headers"],
                                  json={"mode": "auto"})
    assert response.status_code == 422, response.text


async def test_a_legal_stage_move_is_still_accepted(client, manager):
    rfq_id, _supplier, _name = await rfq_fixture(client, manager, manager, title="Stage move")
    response = await client.patch(f"/api/v1/rfqs/{rfq_id}", headers=manager["headers"],
                                  json={"stage": "negotiating"})
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "negotiating"


async def test_reading_a_lifecycle_does_not_write_one(client, manager):
    rfq = await _rfq()
    async with bound_session(slug="nile") as session:
        from app.db.models.entities import PurchaseOrder

        po = (await session.execute(
            select(PurchaseOrder).where(PurchaseOrder.rfq_id == rfq.id))).scalars().first()
        if po is None:
            return  # nothing to read on this database
        po_id = po.id
        before = int((await session.execute(
            select(func.count()).select_from(P2PStageEvent)
            .where(P2PStageEvent.po_id == po_id))).scalar_one())
    for _ in range(2):
        response = await client.get(f"/api/v1/purchase-orders/{po_id}/lifecycle",
                                    headers=manager["headers"])
        assert response.status_code == 200, response.text
    async with bound_session(slug="nile") as session:
        after = int((await session.execute(
            select(func.count()).select_from(P2PStageEvent)
            .where(P2PStageEvent.po_id == po_id))).scalar_one())
    assert after == before, "a GET must not add lifecycle rows"
