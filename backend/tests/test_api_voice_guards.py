"""A refused voice call is a refusal, and a transcription uses the language it was asked for.

* ``POST /voice/calls`` is declared ``201 Created``. When the voice service refused the call (no
  consent, no phone, blocked country, feature off) the route still answered 201 with ``ok: false`` in
  the body, so a caller reading the status code saw a created resource that does not exist.
* ``POST /assistant/transcribe`` accepted a ``locale`` and then transcribed with a hard-coded ``"ar"``,
  so an English question was sent to the Arabic model.
"""
from __future__ import annotations

import uuid

from sqlalchemy import select
from tenant_db import bound_session

from app.db.models.entities import RFQ, Tenant


async def _rfq_id() -> str:
    async with bound_session(slug="nile") as session:
        tenant = (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()
        rfq = (await session.execute(
            select(RFQ).where(RFQ.tenant_id == tenant.id).order_by(RFQ.created_at)
        )).scalars().first()
        return rfq.id


async def test_a_call_the_service_refuses_is_not_a_201(client, manager, buyer):
    # A supplier with no phone number on file: nothing can be dialled, so the service refuses.
    created = await client.post("/api/v1/suppliers", headers=manager["headers"],
                                json={"name": f"Unreachable {uuid.uuid4().hex[:6]}"})
    assert created.status_code == 201, created.text
    supplier_id = created.json()["id"]

    response = await client.post("/api/v1/voice/calls", headers=manager["headers"], json={
        "rfq_id": await _rfq_id(), "supplier_id": supplier_id, "language": "ar-EG", "mode": "ai",
    })

    assert response.status_code == 422, response.text
    assert response.json()["code"] != "internal_error"


async def test_transcription_uses_the_requested_language(client, admin, monkeypatch):
    from app.adapters import base as adapter_base

    seen: dict[str, str] = {}

    class RecordingStt:
        name = "recording-stt"

        async def transcribe(self, *, data, filename, language):
            seen["language"] = language

            class _Transcript:
                text = "how many open requests"
                language = "en"
                confidence = 0.9

            return _Transcript()

    monkeypatch.setattr(adapter_base.registry, "resolve", lambda kind: RecordingStt())

    response = await client.post("/api/v1/assistant/transcribe?locale=en", headers=admin["headers"],
                                 files={"file": ("question.wav", b"RIFFfake", "audio/wav")})

    assert response.status_code == 200, response.text
    assert seen.get("language") == "en"
