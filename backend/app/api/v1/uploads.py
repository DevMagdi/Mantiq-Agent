"""Reading an uploaded file with the size limit applied before the bytes are in memory.

Every upload route used to do this itself, and the copies drifted: ``intake_voice`` and
``import_suppliers`` had no limit at all, ``excel_preview`` read the whole body into memory and only
then compared its length, and ``send_whatsapp_document`` forwarded whatever arrived to the provider.
A missing limit on an authenticated endpoint is a memory exhaustion bug: the process holds the body
before anything decides whether it should.

Starlette fills ``UploadFile.size`` from the multipart part, so when it is present the limit is applied
before the read; the post-read check stays as the guarantee for clients that stream a body with no
declared length.
"""
from __future__ import annotations

from fastapi import UploadFile

from app.core.config import settings
from app.core.errors import ValidationFailed


async def read_upload(file: UploadFile, *, fallback_name: str = "upload",
                      limit_mb: int | None = None) -> tuple[bytes, str]:
    """Return ``(bytes, filename)`` for one upload, or raise 422 if it is over the limit."""
    limit = (settings.max_upload_mb if limit_mb is None else limit_mb) * 1024 * 1024
    filename = file.filename or fallback_name
    declared = getattr(file, "size", None)
    if isinstance(declared, int) and declared > limit:
        raise ValidationFailed(f"File exceeds {limit // (1024 * 1024)} MB.")
    data = await file.read()
    if len(data) > limit:
        raise ValidationFailed(f"File exceeds {limit // (1024 * 1024)} MB.")
    return data, filename
