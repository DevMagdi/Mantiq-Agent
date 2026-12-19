"""One live RFQ per requisition; a replacement supersedes and keeps the old one for the audit trail."""
from __future__ import annotations

from conftest import unique
from sqlalchemy import select
from tenant_db import bound_session

from app.db.models.entities import RFQ


async def _requisition(client, requester, manager) -> str:
    csv = b"description,quantity,uom,target_price,currency\nRebar 16mm B420D,10,ton,20000,EGP\n"
    preview = await client.post("/api/v1/intake/excel/preview", headers=requester["headers"],
                                files={"file": ("pr.csv", csv, "text/csv")})
    p = preview.json()
    made = await client.post("/api/v1/intake/excel/confirm", headers=requester["headers"], json={
        "attachment_id": p["attachment_id"], "mapping": p["suggested_mapping"], "rows": p["rows"], "title": unique("PR")})
    pr = made.json()["id"]
    detail = (await client.get(f"/api/v1/requests/{pr}", headers=requester["headers"])).json()
    for q in detail["clarifications"]:
        await client.post(f"/api/v1/requests/{pr}/clarifications/{q['id']}/answer", headers=requester["headers"],
                          json={"answer": "per spec", "waive": False})
    assert (await client.post(f"/api/v1/requests/{pr}/submit", headers=requester["headers"])).status_code in (200, 201)
    return pr


async def _suppliers(client, manager, buyer) -> list[str]:
    rows = (await client.get("/api/v1/suppliers", headers=manager["headers"], params={"page_size": 3})).json()["items"]
    return [r["id"] for r in rows[:2]]


async def test_a_second_live_rfq_is_refused_and_a_replacement_supersedes(client, buyer, requester, manager):
    pr = await _requisition(client, requester, manager)
    sup = await _suppliers(client, manager, buyer)
    first = await client.post("/api/v1/rfqs", headers=manager["headers"], json={"pr_id": pr, "supplier_ids": sup})
    assert first.status_code == 201, first.text
    twin = await client.post("/api/v1/rfqs", headers=manager["headers"], json={"pr_id": pr, "supplier_ids": sup})
    assert twin.status_code == 409
    body = twin.json()
    assert body["code"] == "rfq_already_open" and body["open_rfq_code"] == first.json()["code"]

    replacement = await client.post("/api/v1/rfqs", headers=manager["headers"],
                                    json={"pr_id": pr, "supplier_ids": sup, "supersede": True})
    assert replacement.status_code == 201, replacement.text
    async with bound_session(slug="nile") as session:
        old = (await session.execute(select(RFQ).where(RFQ.id == first.json()["id"]))).scalar_one()
        new = (await session.execute(select(RFQ).where(RFQ.id == replacement.json()["id"]))).scalar_one()
        assert old.status == "cancelled" and old.closed_at is not None, "the old RFQ is cancelled, not deleted"
        assert "Superseded by" in old.notes
        assert new.supersedes_id == old.id and new.status == "draft"


async def test_a_finished_rfq_does_not_block_a_new_one(client, buyer, manager, requester):
    pr = await _requisition(client, requester, manager)
    sup = await _suppliers(client, manager, buyer)
    first = await client.post("/api/v1/rfqs", headers=manager["headers"], json={"pr_id": pr, "supplier_ids": sup})
    assert (await client.post(f"/api/v1/rfqs/{first.json()['id']}/close", headers=manager["headers"])).status_code == 200
    again = await client.post("/api/v1/rfqs", headers=manager["headers"], json={"pr_id": pr, "supplier_ids": sup})
    assert again.status_code == 201, again.text
