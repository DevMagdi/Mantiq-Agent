"""Analytics, admin, audit, notifications, billing, platform and public (no-login) endpoints."""
from __future__ import annotations

import logging

from fastapi import APIRouter, Body, Depends, File, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    get_session_dep,
)
from app.core.errors import ValidationFailed
from app.services.audit import audit
from app.services.portal import form_view, portal_view, submit_form, submit_portal

log = logging.getLogger("procureai.api.admin")
router = APIRouter(tags=["admin"])


# ------------------------------------------------------------------ public (no login)
# These routes are reachable without a session by design (suppliers have no account here).
# Authorisation is the signed, expiring, single-purpose token in the URL; every submission is
# still treated as untrusted and reaches a buyer only through the verification queue.
@router.get("/public/form/{token}", summary="Public quote form payload (signed link, no login)")
async def public_form(token: str, session: AsyncSession = Depends(get_session_dep)):
    return await form_view(session, token)


@router.post("/public/form/{token}", summary="Public quote submission")
async def public_form_submit(token: str, payload: dict = Body(...),
                             session: AsyncSession = Depends(get_session_dep)):
    result = await submit_form(session, token, payload)
    await session.commit()
    # The token resolves to the tenant that issued it, and `submit_form` binds the session to that
    # tenant before it writes anything. The submission is that tenant's event, so its audit row is
    # too: writing it with `tenant_id=None` put a supplier action at the genesis of the platform
    # chain, and every later platform row then failed verification as a broken chain.
    tenant_id = session.info.get("tenant_id")
    await audit(session, tenant_id=tenant_id, action="public.quote_submitted", actor_type="supplier",
                actor_label="supplier-portal", entity_type="extraction", entity_id=result.get("extraction_id"),
                after={"offer_id": result.get("offer_id")})
    await session.commit()
    return result


@router.post("/public/form/{token}/upload", summary="Attach a file to a public quote")
async def public_form_upload(token: str, file: UploadFile = File(...),
                             session: AsyncSession = Depends(get_session_dep)):
    """Not offered: the quote form takes prices, and a file on its own carries none.

    This endpoint used to answer 200 and record a quotation with every line priced at 1. The uploaded
    bytes were read, checked against the size limit and then dropped — never stored — while the line
    validator downstream requires a positive price, so the route invented one. A quotation nobody
    quoted then entered the verification queue and the comparison as a real offer.

    Refusing is the honest answer until the file can be stored and parsed. The link is still resolved
    first, so an unknown or expired token is a 404 like every other public route.
    """
    await form_view(session, token)
    raise ValidationFailed(
        "This form does not accept attachments. Enter your prices in the form; the buyer can attach "
        "your file to the quotation.",
        code="public_form_attachment_unsupported",
    )


@router.get("/public/supplier/{token}", summary="Supplier self-service profile page")
async def public_supplier(token: str, session: AsyncSession = Depends(get_session_dep)):
    return await portal_view(session, token)


@router.post("/public/supplier/{token}", summary="Supplier profile confirmation / catalogue upload")
async def public_supplier_submit(token: str, payload: dict = Body(...),
                                 session: AsyncSession = Depends(get_session_dep)):
    result = await submit_portal(session, token, payload)
    await session.commit()
    return result
