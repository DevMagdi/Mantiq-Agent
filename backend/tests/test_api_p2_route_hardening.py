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

import os

from conftest import rfq_fixture
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from tenant_db import bind, bound_session, tenant_id_for

from app.db.models.entities import RFQ, P2PStageEvent, Tenant


async def _rfq() -> RFQ:
    async with bound_session(slug="nile") as session:
        tenant = (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()
        return (await session.execute(
            select(RFQ).where(RFQ.tenant_id == tenant.id).order_by(RFQ.created_at))).scalars().first()


async def test_the_rfq_detail_does_not_hand_out_web_form_tokens(client, buyer, manager, requester):
    rfq_id, _supplier, _name = await rfq_fixture(client, buyer, requester, title="Token check")
    detail = await client.get(f"/api/v1/rfqs/{rfq_id}", headers=manager["headers"])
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


async def test_auto_negotiation_needs_its_own_permission(client, buyer, manager, requester,
                                                          controller):
    """Automatic negotiation is its own authority, held by the role that sources and bargains.

    The manager holds ``negotiation:auto``, so enabling it on a live RFQ is his to do. The controller
    holds ``rfq:read`` to approve the record but not the bargaining authority, and is refused - the
    capability does not come for free with the read.
    """
    rfq_id, _supplier, _name = await rfq_fixture(client, buyer, requester, title="Auto mode")
    allowed = await client.patch(f"/api/v1/rfqs/{rfq_id}", headers=manager["headers"],
                                 json={"mode": "auto"})
    assert allowed.status_code == 200, allowed.text
    refused = await client.patch(f"/api/v1/rfqs/{rfq_id}", headers=controller["headers"],
                                 json={"mode": "auto"})
    assert refused.status_code == 403, refused.text


async def test_a_legal_stage_move_is_still_accepted(client, manager):
    rfq_id, _supplier, _name = await rfq_fixture(client, manager, manager, title="Stage move")
    response = await client.patch(f"/api/v1/rfqs/{rfq_id}", headers=manager["headers"],
                                  json={"stage": "negotiating"})
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "negotiating"


async def _awarded_order(client, manager, buyer, requester, finance, admin) -> str:
    """An order the award path issued, so the read below has one to read.

    The property under test is a GET that must not write, and it can only be tested on an order that
    exists. Taking whichever order the seed happened to leave behind made that a coin toss: on a
    database whose first RFQ never produced one, the test found nothing, returned, and passed with no
    assertion at all. So this walks the product's own path - requisition, RFQ, supplier reply, award
    approval - and returns the order the award issued.
    """
    rfq_id, supplier_id, _name = await rfq_fixture(client, buyer, requester, title="Lifecycle read")
    reply = await client.post(f"/api/v1/rfqs/{rfq_id}/simulate-reply", headers=manager["headers"], json={
        "supplier_id": supplier_id, "kind": "text", "unit_price": "1000", "lead_time_days": 7,
    })
    assert reply.status_code in {200, 201}, reply.text
    matrix = (await client.get(f"/api/v1/rfqs/{rfq_id}/comparison", headers=manager["headers"])).json()
    offer_id = matrix["columns"][0]["offer_id"]
    requested = await client.post(f"/api/v1/rfqs/{rfq_id}/request-approval", headers=manager["headers"],
                                  json={"offer_ids": [offer_id]})
    assert requested.status_code in {200, 201}, requested.text
    approvers = {"procurement_manager": admin, "finance_approver": finance}
    for step in requested.json()["approvals"]:
        persona = approvers[step["role"]]
        decided = await client.post(f"/api/v1/approvals/{step['id']}/decide",
                                    headers=persona["headers"],
                                    json={"decision": "approve", "comment": "Within budget"})
        assert decided.status_code == 200, decided.text
    orders = (await client.get("/api/v1/purchase-orders", headers=buyer["headers"],
                               params={"page_size": 100})).json()["items"]
    mine = [row for row in orders if row.get("rfq_id") == rfq_id]
    assert mine, "an approved award must issue the purchase order this test reads"
    return mine[0]["id"]


async def _drop_po_issued_stage(po_id: str) -> None:
    """Remove the order's po_issued stage row: the state the read below has to start from.

    Migration 0015 revokes UPDATE and DELETE on `p2p_stage_event` from `procureai_app`, because the
    P2P stage history is append-only for the application role. That revoke is a property of the
    product, not an obstacle to be removed for a test, so this one setup write crosses to the owner
    DSN where the run has one. Where it has none - the SQLite job - the bound application session
    does it, and that is safe there and only there: SQLite has no roles, no privileges and no
    policies to violate, so the same DELETE is an ordinary write.
    """
    owner_url = os.environ.get("OWNER_DATABASE_URL", "")
    if not owner_url:
        async with bound_session(slug="nile") as session:
            await _delete_po_issued(session, po_id)
        return
    engine = create_async_engine(owner_url)
    try:
        async with AsyncSession(engine) as session:
            # The owner role bypasses the policies, but the harness's own guard still refuses a
            # tenant-scoped write on a session with no tenant bound - and this row does belong to a
            # tenant. So the owner session is bound rather than the guard switched off: the delete stays
            # scoped to the tenant it belongs to, and allow_unbound_writes keeps its meaning for the
            # cases that really have no tenant.
            await bind(session, await tenant_id_for("nile"))
            await _delete_po_issued(session, po_id)
    finally:
        await engine.dispose()


async def _delete_po_issued(session, po_id: str) -> None:  # noqa: ANN001 - AsyncSession
    issued = (await session.execute(
        select(P2PStageEvent).where(P2PStageEvent.po_id == po_id,
                                    P2PStageEvent.stage == "po_issued"))).scalars().first()
    assert issued is not None, "the award records the stage it reached"
    await session.delete(issued)
    await session.commit()


async def test_reading_a_lifecycle_does_not_write_one(client, manager, buyer, requester, finance, admin):
    po_id = await _awarded_order(client, manager, buyer, requester, finance, admin)
    # The read can only be caught writing if there is something left to write. A healthy order is
    # already fully recorded - the award recorded every stage it reached - so a GET that re-records the
    # current stage is a no-op and the count could not tell the two behaviours apart. Dropping the
    # order's current stage leaves the recorded history one step behind its evidence, which is the
    # state an imported order or one recorded by an older deployment is in, and the state in which a
    # read that records does write.
    await _drop_po_issued_stage(po_id)
    # The setup has to be proven, not assumed: a silent no-op on either path - the owner DSN that was
    # not reached, the bound session that deleted nothing - would leave a fully recorded order and a
    # green test that proves nothing, which is the vacuity this file exists to close.
    async with bound_session(slug="nile") as session:
        left = int((await session.execute(
            select(func.count()).select_from(P2PStageEvent)
            .where(P2PStageEvent.po_id == po_id,
                   P2PStageEvent.stage == "po_issued"))).scalar_one())
    assert left == 0, "the setup did not remove the stage row, so the read below would prove nothing"
    async with bound_session(slug="nile") as session:
        before = int((await session.execute(
            select(func.count()).select_from(P2PStageEvent)
            .where(P2PStageEvent.po_id == po_id))).scalar_one())
    assert before > 0, "the earlier stages are on record; an empty count would prove nothing"
    for _ in range(2):
        response = await client.get(f"/api/v1/purchase-orders/{po_id}/lifecycle",
                                    headers=manager["headers"])
        assert response.status_code == 200, response.text
        assert response.json()["current"] == "po_issued", response.json()["current"]
    async with bound_session(slug="nile") as session:
        after = int((await session.execute(
            select(func.count()).select_from(P2PStageEvent)
            .where(P2PStageEvent.po_id == po_id))).scalar_one())
    assert after == before, "a GET must not add lifecycle rows"
