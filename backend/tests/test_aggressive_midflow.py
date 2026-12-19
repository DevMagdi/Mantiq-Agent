"""The awkward moments, not the ordinary ones.

Every test here asks what happens when something changes *during* a flow, or when the same thing is
asked for twice: the permission taken away between the read and the write, the session that is no
longer valid, a body that arrives cut in half, two identical requests that overlap.

Each of these is a place where the answer is allowed to be a refusal but is never allowed to be a
success, a 500, or a silent partial write.
"""
from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy import select
from tenant_db import bound_session

from app.db.models.entities import User

pytestmark = pytest.mark.asyncio


async def _supplier_payload(name: str) -> dict:
    return {"name": name, "country": "EG", "city": "Cairo", "categories": ["MRO & General"]}


async def _tenant_id_of(user_id: str) -> str:
    async with bound_session(slug="nile") as session:
        return (await session.execute(select(User.tenant_id).where(User.id == user_id))).scalar_one()


async def _stored_supplier_names(tenant_id: str) -> list[str]:
    """Read the rows, not the list endpoint.

    Asserting on a list response would only prove the endpoint's own filter, and a page that hides a
    row would make the assertion pass for the wrong reason. The session is bound to the tenant
    because under row-level security an unbound session sees no rows at all, which would make every
    "the name is not there" assertion true for the wrong reason again.
    """
    from app.db.models.entities import Supplier

    async with bound_session(slug="nile") as session:
        session.info["tenant_id"] = tenant_id
        rows = (await session.execute(
            select(Supplier.name).where(Supplier.tenant_id == tenant_id))).scalars().all()
    return list(rows)


async def test_a_permission_taken_away_mid_flow_is_refused_on_the_next_action(client, buyer, manager) -> None:
    """The role is removed between two calls, not before sign-in.

    Permissions are resolved from the user row on every request, so a role taken away has to bite on
    the very next call - not at the next sign-in, and not at token expiry. A session that keeps its
    powers after the role is gone is the difference between revoking access and pretending to.
    """
    first = await client.post("/api/v1/suppliers", headers=manager["headers"],
                              json=await _supplier_payload("Midflow Allowed Co"))
    assert first.status_code in {200, 201}, first.text

    async with bound_session(slug="nile") as session:
        user = (await session.execute(select(User).where(User.id == manager["user"]["id"]))).scalar_one()
        user.roles = ["warehouse"]
        user.primary_role = "warehouse"
        await session.commit()

    try:
        second = await client.post("/api/v1/suppliers", headers=manager["headers"],
                                   json=await _supplier_payload("Midflow Refused Co"))
        assert second.status_code == 403, second.text
        assert "Midflow Refused Co" not in await _stored_supplier_names(await _tenant_id_of(buyer["user"]["id"]))
    finally:
        # The fixtures are session-scoped: leave the buyer able to buy for the tests that follow.
        async with bound_session(slug="nile") as session:
            user = (await session.execute(select(User).where(User.id == manager["user"]["id"]))).scalar_one()
            user.roles = ["procurement_manager"]
            user.primary_role = "procurement_manager"
            await session.commit()


async def test_a_session_that_stops_being_valid_mid_flow_is_refused(client, requester) -> None:
    """The account is deactivated between two calls, the way an offboarding does it.

    The access token is still signed and unexpired, so the only thing standing between a revoked
    person and the next write is the server re-reading the account on every request. A token that
    keeps working after the account is gone is revocation in name only.
    """
    before = await client.get("/api/v1/requests", headers=requester["headers"])
    assert before.status_code == 200, before.text

    async with bound_session(slug="nile") as session:
        user = (await session.execute(select(User).where(User.id == requester["user"]["id"]))).scalar_one()
        user.is_active = False
        await session.commit()

    from app.db.models.entities import PurchaseRequisition

    async with bound_session(slug="nile") as session:
        session.info["tenant_id"] = await _tenant_id_of(requester["user"]["id"])
        before_rows = len((await session.execute(select(PurchaseRequisition.id))).scalars().all())

    try:
        after = await client.post("/api/v1/intake/text", headers=requester["headers"],
                                  json={"text": "We need 5 tonnes of 8mm rebar for the Sadat plant, "
                                                "needed within two weeks."})
        assert after.status_code == 401, after.text

        async with bound_session(slug="nile") as session:
            session.info["tenant_id"] = await _tenant_id_of(requester["user"]["id"])
            after_rows = len((await session.execute(select(PurchaseRequisition.id))).scalars().all())
        assert after_rows == before_rows, "a deactivated account's request created a requisition anyway"
    finally:
        async with bound_session(slug="nile") as session:
            user = (await session.execute(select(User).where(User.id == requester["user"]["id"]))).scalar_one()
            user.is_active = True
            await session.commit()


@pytest.mark.parametrize(
    "body",
    [
        '{"name": "Truncated Co", "country": "EG"',   # cut mid-object
        '{"name": "Truncated Co", "country": ',        # cut mid-value
        "",                                            # empty
        '{"name": null}',                              # present but not a string
        '{"name": "' + "x" * 5000 + '"}',              # 5000 characters where a name belongs
    ],
)
async def test_a_broken_body_is_refused_without_a_server_error(client, buyer, manager, body: str) -> None:
    """Malformed input is the client's problem: 4xx, never 500, and nothing half-created.

    The positive control comes first on purpose: if the route were forbidden for everyone, every
    parameter below would still be a 4xx and the whole test would prove nothing.
    """
    control = await client.post("/api/v1/suppliers", headers=manager["headers"],
                                json=await _supplier_payload(f"Control {uuid.uuid4().hex[:6]}"))
    assert control.status_code == 201, control.text

    response = await client.post("/api/v1/suppliers", headers={**manager["headers"],
                                                               "content-type": "application/json"},
                                 content=body.encode())
    assert 400 <= response.status_code < 500, f"{response.status_code}: {response.text[:300]}"
    assert "Truncated Co" not in await _stored_supplier_names(await _tenant_id_of(buyer["user"]["id"]))


async def test_the_same_create_fired_twice_at_once_does_not_corrupt_anything(client, buyer, manager) -> None:
    """Two identical creates that overlap, on an operation with no idempotency key.

    Supplier creation carries no client-supplied key, so the server cannot know two identical bodies
    are one intent - and two companies really can share a name. What it must not do is answer with a
    500, lose one of the writes, or leave a half-built row behind. Both bookings are legitimate; a
    crash or a phantom row is not.
    """
    # A name of its own per run: the suppliers this test creates are committed by the API, so a fixed
    # name would count the rows left by every earlier run and report a phantom duplicate.
    name = f"Double Fire Co {uuid.uuid4().hex[:8]}"
    payload = await _supplier_payload(name)

    async def create(manager) -> int:
        response = await client.post("/api/v1/suppliers", headers=manager["headers"], json=payload)
        return response.status_code

    statuses = await asyncio.gather(create(manager), create(manager))
    assert all(code < 500 for code in statuses), f"a simultaneous duplicate produced a server error: {statuses}"
    assert 201 in statuses, f"neither create was accepted, so this proves nothing: {statuses}"

    names = await _stored_supplier_names(await _tenant_id_of(buyer["user"]["id"]))
    rows = names.count(name)
    assert rows == statuses.count(201), (
        f"{rows} stored rows for {statuses.count(201)} accepted creates: {statuses} - a write was "
        "lost or duplicated beyond what the responses said"
    )
