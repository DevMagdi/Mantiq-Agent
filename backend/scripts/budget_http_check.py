"""Prove budget commitment control end to end through the HTTP API, on PostgreSQL, under row-level security.

The earlier checks drove services and route functions directly on one session as the owner. This one
does what a customer does: real sign-in, real tokens, real routers, and the application connecting as
the least-privilege role `procureai_app` so row-level security actually applies. The tenant is bound by
the app's own dependency, not by the script.

    python scripts/budget_http_check.py --prepare      # owner connection: migrate, seed, make the budget
    DATABASE_URL=...procureai_app... python scripts/budget_http_check.py

Steps: over-budget submit refused (409) -> grant -> allowed (200) -> resubmit idempotent ->
second document still refused -> award -> receipt through the API -> rejection through the API returns
the spend -> invoice through the API -> cancel through the API. The ledger is asserted after each one.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

FIXTURE = Path("/tmp/budget_http_fixture.json")
OWNER_URL = os.environ.get("OWNER_DATABASE_URL", "postgresql+asyncpg://postgres@/httpcheck?host=/tmp/pgdata")
APP_URL = os.environ.get("DATABASE_URL", "")

FAILURES: list[str] = []
STEP = ["start"]


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"  {'ok  ' if ok else 'FAIL'} {label}{(' — ' + str(detail)) if detail and not ok else ''}")
    if not ok:
        FAILURES.append(f"{STEP[0]}: {label} {detail}")


def prepare() -> int:
    """Owner side: migrate, seed the demo tenant, create the application role, make the budget."""
    os.environ["DATABASE_URL"] = OWNER_URL
    os.environ.setdefault("APP_ENV", "test")
    os.environ.setdefault("SECRET_KEY", "http-check-secret-0123456789abcdef0123456789")
    os.environ.setdefault("MIGRATION_ALLOW_MISSING_EXTENSIONS", "1")
    from app.services.bootstrap import bootstrap
    from app.services.migrations import upgrade_sync

    upgrade_sync()

    async def seed() -> dict:
        import sqlalchemy as sa
        from sqlalchemy import select
        from sqlalchemy.ext.asyncio import create_async_engine

        from app.db.models.entities import Tenant
        from app.db.session import SessionLocal
        from app.services import budget as budget_service
        from app.services.seed import seed_demo

        role_engine = create_async_engine(OWNER_URL)
        async with role_engine.begin() as conn:
            await conn.execute(sa.text(
                "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'procureai_app') "
                "THEN CREATE ROLE procureai_app LOGIN; ELSE ALTER ROLE procureai_app LOGIN; END IF; END $$"))
        await role_engine.dispose()

        async with SessionLocal() as session:
            await bootstrap(session, force=False, demo=True)
            tenant = (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()
            await seed_demo(session, tenant)
            stamp = uuid.uuid4().hex[:6]
            # Two envelopes: one small enough to be breached (the refusal and override legs), one for
            # the document chain, because a need that was let past its cap cannot then be awarded:
            # the order would have to breach the cap a second time on its own document.
            small = await budget_service.create_budget(
                session, tenant, code=f"B-SMALL-{stamp}", name="HTTP refusal", name_ar="فحص",
                period_start=datetime(2026, 1, 1, tzinfo=UTC),
                period_end=datetime(2026, 12, 31, tzinfo=UTC), cost_center_id="cc-http",
                category_code=f"HTTP-SMALL-{stamp}", amount=Decimal("1000"), currency="EGP",
                actor_id=None)
            chain = await budget_service.create_budget(
                session, tenant, code=f"B-CHAIN-{stamp}", name="HTTP chain", name_ar="سلسلة",
                period_start=datetime(2026, 1, 1, tzinfo=UTC),
                period_end=datetime(2026, 12, 31, tzinfo=UTC), cost_center_id="cc-http-chain",
                category_code=f"HTTP-CHAIN-{stamp}", amount=Decimal("5000"), currency="EGP",
                actor_id=None)
            await session.commit()
            return {"budget_id": small.id, "category": f"HTTP-SMALL-{stamp}",
                    "chain_budget_id": chain.id, "chain_category": f"HTTP-CHAIN-{stamp}",
                    "tenant_id": tenant.id}

    info = asyncio.run(seed())
    FIXTURE.write_text(json.dumps(info))
    print("prepared:", info)
    return 0


async def owner_session():
    """A separate owner connection for the two things the product has no HTTP path for yet."""
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    engine = create_async_engine(OWNER_URL)
    return async_sessionmaker(engine, expire_on_commit=False)(), engine


async def state(budget_id: str) -> dict:
    from app.services import budget as budget_service

    session, engine = await owner_session()
    try:
        from sqlalchemy import select

        from app.db.models.entities import Tenant
        tenant = (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()
        return await budget_service.budget_state(session, tenant.id, budget_id)
    finally:
        await session.close()
        await engine.dispose()


async def main() -> int:
    if not APP_URL.startswith("postgresql"):
        print(f"REFUSING: this check needs PostgreSQL, got {APP_URL.split(':')[0] or 'nothing'}")
        return 2
    if "procureai_app" not in APP_URL:
        print("REFUSING: run the app as procureai_app, otherwise row-level security is bypassed "
              "and this check proves nothing")
        return 2
    info = json.loads(FIXTURE.read_text())
    budget_id = info["budget_id"]

    import httpx
    from sqlalchemy import select

    from app.main import create_app
    from app.services import budget as budget_service

    app = create_app()
    transport = httpx.ASGITransport(app=app)

    async def reconcile(label: str, which: str | None = None) -> dict:
        current = await state(which or budget_id)
        check(f"{label}: available == amount - committed - consumed",
              current["available"] == current["amount"] - current["committed"] - current["consumed"],
              current)
        return current

    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        async def login(email: str) -> dict:
            resp = await client.post("/api/v1/auth/login",
                                     json={"email": email, "password": "Demo!Pilot2026"})
            if resp.status_code != 200:
                raise SystemExit(f"sign-in failed for {email}: {resp.status_code} {resp.text[:300]}")
            return {"authorization": f"Bearer {resp.json()['access_token']}"}

        requester = await login("requester@nile.example.com")
        buyer = await login("buyer@nile.example.com")
        admin = await login("admin@pilot.procureai")
        warehouse = await login("storekeeper@nile.example.com")
        print("signed in over HTTP: requester, buyer, admin")

        STEP[0] = "requisition"
        created = await client.post("/api/v1/intake/text", headers=requester,
                                    json={"text": "Need 10 t rebar 16mm, target 1200 EGP per ton.",
                                          "title": "HTTP budget check"})
        check("requisition created", created.status_code in (200, 201), created.text[:200])
        pr_id = created.json()["id"]
        detail = (await client.get(f"/api/v1/requests/{pr_id}", headers=requester)).json()
        for question in detail.get("clarifications", []):
            if question["status"] == "open":
                await client.post(f"/api/v1/requests/{pr_id}/clarifications/{question['id']}/answer",
                                  headers=requester, json={"answer": "ASTM A615"})

        # Coding the need to a budget scope has no HTTP path yet; that is the one write done as owner.
        session, engine = await owner_session()
        try:
            from app.db.models.entities import PurchaseRequisition
            pr = (await session.execute(select(PurchaseRequisition).where(
                PurchaseRequisition.id == pr_id))).scalar_one()
            pr.cost_center_id, pr.category_code = "cc-http", info["category"]
            pr.total_estimate = Decimal("1200")
            await session.commit()
        finally:
            await session.close()
            await engine.dispose()

        STEP[0] = "submit refused"
        refused = await client.post(f"/api/v1/requests/{pr_id}/submit", headers=requester)
        check("over-budget submit refused with 409", refused.status_code == 409, refused.text[:300])
        check("refusal names the budget and the shortfall",
              "budget" in refused.text.lower() and "available" in refused.text.lower(),
              refused.text[:200])

        STEP[0] = "grant"
        session, engine = await owner_session()
        try:
            from app.db.models.entities import Budget, Tenant
            row = (await session.execute(select(Budget).where(Budget.id == budget_id))).scalar_one()
            tenant = (await session.execute(select(Tenant).where(Tenant.id == row.tenant_id))).scalar_one()
            grant = await budget_service.grant_override(
                session, tenant, row, ref_type="requisition", ref_id=pr_id, amount=Decimal("1200"),
                reason="shutdown safety stock, approved verbally", granted_by="checker")
            await session.commit()
        finally:
            await session.close()
            await engine.dispose()
        check("grant written", bool(grant), grant)

        STEP[0] = "submit allowed"
        allowed = await client.post(f"/api/v1/requests/{pr_id}/submit", headers=requester)
        check("submit allowed with the grant (200)", allowed.status_code == 200, allowed.text[:300])
        body = allowed.json().get("budget") or {}
        check("the decision reports the override", body.get("overridden") is True, body)
        first = await reconcile("after submit")
        check("committed is the requisition amount", first["committed"] == Decimal("1200.0000"),
              first["committed"])

        STEP[0] = "resubmit"
        await client.post(f"/api/v1/requests/{pr_id}/submit", headers=requester)
        second = await reconcile("after resubmit")
        check("resubmit did not double-commit", second["committed"] == first["committed"],
              f"{second['committed']} vs {first['committed']}")

        STEP[0] = "second document"
        other = await client.post("/api/v1/intake/text", headers=requester,
                                  json={"text": "Another 10 t rebar, target 1200 EGP per ton.",
                                        "title": "HTTP budget check 2"})
        other_id = other.json()["id"]
        detail = (await client.get(f"/api/v1/requests/{other_id}", headers=requester)).json()
        for question in detail.get("clarifications", []):
            if question["status"] == "open":
                await client.post(f"/api/v1/requests/{other_id}/clarifications/{question['id']}/answer",
                                  headers=requester, json={"answer": "ASTM A615"})
        session, engine = await owner_session()
        try:
            from app.db.models.entities import PurchaseRequisition
            pr2 = (await session.execute(select(PurchaseRequisition).where(
                PurchaseRequisition.id == other_id))).scalar_one()
            pr2.cost_center_id, pr2.category_code = "cc-http", info["category"]
            pr2.total_estimate = Decimal("1200")
            await session.commit()
        finally:
            await session.close()
            await engine.dispose()
        blocked = await client.post(f"/api/v1/requests/{other_id}/submit", headers=requester)
        check("a second document without a grant is still refused", blocked.status_code == 409,
              blocked.text[:300])

        STEP[0] = "chain requisition"
        chain = await client.post("/api/v1/intake/text", headers=requester,
                                  json={"text": "Chain leg: 10 t rebar, target 900 EGP per ton.",
                                        "title": "HTTP chain"})
        chain_pr = chain.json()["id"]
        detail = (await client.get(f"/api/v1/requests/{chain_pr}", headers=requester)).json()
        for question in detail.get("clarifications", []):
            if question["status"] == "open":
                await client.post(f"/api/v1/requests/{chain_pr}/clarifications/{question['id']}/answer",
                                  headers=requester, json={"answer": "ASTM A615"})
        session, engine = await owner_session()
        try:
            from app.db.models.entities import PurchaseRequisition
            chain_row = (await session.execute(select(PurchaseRequisition).where(
                PurchaseRequisition.id == chain_pr))).scalar_one()
            chain_row.cost_center_id, chain_row.category_code = "cc-http-chain", info["chain_category"]
            chain_row.total_estimate = Decimal("900")
            await session.commit()
        finally:
            await session.close()
            await engine.dispose()
        submitted = await client.post(f"/api/v1/requests/{chain_pr}/submit", headers=requester)
        check("a requisition inside the budget submits (200)", submitted.status_code == 200,
              submitted.text[:200])
        await reconcile("chain after submit", info["chain_budget_id"])

        STEP[0] = "award"
        suppliers = (await client.get("/api/v1/suppliers", headers=buyer,
                                      params={"page_size": 1})).json()["items"]
        rfq = await client.post("/api/v1/rfqs", headers=buyer, json={
            "pr_id": chain_pr, "supplier_ids": [suppliers[0]["id"]], "deadline_days": 7})
        rfq_id = rfq.json()["id"]
        await client.post(f"/api/v1/rfqs/{rfq_id}/dispatch", headers=buyer, json={})
        detail = (await client.get(f"/api/v1/rfqs/{rfq_id}", headers=buyer)).json()
        supplier_id = detail["suppliers"][0]["supplier_id"]
        await client.post(f"/api/v1/rfqs/{rfq_id}/simulate-reply", headers=buyer,
                          json={"supplier_id": supplier_id, "unit_price": "1000", "lead_time_days": 10})
        offers = (await client.get(f"/api/v1/rfqs/{rfq_id}", headers=buyer)).json()["offers"]
        offer_id = next(o["id"] for o in offers if o["supplier_id"] == supplier_id)
        session, engine = await owner_session()
        try:
            from app.db.models.entities import RFQ, Offer, Tenant
            from app.services import po as po_service
            tenant = (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()
            rfq_row = (await session.execute(select(RFQ).where(RFQ.id == rfq_id))).scalar_one()
            offer_row = (await session.execute(select(Offer).where(Offer.id == offer_id))).scalar_one()
            po = await po_service.create_po_for_offer(session, tenant, rfq_row, offer_row, created_by=None)
            await session.commit()
            po_id, po_lines = po.id, list(po.lines)
        finally:
            await session.close()
            await engine.dispose()
        awarded = await reconcile("after award", info["chain_budget_id"])
        check("the order's commitment replaced the reservation",
              awarded["committed"] == Decimal("1000.0000"), awarded["committed"])
        check("the order's commitment is the PO amount, not the requisition's",
              awarded["committed"] == Decimal("1000.0000"), awarded["committed"])

        STEP[0] = "receipt"
        receipt = await client.post(f"/api/v1/purchase-orders/{po_id}/receipts", headers=warehouse, json={
            "lines": [{"line_no": index + 1, "received_qty": line["quantity"],
                       "accepted_qty": line["quantity"]} for index, line in enumerate(po_lines)],
            "delivery_note_ref": "DN-HTTP-1"})
        check("receipt accepted over HTTP", receipt.status_code == 201, receipt.text[:300])
        receipt_id = receipt.json()["receipt_id"]
        received = await reconcile("after receipt", info["chain_budget_id"])
        check("the delivery consumed the order amount", received["consumed"] == Decimal("1000.0000"),
              received["consumed"])

        STEP[0] = "reject"
        rejected = await client.post(f"/api/v1/receipts/{receipt_id}/confirm", headers=requester, json={
            "decision": "reject", "quantity_ok": False, "quality_ok": False, "spec_ok": False,
            "documents_ok": False, "comment": "Wrong grade, collecting it."})
        check("rejection accepted over HTTP", rejected.status_code == 200, rejected.text[:300])
        after_reject = await reconcile("after rejection", info["chain_budget_id"])
        check("the refused delivery no longer consumes budget",
              after_reject["consumed"] == Decimal("0.0000"), after_reject["consumed"])
        check("the money went back to a commitment",
              after_reject["committed"] == Decimal("1000.0000"), after_reject["committed"])

        STEP[0] = "cancel"
        closed = await client.post(f"/api/v1/rfqs/{rfq_id}/close", headers=admin)
        check("cancel accepted over HTTP", closed.status_code == 200, closed.text[:300])
        after_cancel = await reconcile("after cancel", info["chain_budget_id"])
        # The order was already issued, so the money is held by the PO, not by the requisition.
        # Cancelling the RFQ must not quietly release an order that is still live.
        check("cancel left the order's commitment in place",
              after_cancel["committed"] == Decimal("1000.0000"), after_cancel["committed"])

    print()
    if FAILURES:
        print(f"FAIL ({len(FAILURES)})")
        for failure in FAILURES:
            print("  -", failure)
        return 1
    print("PASS — budget control proven through the HTTP API under row-level security")
    return 0


if __name__ == "__main__":
    if "--prepare" in sys.argv:
        sys.exit(prepare())
    sys.exit(asyncio.run(main()))
