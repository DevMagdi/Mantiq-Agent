"""A question that names a document code of the wrong shape must be answered, not crash.

`classify` gives a question the `document_status` intent two ways: the text carries a well-formed
code (`RFQ-2026-00012`), or it merely says "status" / "where is" / "track". The second route is
reached by "what is the status of RFQ-2026-0001" - a code with four digits instead of five - and
`ask` then read `DOC_CODE.search(text.upper()).group(0)` without checking for a match. Indexing into
None raised AttributeError and the endpoint answered 500, on a question the product is supposed to
answer with "I cannot find that document".

The reply here is the same one `_document_status` gives for a code that resolves to no row, so a
caller cannot tell a malformed code from an unknown one - which is what it should be, because neither
names a document.
"""
from __future__ import annotations

from sqlalchemy import select

from app.core.rbac import permissions_for
from app.db.models.entities import Tenant, User
from app.db.session import SessionLocal, tenant_session
from app.services import assistant


async def _tenant() -> Tenant:
    async with SessionLocal() as session:
        return (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()


async def _ask(tenant_id: str, email: str, text: str) -> dict:
    async with tenant_session(tenant_id) as session:
        user = (await session.execute(select(User).where(User.email == email))).scalar_one()
        permissions = permissions_for(user.roles or [], user.is_superadmin)
        result = await assistant.ask(session, (await session.execute(
            select(Tenant).where(Tenant.id == tenant_id))).scalar_one(), user, permissions, text=text)
        await session.rollback()
        return result


async def test_a_code_of_another_shape_answers_cannot_find_instead_of_crashing():
    tenant = await _tenant()
    # Four digits in the sequence, not five: no document code matches, and "status" is what puts the
    # question in the document_status intent.
    result = await _ask(tenant.id, "requester@nile.example.com", "What is the status of RFQ-2026-0001?")
    assert result["ok"] is True
    assert result["intent"] == "document_status"
    assert result["blocked_code"] == "ASSISTANT_NOT_FOUND"
    assert "cannot find" in result["answer_en"].lower()
    assert result["data"] == {}
    assert result["citations"] == []


async def test_a_well_formed_code_that_names_no_document_still_answers_cannot_find():
    """The guard must not swallow the normal path: a real-shaped code still goes to the lookup."""
    tenant = await _tenant()
    result = await _ask(tenant.id, "requester@nile.example.com", "Where is PO-2099-00001?")
    assert result["ok"] is True
    assert result["intent"] == "document_status"
    assert result["blocked_code"] == "ASSISTANT_NOT_FOUND"
