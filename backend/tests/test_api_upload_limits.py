"""An upload endpoint without a size limit is a memory exhaustion bug, not a missing feature.

``intake_voice`` and ``import_suppliers`` read the whole body into memory with no comparison against
``settings.max_upload_mb`` at all, ``excel_preview`` compared only after the read, and
``send_whatsapp_document`` forwarded whatever arrived to the provider. The limit now lives in
``app/api/v1/uploads.read_upload`` and is applied before the bytes are in memory when the multipart
part declares a size.
"""
from __future__ import annotations

import pytest

from app.core.config import settings

#: Twice the limit these tests set, so the refusal is unambiguous.
BIG = b"x" * (2 * 1024 * 1024)


@pytest.fixture(autouse=True)
def _one_megabyte_limit(monkeypatch):
    monkeypatch.setattr(settings, "max_upload_mb", 1)
    yield


async def test_voice_intake_refuses_an_oversized_recording(client, requester):
    response = await client.post("/api/v1/intake/voice", headers=requester["headers"],
                                 files={"file": ("voice.webm", BIG, "audio/webm")})
    assert response.status_code == 422, response.text
    assert "MB" in response.json()["detail"]


async def test_supplier_import_refuses_an_oversized_workbook(client, manager):
    response = await client.post("/api/v1/suppliers/import", headers=manager["headers"],
                                 files={"file": ("suppliers.csv", BIG, "text/csv")})
    assert response.status_code == 422, response.text


async def test_excel_preview_refuses_an_oversized_workbook(client, requester):
    response = await client.post("/api/v1/intake/excel/preview", headers=requester["headers"],
                                 files={"file": ("request.xlsx", BIG,
                                                 "application/vnd.openxmlformats-officedocument."
                                                 "spreadsheetml.sheet")})
    assert response.status_code == 422, response.text


async def test_a_file_within_the_limit_is_still_accepted(client, requester):
    response = await client.post("/api/v1/intake/voice", headers=requester["headers"],
                                 files={"file": ("voice.webm", b"small recording", "audio/webm")})
    assert response.status_code == 201, response.text
