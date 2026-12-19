"""A reminder asked for on one RFQ must not run the tenant-wide sweep.

``POST /rfqs/{id}/reminders`` checked that the RFQ existed and then called
``send_reminders(session, tenant)``, which reminded the suppliers of every due RFQ in the tenant and
auto-closed every expired one. The path parameter did nothing except authorise the call.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from conftest import rfq_fixture
from sqlalchemy import select
from tenant_db import bound_session

from app.db.models.entities import RFQ, RFQSupplier


async def _two_rfqs(client, buyer, requester) -> tuple[str, str]:
    due_id, _supplier, _name = await rfq_fixture(client, buyer, requester, title="Reminder due")
    expired_id, _supplier2, _name2 = await rfq_fixture(client, buyer, requester, title="Reminder expired")
    async with bound_session(slug="nile") as session:
        due = (await session.execute(select(RFQ).where(RFQ.id == due_id))).scalar_one()
        expired = (await session.execute(select(RFQ).where(RFQ.id == expired_id))).scalar_one()
        due.deadline = datetime.now(UTC) + timedelta(days=1)
        expired.deadline = datetime.now(UTC) - timedelta(days=1)
        # The cadence waits two days after the invitation before reminding, so move it back in time;
        # otherwise the test would prove nothing about scoping.
        for row in (await session.execute(
                select(RFQSupplier).where(RFQSupplier.rfq_id == due_id))).scalars().all():
            row.sent_at = datetime.now(UTC) - timedelta(days=3)
            row.status = "sent"
        await session.commit()
    return due_id, expired_id


async def test_a_reminder_for_one_rfq_leaves_another_alone(client, buyer, manager, requester):
    due_id, expired_id = await _two_rfqs(client, buyer, requester)

    response = await client.post(f"/api/v1/rfqs/{due_id}/reminders", headers=manager["headers"])
    assert response.status_code == 200, response.text

    async with bound_session(slug="nile") as session:
        due_invites = (await session.execute(
            select(RFQSupplier).where(RFQSupplier.rfq_id == due_id))).scalars().all()
        expired_invites = (await session.execute(
            select(RFQSupplier).where(RFQSupplier.rfq_id == expired_id))).scalars().all()
        expired = (await session.execute(select(RFQ).where(RFQ.id == expired_id))).scalar_one()
    assert any((row.reminder_count or 0) > 0 for row in due_invites), "the named RFQ is reminded"
    assert all((row.reminder_count or 0) == 0 for row in expired_invites), "another RFQ is untouched"
    assert expired.status != "expired", "a per-RFQ reminder must not close anything"
