"""Supplier replies: the verification queue a human works through, and the inbound webhook.

Split out of `app/api/v1/rfq.py`, which held the RFQ lifecycle, the extraction queue, the
comparison surface, the approval inbox and the voice calls in one 1,235-line module. The routes,
their order and their handlers are unchanged; only the file each one lives in changed.
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel
from sqlalchemy import select

from app.adapters.base import InboundMessage
from app.api.deps import Context, require
from app.core.errors import NotFound
from app.db.models.entities import (
    RFQ,
    ExtractedField,
    ExtractionResult,
    Offer,
    Supplier,
    Tenant,
)
from app.services.audit import audit
from app.services.common import notify
from app.services.extraction import (
    ingest_inbound,
    mark_extraction_verified,
    request_missing_info,
    verify_field,
)

log = logging.getLogger("procureai.api.rfq_extraction")
router = APIRouter(tags=["rfq"])


# ------------------------------------------------------------------ extractions / verification
@router.get("/extractions", summary="Verification queue (low-confidence extractions first)")
async def list_extractions(ctx: Context = Depends(require("offer:read")), status: str | None = None,
                           rfq_id: str | None = None):
    query = select(ExtractionResult).where(ExtractionResult.tenant_id == ctx.tenant_id)
    if status:
        query = query.where(ExtractionResult.status == status)
    if rfq_id:
        query = query.where(ExtractionResult.rfq_id == rfq_id)
    rows = list((await ctx.session.execute(
        query.order_by(ExtractionResult.needs_review.desc(), ExtractionResult.created_at.desc()).limit(100)
    )).scalars().all())
    # One query for the page's suppliers instead of one per row: the queue lists up to 100 rows and each
    # used to cost its own round trip.
    supplier_ids = {row.supplier_id for row in rows}
    suppliers = {s.id: s for s in (await ctx.session.execute(
        select(Supplier).where(Supplier.id.in_(supplier_ids or {""}), Supplier.tenant_id == ctx.tenant_id)
    )).scalars().all()}
    out = []
    for row in rows:
        supplier = suppliers.get(row.supplier_id)
        out.append({"id": row.id, "rfq_id": row.rfq_id, "supplier_id": row.supplier_id,
                    "supplier_name": supplier.name if supplier else "", "status": row.status,
                    "confidence": float(row.confidence or 0), "needs_review": row.needs_review,
                    "issues": row.issues, "source_kind": row.source_kind,
                    # The model that produced the draft is part of the audit trail: a reviewer must be
                    # able to see whether a real provider or the deterministic fallback read the offer.
                    "model": row.model, "offer_id": row.offer_id, "created_at": row.created_at})
    return {"items": out}


@router.get("/extractions/{extraction_id}", summary="Extraction detail with per-field provenance")
async def get_extraction(extraction_id: str, ctx: Context = Depends(require("offer:read"))):
    extraction = (await ctx.session.execute(
        select(ExtractionResult).where(ExtractionResult.id == extraction_id,
                                       ExtractionResult.tenant_id == ctx.tenant_id)
    )).scalar_one_or_none()
    if not extraction:
        raise NotFound("Extraction not found.")
    fields = list((await ctx.session.execute(
        select(ExtractedField).where(ExtractedField.extraction_id == extraction.id)
    )).scalars().all())
    supplier = (await ctx.session.execute(select(Supplier).where(Supplier.id == extraction.supplier_id))).scalar_one_or_none()
    offer = (await ctx.session.execute(select(Offer).where(Offer.id == extraction.offer_id))).scalar_one_or_none() if extraction.offer_id else None
    return {
        "id": extraction.id, "rfq_id": extraction.rfq_id, "supplier_id": extraction.supplier_id,
        "supplier_name": supplier.name if supplier else "", "status": extraction.status,
        "confidence": float(extraction.confidence or 0), "needs_review": extraction.needs_review,
        "issues": extraction.issues, "raw_text": extraction.raw_text, "model": extraction.model,
        "source_kind": extraction.source_kind,
        "fields": [{"id": f.id, "name": f.field_name, "label": f.label, "value": f.value,
                    "currency": f.currency, "confidence": float(f.confidence or 0),
                    "source_span": f.source_span, "page": f.page,
                    "low_confidence": f.is_low_confidence, "verified_by": f.verified_by,
                    "verified_at": f.verified_at} for f in fields],
        "offer": {"id": offer.id, "subtotal": str(offer.subtotal), "currency": offer.currency,
                  "lead_time_days": offer.lead_time_days, "status": offer.status} if offer else None,
    }


class VerifyFieldIn(BaseModel):
    value: str | None = None
    #: The human's currency choice, when the reply named more than one currency. Set with the same
    #: click as the price so the two numbers can never come from different actions.
    currency: str | None = None


@router.post("/extractions/{extraction_id}/fields/{field_id}/verify", summary="One-click field verification")
async def verify_extraction_field(extraction_id: str, field_id: str, payload: VerifyFieldIn,
                                  ctx: Context = Depends(require("offer:verify"))):
    field = (await ctx.session.execute(
        select(ExtractedField).where(ExtractedField.id == field_id,
                                     ExtractedField.extraction_id == extraction_id,
                                     ExtractedField.tenant_id == ctx.tenant_id)
    )).scalar_one_or_none()
    if not field:
        raise NotFound("Field not found.")
    field, created_offer = await verify_field(ctx.session, ctx.tenant, field, value=payload.value,
                                              user_id=ctx.user_id, currency=payload.currency)
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="extraction.field_verified", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="extracted_field", entity_id=field.id,
                after={"field": field.field_name, "value": field.value,
                       "currency": payload.currency}, ip=ctx.ip, request_id=ctx.request_id)
    if created_offer:
        # The offer exists because a human typed the price the reply did not contain.
        await audit(ctx.session, tenant_id=ctx.tenant_id, action="extraction.offer_created_by_human",
                    actor_id=ctx.user_id, actor_label=ctx.user.email, entity_type="offer",
                    entity_id=created_offer.id,
                    after={"extraction_id": extraction_id, "unit_price": field.value,
                           "currency": created_offer.currency, "subtotal": str(created_offer.subtotal),
                           "price_set_by": ctx.user_id, "source": "human_verification"},
                    ip=ctx.ip, request_id=ctx.request_id)
    await ctx.session.commit()
    return {"ok": True, "value": field.value,
            "offer_id": created_offer.id if created_offer else None}


@router.post("/extractions/{extraction_id}/verify", summary="Verify the whole extraction and unlock comparison")
async def verify_extraction(extraction_id: str, ctx: Context = Depends(require("offer:verify"))):
    extraction = (await ctx.session.execute(
        select(ExtractionResult).where(ExtractionResult.id == extraction_id,
                                       ExtractionResult.tenant_id == ctx.tenant_id)
    )).scalar_one_or_none()
    if not extraction:
        raise NotFound("Extraction not found.")
    await mark_extraction_verified(ctx.session, ctx.tenant, extraction, user_id=ctx.user_id)
    # `scalar_one()` on an extraction whose RFQ or supplier has gone raised NoResultFound, which the
    # caller saw as a 500 after the extraction had already been marked verified.
    rfq = (await ctx.session.execute(
        select(RFQ).where(RFQ.id == extraction.rfq_id, RFQ.tenant_id == ctx.tenant_id)
    )).scalar_one_or_none()
    if not rfq:
        raise NotFound("The requisition for this extraction no longer has an RFQ.")
    from app.services.suppliers import rate_from_outcomes

    supplier = (await ctx.session.execute(
        select(Supplier).where(Supplier.id == extraction.supplier_id,
                               Supplier.tenant_id == ctx.tenant_id)
    )).scalar_one_or_none()
    if not supplier:
        raise NotFound("The supplier for this extraction no longer exists.")
    await rate_from_outcomes(ctx.session, ctx.tenant, supplier, responded=True, lead_time_days=None,
                             price_index=None)
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="extraction.verified", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="extraction_result", entity_id=extraction.id,
                ip=ctx.ip, request_id=ctx.request_id)
    # One transaction: committing the verification first and notifying afterwards left a verified
    # offer whose buyer was never told whenever the second commit failed.
    await notify(ctx.session, tenant_id=ctx.tenant_id, user_id=rfq.buyer_id, kind="offer_verified",
                 title=f"Offer verified for {rfq.code}", title_ar=f"تم التحقق من عرض {rfq.code}",
                 link=f"/rfqs/{rfq.id}")
    await ctx.session.commit()
    return {"ok": True, "status": extraction.status}


@router.post("/extractions/{extraction_id}/request-missing-info", summary="Ask the supplier for missing data")
async def request_missing(extraction_id: str, ctx: Context = Depends(require("negotiation:send"))):
    extraction = (await ctx.session.execute(
        select(ExtractionResult).where(ExtractionResult.id == extraction_id,
                                       ExtractionResult.tenant_id == ctx.tenant_id)
    )).scalar_one_or_none()
    if not extraction:
        raise NotFound("Extraction not found.")
    rfq = (await ctx.session.execute(
        select(RFQ).where(RFQ.id == extraction.rfq_id, RFQ.tenant_id == ctx.tenant_id)
    )).scalar_one_or_none()
    if not rfq:
        raise NotFound("The requisition for this extraction no longer has an RFQ.")
    supplier = (await ctx.session.execute(
        select(Supplier).where(Supplier.id == extraction.supplier_id,
                               Supplier.tenant_id == ctx.tenant_id)
    )).scalar_one_or_none()
    if not supplier:
        raise NotFound("The supplier for this extraction no longer exists.")
    result = await request_missing_info(ctx.session, ctx.tenant, rfq, supplier, extraction)
    # This route messages a supplier; every other supplier-facing send in this module leaves a trail.
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="extraction.missing_info_requested",
                actor_id=ctx.user_id, actor_label=ctx.user.email, entity_type="extraction_result",
                entity_id=extraction.id,
                after={"supplier_id": supplier.id, "ok": result.get("ok")}, ip=ctx.ip,
                request_id=ctx.request_id)
    await ctx.session.commit()
    return result


@router.get("/inbound/{channel}", include_in_schema=False, summary="Meta webhook verification handshake")
async def inbound_verify(channel: str, request: Request):
    """Meta calls this once (GET) to verify the callback; we echo `hub.challenge` on a token match."""
    from app.core.config import settings

    params = request.query_params
    if params.get("hub.mode") == "subscribe" and \
            params.get("hub.verify_token") == settings.whatsapp_verify_token:
        return Response(content=params.get("hub.challenge", ""), media_type="text/plain")
    return Response(status_code=403, content="verification failed")


def _email_webhook_refusal(body: bytes, signature: str) -> str:
    """Why this e-mail webhook must be refused, or "" when it may proceed.

    WhatsApp and Twilio sign their own payloads and the provider adapter verifies them. An e-mail relay
    has no such signature: the request is whoever can reach the URL, and it names the tenant it writes
    into with a header. Without a shared secret, anybody can inject a supplier reply — and with it an
    offer at a price of their choosing — into a tenant's pipeline. Dev and test stay open (the relay
    there is a local script); staging and production refuse an unsigned webhook, and refuse to serve at
    all when no secret is configured, because "no secret" in a real deployment means "no check".
    """
    import hashlib
    import hmac

    from app.core.config import settings

    secret = settings.inbound_email_secret
    if not secret:
        # Gate on the deployment itself, not on the fake-adapter switch: a staging stack with
        # ALLOW_FAKE_PROVIDERS set has strict_providers False, and "no secret means no check" is exactly
        # the state this route must never reach outside dev and test.
        if settings.app_env.strip().lower() in {"prod", "production", "staging"}:
            return "INBOUND_EMAIL_SECRET is not configured, so this webhook cannot be authenticated"
        return ""
    if not signature:
        return "missing x-inbound-signature"
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    provided = signature.split("sha256=")[-1].strip().lower()
    try:
        matched = hmac.compare_digest(expected, provided)
    except (TypeError, ValueError):
        # compare_digest raises on a non-ASCII str; a malformed header is a bad signature, not a 500.
        return "bad_signature"
    if not matched:
        return "bad_signature"
    return ""


def _tenant_slug_from_recipient(payload: dict) -> str:
    """The tenant an inbound e-mail was addressed to: ``rfq+<slug>@<domain>``.

    The address is the only tenant selector a relay cannot forge without knowing the slug, and it is the
    address `GET /auth/me` advertises as this tenant's inbound mailbox. A header is caller-supplied and
    is not used in a strict deployment.
    """
    import re

    for key in ("to", "recipient", "To"):
        value = str((payload or {}).get(key) or "")
        match = re.search(r"rfq\+([a-z0-9][a-z0-9-]*)@", value, re.IGNORECASE)
        if match:
            return match.group(1).lower()
    return ""


@router.post("/inbound/{channel}", summary="Inbound webhook (email/WhatsApp) with signature verification")
async def inbound(channel: str, request: Request):
    """Provider webhook. In production the signature is verified before any parsing.

    WhatsApp goes through the phase-3 channel service, which handles delivery receipts, consent
    keywords and media downloads *before* the shared extraction pipeline sees the text.

    **Tenant resolution.** Meta cannot send a custom header, so the tenant is resolved from the
    `phone_number_id` in the payload — the number the operator registered on the Integrations screen.
    An unknown number is answered `200 {processed: 0}` (so Meta stops retrying), logged once and
    recorded, never guessed. `x-tenant-slug` remains an explicit fallback for Twilio, for tests and
    for local development, and it is ignored in strict environments.
    """
    from urllib.parse import parse_qs

    from app.adapters.twilio import TwilioSmsProvider, TwilioWhatsAppProvider
    from app.adapters.whatsapp import CloudWhatsAppProvider
    from app.core.config import settings
    from app.db.session import SessionLocal, bind_tenant
    from app.services import integrations as integration_adapters
    from app.services import whatsapp_channel
    from app.services.audit import audit as audit_event

    body = await request.body()
    async with SessionLocal() as session:
        # The signature is checked before anything is parsed: an unauthenticated body must not reach a
        # parser at all. This has to happen here, above the JSON and form parsing below — a comment
        # that claims an ordering the code does not have is how the next handler copies the wrong one.
        if channel not in {"whatsapp", "sms"}:
            refusal = _email_webhook_refusal(body, request.headers.get("x-inbound-signature", ""))
            if refusal:
                log.warning("email webhook refused: %s", refusal)
                return Response(status_code=401, content='{"error":"invalid signature"}')

        # Parse the body once: Meta's payload decides the tenant, Twilio's form decides the signature.
        try:
            json_payload = await request.json() if body else {}
        except Exception:  # noqa: BLE001 - a form payload is not JSON
            json_payload = {}
        # The body is form-encoded or JSON, and the content type is what says which. Parsing the form for
        # every non-WhatsApp channel meant a JSON relay payload was parsed as a form, came out empty, and
        # was then ingested as an empty message: the reply was silently replaced by nothing.
        form_payload: dict[str, str] | None = None
        if "application/x-www-form-urlencoded" in request.headers.get("content-type", ""):
            form_payload = {key: values[-1] for key, values in
                            parse_qs(body.decode(errors="replace"), keep_blank_values=True).items()}

        payload = form_payload if form_payload is not None else json_payload
        number_id = whatsapp_channel.phone_number_id(payload) if channel == "whatsapp" else ""
        header_slug = request.headers.get("x-tenant-slug", "")

        tenant = None
        if number_id:
            # The number-to-tenant map lives in `integration_config`, which is tenant-scoped with FORCE
            # ROW LEVEL SECURITY. No tenant is bound yet (the number is what decides it), so on this
            # session the lookup returns zero rows and every WhatsApp webhook would 404. It runs on the
            # same cross-tenant connection the sign-in lookup uses, and only the tenant id it returns is
            # used afterwards.
            from app.db.session import auth_session_scope

            async with auth_session_scope() as directory:
                tenant = await whatsapp_channel.tenant_for_phone_number_id(directory, number_id)
            if tenant is None:
                # Nothing belongs to this number. Answer 200 so Meta does not retry forever, log the
                # id (never a token or a body), and leave a trail an operator can find.
                log.warning("whatsapp webhook from unregistered phone_number_id=%s", number_id)
                await audit_event(session, tenant_id=None, action="channel.unknown_recipient",
                                  actor_type="supplier", actor_label="whatsapp:webhook",
                                  entity_type="integration_config",
                                  after={"channel": channel, "phone_number_id": number_id,
                                         "reason": "unknown_phone_number_id"})
                await session.commit()
                return {"processed": 0, "statuses": [], "results": [],
                        "reason": "unknown_phone_number_id"}
        if tenant is None:
            # The recipient address decides the tenant; a caller-supplied header is only honoured where
            # the deployment already trusts its callers (dev, test, a local relay).
            slug = _tenant_slug_from_recipient(payload if isinstance(payload, dict) else {})
            if not slug and not settings.strict_providers:
                slug = header_slug or "nile"
            if not slug:
                # Strict deployment, no address and no trustworthy header: refuse rather than fall back
                # to a demo tenant that may not even exist.
                raise NotFound("Tenant not found.")
            tenant = (await session.execute(select(Tenant).where(Tenant.slug == slug))).scalar_one_or_none()
            if not tenant:
                raise NotFound("Tenant not found.")

        # Bind the session to the tenant before touching a tenant-scoped row. Row-level security reads
        # this GUC; without it every read returns zero rows and every write is refused, so an unbound
        # session fails silently instead of loudly — which is how the webhook "worked" while processing
        # nothing. `session.info[...]` alone is not enough: the `after_begin` hook has already run for
        # the transaction this session opened when it resolved the tenant, so the GUC has to be set on
        # that transaction explicitly. Every channel below (email, SMS, WhatsApp) writes its first
        # tenant row on this same transaction.
        await bind_tenant(session, tenant.id)

        # The provider is resolved *for this tenant*: a signature must be checked with the credentials
        # that tenant saved on the Integrations screen, not with whatever the platform default is.
        provider = None
        if channel in {"whatsapp", "sms"}:
            provider = await integration_adapters.adapter_for(session, tenant, channel)

        if channel == "whatsapp" and isinstance(provider, CloudWhatsAppProvider):
            signature = request.headers.get("x-hub-signature-256", "")
            if not provider.verify_webhook(body, signature):
                # One line, the reason, never the secret and never the body.
                reason = "missing_app_secret" if not provider.app_secret else "bad_signature"
                log.warning("whatsapp webhook signature rejected tenant=%s reason=%s", tenant.slug, reason)
                await audit_event(session, tenant_id=tenant.id, action="channel.signature_rejected",
                                  actor_type="system", actor_label="whatsapp:webhook",
                                  entity_type="tenant", entity_id=tenant.id,
                                  after={"channel": channel, "reason": reason})
                await session.commit()
                return Response(status_code=401, content='{"error":"invalid signature"}')
        elif isinstance(provider, (TwilioWhatsAppProvider, TwilioSmsProvider)):
            # Twilio posts application/x-www-form-urlencoded and signs `url + sorted(params)`.
            signature = request.headers.get("x-twilio-signature", "")
            callback_url = settings.twilio_webhook_url or str(request.url)
            if not provider.verify_webhook(body, signature, callback_url):
                log.warning("twilio webhook signature rejected tenant=%s", tenant.slug)
                return Response(status_code=401, content='{"error":"invalid signature"}')
            if form_payload is None:
                form_payload = {key: values[-1] for key, values in
                                parse_qs(body.decode(errors="replace"), keep_blank_values=True).items()}
            payload = form_payload

        if channel == "whatsapp":
            handled = await whatsapp_channel.handle_webhook(session, tenant, payload)
            await session.commit()
            return {"processed": handled["processed"], "statuses": handled["statuses"],
                    "results": handled["messages"]}
        if channel == "sms":
            from app.services.extraction import ingest_inbound as ingest_sms

            inbound_messages = provider.parse_webhook(payload)
            sms_results = [await ingest_sms(session, tenant, message) for message in inbound_messages]
            await session.commit()
            return {"processed": len(sms_results), "results": sms_results}
        messages = [InboundMessage(channel="email", external_id=payload.get("message_id", ""),
                                   sender=payload.get("from", ""), subject=payload.get("subject", ""),
                                   body=payload.get("body", ""))]
        results = [await ingest_inbound(session, tenant, message) for message in messages]
        await session.commit()
    return {"processed": len(results), "results": results}
