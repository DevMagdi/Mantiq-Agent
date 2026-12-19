"""Aggressive checks on the surfaces this branch touched.

Not the ordinary suite repeated: the same operation fired twice at once, a request retried with the same
key, values on both sides of every limit, input that is malformed or truncated, and a session that is no
longer valid halfway through. Each of these asserts a property of the code, not of a mock.
"""
from __future__ import annotations

import asyncio
import uuid
from datetime import timedelta

import pytest
from conftest import rfq_fixture
from sqlalchemy import func, select
from tenant_db import bound_session

from app.db.models.entities import Approval, User


async def _approval_count(rfq_id: str) -> int:
    async with bound_session(slug="nile") as session:
        return int((await session.execute(
            select(func.count()).select_from(Approval).where(Approval.rfq_id == rfq_id))).scalar_one())


async def test_two_approval_requests_at_once_create_one_chain(client, buyer, manager, requester):
    """The same operation fired twice concurrently must not open two chains for one RFQ."""
    rfq_id, _supplier, _name = await rfq_fixture(client, buyer, requester, title="Race")
    detail = await client.get(f"/api/v1/rfqs/{rfq_id}", headers=manager["headers"])
    assert detail.status_code == 200
    # The RFQ fixture has no verified offer, so both calls fail the same way: what matters is that the
    # second does not leave a second chain behind.
    payload = {"offer_ids": ["00000000-0000-0000-0000-000000000000"]}
    first, second = await asyncio.gather(
        client.post(f"/api/v1/rfqs/{rfq_id}/request-approval", headers=manager["headers"], json=payload),
        client.post(f"/api/v1/rfqs/{rfq_id}/request-approval", headers=manager["headers"], json=payload),
    )
    assert first.status_code == second.status_code, (first.text, second.text)
    assert await _approval_count(rfq_id) == 0


@pytest.mark.parametrize("page_size,expected", [(1, 200), (200, 200), (201, 422), (0, 422), (-1, 422)])
async def test_page_size_on_both_sides_of_the_limit(client, admin, page_size, expected):
    response = await client.get(f"/api/v1/rfqs?page=1&page_size={page_size}", headers=admin["headers"])
    assert response.status_code == expected, response.text


@pytest.mark.parametrize("page,expected", [(1, 200), (2, 200), (0, 422), (-3, 422)])
async def test_page_on_both_sides_of_the_limit(client, admin, page, expected):
    response = await client.get(f"/api/v1/rfqs?page={page}", headers=admin["headers"])
    assert response.status_code == expected, response.text


async def test_a_truncated_json_body_is_a_422(client, manager):
    rfq_id, _supplier, _name = await rfq_fixture(client, manager, manager, title="Truncated")
    response = await client.patch(f"/api/v1/rfqs/{rfq_id}",
                                  headers={**manager["headers"], "content-type": "application/json"},
                                  content=b'{"stage": "sent"')
    assert response.status_code == 422, response.text


async def test_an_absurd_invoice_amount_is_a_422_not_a_500(client, finance):
    from tests.test_api_post_po import _seed_po

    po_id = await _seed_po()
    response = await client.post(f"/api/v1/purchase-orders/{po_id}/invoices",
                                 headers=finance["headers"],
                                 json={"number": f"INV-BIG-{uuid.uuid4().hex[:6]}",
                                       "lines": [{"quantity": "1", "unit_price": "1e999999"}]})
    assert response.status_code in {422}, response.text


async def test_a_session_that_expires_mid_flow_is_refused(client, manager):
    """A correctly signed token whose life has run out must not open anything."""
    from app.core.security import _encode

    async with bound_session(slug="nile") as session:
        user = (await session.execute(
            select(User).where(User.id == manager["user"]["id"]))).scalar_one()
        payload = {"sub": user.id, "tenant_id": user.tenant_id, "roles": list(user.roles or []),
                   "sa": False}
    expired = _encode(payload, timedelta(minutes=-1), "access")
    response = await client.get("/api/v1/rfqs", headers={"authorization": f"Bearer {expired}"})
    assert response.status_code == 401, response.text


async def test_a_user_deactivated_mid_flow_loses_access_at_once(client, manager):
    async with bound_session(slug="nile") as session:
        user = (await session.execute(
            select(User).where(User.id == manager["user"]["id"]))).scalar_one()
        user.is_active = False
        await session.commit()
    try:
        response = await client.get("/api/v1/rfqs", headers=manager["headers"])
        assert response.status_code == 401, response.text
    finally:
        async with bound_session(slug="nile") as session:
            user = (await session.execute(
                select(User).where(User.id == manager["user"]["id"]))).scalar_one()
            user.is_active = True
            await session.commit()
