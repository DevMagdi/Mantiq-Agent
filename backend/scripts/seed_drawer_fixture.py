"""Seed one mixed-currency supplier reply into the demo tenant, for the browser check.

Runs in the backend venv against the same database the API uses. It replays the local-model answer
from the bench (price 21000, currency EGP) so the extraction ends up with CURRENCY_AMBIGUOUS and no
offer, which is exactly the state the verification drawer has to let a human finish.
"""
from __future__ import annotations

import asyncio
import json
import os
import uuid

from sqlalchemy import select

from app.adapters.base import InboundMessage
from app.db.models.entities import RFQ, RFQSupplier, Supplier, Tenant
from app.db.session import SessionLocal
from app.services import extraction
from app.services.llm.base import LLMResponse
from app.services.suppliers import contact_pii, primary_contact

MIXED_CURRENCY = "Unit price USD 430 per ton (about 21,000 EGP at today's rate). Lead time 20 days."


class _Stub:
    name = "stub"
    model = "stub-1"

    async def complete(self, request):  # noqa: ANN001
        return LLMResponse(text="", provider=self.name, model=self.model, data={"fields": {
            "unit_price": {"value": "21000", "confidence": 0.55},
            "currency": {"value": "EGP", "confidence": 0.55},
            "lead_time_days": {"value": "20", "confidence": 0.9},
        }})


async def main() -> None:
    async with SessionLocal() as session:
        tenant = (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()

        async def _fake_llm_for(session_, tenant_, user_id=None):  # noqa: ANN001
            return _Stub()

        extraction.llm_for = _fake_llm_for  # the only seam needed: replay one model answer

        invites = list((await session.execute(select(RFQSupplier))).scalars().all())
        if not invites:  # the demo tenant exists but has no RFQ yet
            # Say which path was taken: a green run that only worked because of this fallback will
            # fail on the next database, and the log is the only place that distinction shows up.
            print("seed_drawer_fixture: no invites in the demo tenant, running seed_demo (fallback)", flush=True)
            from app.services.seed import seed_demo

            await seed_demo(session, tenant, demo_password="Demo!Pilot2026")
            await session.commit()
            invites = list((await session.execute(select(RFQSupplier))).scalars().all())
        else:
            print(f"seed_drawer_fixture: using the demo seed's invites (invite path), {len(invites)} found", flush=True)

        fixtures = []
        # Two fixtures: one for the Arabic screenshot of the undecided state, one that the English
        # flow turns into an offer and then screenshots again in Arabic, settled.
        for invite in invites[:2]:
            rfq = (await session.execute(select(RFQ).where(RFQ.id == invite.rfq_id))).scalar_one()
            supplier = (await session.execute(
                select(Supplier).where(Supplier.id == invite.supplier_id))).scalar_one()
            # Clean slate for this RFQ so the run is repeatable: an extraction that already produced
            # an offer would make the drawer's "create the offer" path look like a no-op.
            from sqlalchemy import delete

            from app.db.models.entities import ExtractedField, ExtractionResult, Offer, OfferLine

            old_ids = [row.id for row in (await session.execute(
                select(ExtractionResult).where(ExtractionResult.rfq_id == rfq.id))).scalars().all()]
            old_offers = [row.id for row in (await session.execute(
                select(Offer).where(Offer.rfq_id == rfq.id))).scalars().all()]
            if old_ids:
                await session.execute(delete(ExtractedField).where(ExtractedField.extraction_id.in_(old_ids)))
                await session.execute(delete(ExtractionResult).where(ExtractionResult.id.in_(old_ids)))
            if old_offers:
                await session.execute(delete(OfferLine).where(OfferLine.offer_id.in_(old_offers)))
                await session.execute(delete(Offer).where(Offer.id.in_(old_offers)))
            await session.commit()

            contact = await primary_contact(session, tenant, supplier.id)
            sender = ""
            if contact:
                sender, _ = await contact_pii(session, tenant, contact)
            result = await extraction.ingest_inbound(session, tenant, InboundMessage(
                channel="email", external_id=f"e2e-seed-{uuid.uuid4().hex[:8]}", sender=sender,
                subject=f"Re: {rfq.code}", body=MIXED_CURRENCY, attachments=[], in_reply_to="",
                received_at="",
            ))
            await session.commit()
            fixtures.append({"rfq_id": rfq.id, "rfq_code": rfq.code, "supplier_id": supplier.id,
                             "extraction_id": result["extractions"][0], "offers": result["offers"]})

        out = {"fixtures": fixtures}
        path = os.environ.get("SEED_OUT", "/tmp/mantiq/frontend/e2e/.seeded-rfq.json")
        # The default path is a directory nothing creates on a fresh box; CI points SEED_OUT at the
        # checkout. Either way the write must not be the thing that fails after the seeding worked.
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(out, handle, ensure_ascii=False)
        print(json.dumps(out, ensure_ascii=False))


asyncio.run(main())
