"""The tool boundary enforces the policy engine (FR-NEG-4, NFR-AI-2).

`requires_policy=True` used to be a comment: `send_message` reached `messaging.send_message`, which
only checks consent, blacklist, daily cap and contact hours, so agent-authored text with any price
in it could leave the building. These tests pin the gate at the tool boundary:

* the decision must come back from the handler, and it must say `allowed`,
* a message above the walk-away price, a commitment phrased as an acceptance, or a competitor name
  is refused before anything is sent,
* a refusal is recorded on the `tool_call` row.
"""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import func, select
from tenant_db import bound_session

from app.agents.tools import TOOLS, ToolContext, ToolSpec, invoke_tool
from app.db.models.entities import (
    RFQ,
    ChannelMessage,
    NegotiationPolicy,
    RFQSupplier,
    Supplier,
    Tenant,
    ToolCall,
    User,
)
from app.services import negotiation


async def _tenant(session) -> Tenant:
    return (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()


async def _sourcer(session, tenant) -> User:
    return (await session.execute(
        select(User).where(User.tenant_id == tenant.id, User.email == "manager@nile.example.com")
    )).scalar_one()


async def _rfq_and_supplier(session, tenant) -> tuple[RFQ, Supplier]:
    rfq = (await session.execute(
        select(RFQ).where(RFQ.tenant_id == tenant.id).order_by(RFQ.created_at)
    )).scalars().first()
    invitation = (await session.execute(
        select(RFQSupplier).where(RFQSupplier.rfq_id == rfq.id)
    )).scalars().first()
    supplier = (await session.execute(
        select(Supplier).where(Supplier.id == invitation.supplier_id)
    )).scalar_one()
    return rfq, supplier


async def _policy(session, tenant, rfq, *, walkaway: str = "21000",
                  mode: str = "draft_only") -> NegotiationPolicy:
    return await negotiation.upsert_policy(
        session, tenant, rfq=rfq, supplier_id=None, target_price=Decimal("20000"),
        walkaway_price=Decimal(walkaway), max_rounds=3, allowed_concessions=["payment_terms"],
        tone="professional", mode=mode, value_threshold=Decimal("0"),
        currency=rfq.currency, created_by=None,
    )


async def _outbound_count(session, tenant_id: str, supplier_id: str) -> int:
    return int((await session.execute(
        select(func.count()).select_from(ChannelMessage)
        .where(ChannelMessage.tenant_id == tenant_id, ChannelMessage.supplier_id == supplier_id,
               ChannelMessage.direction == "outbound")
    )).scalar_one())


async def test_a_message_above_the_walkaway_price_never_leaves_the_building():
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        rfq, supplier = await _rfq_and_supplier(session, tenant)
        await _policy(session, tenant, rfq, walkaway="21000")
        buyer = await _sourcer(session, tenant)
        before = await _outbound_count(session, tenant.id, supplier.id)

        result = await invoke_tool(
            session, tenant,
            ToolContext(tenant_id=tenant.id, user_id=buyer.id, rfq_id=rfq.id, task="negotiation"),
            "send_message",
            {"rfq_id": rfq.id, "supplier_id": supplier.id, "subject": "Counter-offer",
             "body": "We can do 25,000 EGP per ton, that is our best.", "channel": "email"},
        )

        assert result["_ok"] is False
        assert result.get("blocked_by") == "policy"
        assert "BLOCK_ABOVE_WALKAWAY" in result["codes"]
        assert await _outbound_count(session, tenant.id, supplier.id) == before, \
            "a refused message must not be sent"
        await session.rollback()


async def test_a_clean_question_is_allowed_and_sent(monkeypatch):
    # The send must not depend on the wall clock of whoever runs the suite.
    monkeypatch.setattr("app.services.policy_engine._outside_working_hours", lambda ctx: False)
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        rfq, supplier = await _rfq_and_supplier(session, tenant)
        # semi_auto lets the policy engine itself authorise the send; draft_only would keep it for a
        # human, which is a different (and also correct) outcome tested separately.
        await _policy(session, tenant, rfq, walkaway="21000", mode="semi_auto")
        buyer = await _sourcer(session, tenant)
        before = await _outbound_count(session, tenant.id, supplier.id)

        result = await invoke_tool(
            session, tenant,
            ToolContext(tenant_id=tenant.id, user_id=buyer.id, rfq_id=rfq.id, task="negotiation"),
            "send_message",
            {"rfq_id": rfq.id, "supplier_id": supplier.id, "subject": "Delivery",
             "body": "Could you confirm the lead time for 30 t?", "channel": "email"},
        )

        assert result["_ok"] is True, result
        assert result["policy"]["allowed"] is True
        assert result["policy"]["action"] == "send"
        assert await _outbound_count(session, tenant.id, supplier.id) == before + 1
        await session.rollback()


async def test_a_message_that_reads_as_an_acceptance_is_blocked():
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        rfq, supplier = await _rfq_and_supplier(session, tenant)
        await _policy(session, tenant, rfq)
        buyer = await _sourcer(session, tenant)
        before = await _outbound_count(session, tenant.id, supplier.id)

        result = await invoke_tool(
            session, tenant,
            ToolContext(tenant_id=tenant.id, user_id=buyer.id, rfq_id=rfq.id, task="negotiation"),
            "send_message",
            {"rfq_id": rfq.id, "supplier_id": supplier.id, "subject": "Order",
             "body": "We accept your offer and confirm the order at 20,000 EGP.", "channel": "email"},
        )

        assert result["_ok"] is False
        assert "BLOCK_ACCEPT_INTENT" in result["codes"]
        assert await _outbound_count(session, tenant.id, supplier.id) == before
        await session.rollback()


async def test_a_competitor_name_in_the_text_is_blocked():
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        rfq, supplier = await _rfq_and_supplier(session, tenant)
        await _policy(session, tenant, rfq)
        buyer = await _sourcer(session, tenant)
        # A real competitor on the same RFQ, so the confidentiality scan has a name to find.
        other = (await session.execute(
            select(Supplier).join(RFQSupplier, RFQSupplier.supplier_id == Supplier.id)
            .where(RFQSupplier.rfq_id == rfq.id, Supplier.id != supplier.id)
        )).scalars().first()
        assert other is not None

        result = await invoke_tool(
            session, tenant,
            ToolContext(tenant_id=tenant.id, user_id=buyer.id, rfq_id=rfq.id, task="negotiation"),
            "send_message",
            {"rfq_id": rfq.id, "supplier_id": supplier.id, "subject": "Price",
             "body": f"{other.name} quoted less than you did.", "channel": "email"},
        )

        assert result["_ok"] is False
        assert "BLOCK_COMPETITOR_DISCLOSURE" in result["codes"]
        await session.rollback()


async def test_no_negotiation_policy_means_no_message():
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        rfq, supplier = await _rfq_and_supplier(session, tenant)
        for row in (await session.execute(
            select(NegotiationPolicy).where(NegotiationPolicy.rfq_id == rfq.id)
        )).scalars().all():
            row.is_active = False
        await session.flush()
        buyer = await _sourcer(session, tenant)

        result = await invoke_tool(
            session, tenant,
            ToolContext(tenant_id=tenant.id, user_id=buyer.id, rfq_id=rfq.id, task="negotiation"),
            "send_message",
            {"rfq_id": rfq.id, "supplier_id": supplier.id, "subject": "Hello",
             "body": "Any news?", "channel": "email"},
        )

        assert result["_ok"] is False
        assert "BLOCK_NO_POLICY" in result["codes"]
        await session.rollback()


async def test_a_policy_tool_that_returns_no_decision_is_refused():
    """The backstop: a handler that forgets to prove its decision cannot act."""

    async def _forgetful(session, tenant, ctx, data):  # noqa: ANN001
        return {"ok": True, "sent": 1}

    from app.agents.tools import SendRfqIn

    TOOLS["__test_forgetful_send"] = ToolSpec("__test_forgetful_send", "test only", SendRfqIn, "rfq:send",
                                              _forgetful, mutating=True, requires_policy=True)
    try:
        async with bound_session(slug="nile") as session:
            tenant = await _tenant(session)
            rfq, _supplier = await _rfq_and_supplier(session, tenant)
            buyer = await _sourcer(session, tenant)
            result = await invoke_tool(
                session, tenant, ToolContext(tenant_id=tenant.id, user_id=buyer.id, task="rfq"),
                "__test_forgetful_send", {"rfq_id": rfq.id},
            )
            assert result["_ok"] is False
            assert result["codes"] == ["BLOCK_NO_POLICY_DECISION"]
            await session.rollback()
    finally:
        TOOLS.pop("__test_forgetful_send", None)


async def test_a_refused_tool_call_is_audited_as_blocked():
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        rfq, supplier = await _rfq_and_supplier(session, tenant)
        await _policy(session, tenant, rfq, walkaway="21000")
        buyer = await _sourcer(session, tenant)

        await invoke_tool(
            session, tenant,
            ToolContext(tenant_id=tenant.id, user_id=buyer.id, rfq_id=rfq.id, task="negotiation"),
            "send_message",
            {"rfq_id": rfq.id, "supplier_id": supplier.id, "subject": "Price",
             "body": "How about 30,000 EGP?", "channel": "email"},
        )
        await session.flush()
        row = (await session.execute(
            select(ToolCall).where(ToolCall.tenant_id == tenant.id, ToolCall.tool_name == "send_message")
            .order_by(ToolCall.created_at.desc()).limit(1)
        )).scalar_one()
        assert row.status == "blocked"
        assert "BLOCK_ABOVE_WALKAWAY" in (row.error or "")
        await session.rollback()
