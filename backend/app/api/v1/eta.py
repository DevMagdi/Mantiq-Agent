"""ETA e-invoicing endpoints: the taxpayer profile, the document, its submission and its status.

The profile endpoints are the only place the taxpayer facts enter the system; the invoice endpoints
build a document from the repository's own purchase order and invoice data, validate it, sign it when
this tenant is the issuer, and file it. Every refusal names what is missing, and no credential or key
is ever returned.
"""
from __future__ import annotations

import logging
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import Context, require, tenant_row
from app.core.errors import BadGateway, Conflict, Forbidden, ValidationFailed
from app.db.models.entities import SupplierInvoice
from app.services.audit import audit
from app.services.eta import profile as profile_service
from app.services.eta import service as eta_service
from app.services.eta.activity_codes import ACTIVITY_CODES
from app.services.eta.errors import (
    EtaConfigurationError,
    EtaError,
    EtaNotIssuer,
    EtaRequestError,
    EtaValidationError,
)

log = logging.getLogger("procureai.api.eta")
router = APIRouter(tags=["eta"])


class EtaProfileIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    environment: str = "preprod"
    taxpayer_registration_number: str = ""
    taxpayer_name: str = ""
    activity_code: str = ""
    branch_id: str = ""
    country: str = "EG"
    governate: str = ""
    region_city: str = ""
    street: str = ""
    building_number: str = ""
    postal_code: str = ""
    floor: str = ""
    room: str = ""
    landmark: str = ""
    additional_information: str = ""
    client_id: str = ""
    on_behalf_of: str = ""
    # Secrets: an empty value keeps what is stored, because the screen only ever shows a mask.
    client_secret: str = ""
    seal_certificate_pem: str = ""
    seal_private_key_pem: str = ""
    seal_key_password: str = ""


@router.get("/eta/profile", summary="The tenant's ETA taxpayer profile (no secrets)")
async def get_profile(ctx: Context = Depends(require("settings:read"))):
    return await profile_service.current_snapshot(ctx.session, ctx.tenant)


@router.put("/eta/profile", summary="Save the ETA taxpayer profile, validated before it is stored")
async def save_profile(payload: EtaProfileIn, ctx: Context = Depends(require("settings:update"))):
    values = payload.model_dump()
    secrets = {key: values.pop(key) for key in profile_service.SECRET_KEYS}
    try:
        result = await profile_service.save(ctx.session, ctx.tenant, values, secrets)
    except EtaValidationError as exc:
        raise ValidationFailed(str(exc), extra={"issues": [i.as_dict() for i in exc.issues]}) from exc
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="eta.profile_saved",
                actor_id=ctx.user_id, actor_label=ctx.user.email, entity_type="tenant_eta_profile",
                entity_id=ctx.tenant_id,
                after={"environment": values.get("environment"),
                       "activity_code": values.get("activity_code"),
                       "registration_number": values.get("taxpayer_registration_number"),
                       "secrets_changed": [k for k in profile_service.SECRET_KEYS
                                           if secrets.get(k)]},
                ip=ctx.ip, request_id=ctx.request_id)
    await ctx.session.commit()
    return result


@router.post("/eta/profile/verify", summary="Obtain a token from the ETA identity service")
async def verify_profile(ctx: Context = Depends(require("settings:update"))):
    """One real call: the client-credentials login. It proves the Client ID and secret, not the seal."""
    try:
        profile = await profile_service.require(ctx.session, ctx.tenant)
        client = await profile_service.client_for(profile)
    except EtaConfigurationError as exc:
        raise ValidationFailed(str(exc), extra={"missing": exc.missing}) from exc
    except ValueError as exc:
        raise ValidationFailed(str(exc)) from exc
    try:
        await client.token(force=True)
    except EtaRequestError as exc:
        # A failed probe is an answer, not a server error: the integrations screen works the same
        # way, and a 5xx here would tell the caller this platform broke when the ETA refused a
        # credential the operator typed.
        await profile_service.mark_verified(ctx.session, ctx.tenant, error=str(exc))
        await ctx.session.commit()
        return {"ok": False, "environment": profile.environment,
                "identity_base_url": profile.identity_base_url,
                "error": str(exc), "eta": exc.as_dict()}
    await profile_service.mark_verified(ctx.session, ctx.tenant)
    await ctx.session.commit()
    return {"ok": True, "environment": profile.environment,
            "identity_base_url": profile.identity_base_url}


@router.get("/eta/activity-codes", summary="Search the ETA's published activity-type table")
async def activity_codes(q: str = Query("", max_length=80),
                         ctx: Context = Depends(require("settings:read"))):
    needle = q.strip().lower()
    matches = [(code, description) for code, description in ACTIVITY_CODES.items()
               if not needle or needle in code or needle in description.lower()]
    return {"count": len(matches), "total": len(ACTIVITY_CODES),
            "items": [{"code": code, "description": description}
                      for code, description in matches[:50]]}


class PrepareIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: "tenant" — this taxpayer is the seller of record for this invoice; "supplier" — the recorded
    #: invoice is the supplier's document and is being checked, not filed.
    issuer_role: str = Field(pattern="^(tenant|supplier)$")
    #: line_no -> {"item_type": "EGS"|"GS1", "item_code": "..."} for each line.
    item_codes: dict[str, dict] = Field(default_factory=dict)
    #: The statutory VAT rate for this invoice ("14", "5", "0"). Required when the invoice records
    #: tax: the rate is not derived from the amounts.
    vat_rate: str = ""
    #: Why this tenant is the issuer of the document. Required, and audited, for `tenant`.
    justification: str = ""


async def _invoice(ctx: Context, invoice_id: str) -> SupplierInvoice:
    return await tenant_row(ctx.session, SupplierInvoice, invoice_id, tenant_id=ctx.tenant_id,
                            message="Invoice not found.")


def _fail(exc: Exception):
    if isinstance(exc, EtaValidationError):
        return ValidationFailed(str(exc), extra={"issues": [i.as_dict() for i in exc.issues]})
    if isinstance(exc, EtaConfigurationError):
        return ValidationFailed(str(exc), extra={"missing": exc.missing})
    if isinstance(exc, EtaNotIssuer):
        return Forbidden(str(exc), extra={"issuer_id": exc.issuer_id,
                                          "taxpayer_id": exc.tenant_id})
    if isinstance(exc, EtaRequestError):
        return BadGateway(str(exc), extra={"eta": exc.as_dict()})
    return Conflict(str(exc))


@router.get("/invoices/{invoice_id}/eta", summary="The ETA document and submission state")
async def get_eta(invoice_id: str, ctx: Context = Depends(require("po:read"))):
    await _invoice(ctx, invoice_id)
    return await eta_service.state(ctx.session, ctx.tenant, invoice_id)


@router.post("/invoices/{invoice_id}/eta/prepare",
             summary="Build, validate and sign the ETA document for an invoice")
async def prepare_eta(invoice_id: str, payload: PrepareIn,
                      ctx: Context = Depends(require("invoice:create"))):
    await _invoice(ctx, invoice_id)
    if payload.issuer_role == "tenant":
        # The source of every document this build can produce is a supplier invoice, so declaring
        # the tenant its issuer is a claim about who sold the goods. It needs a permission of its
        # own, not just `invoice:create` + `invoice:approve`, and a written reason on the record.
        if not ctx.can("eta:file_as_issuer"):
            raise Forbidden(
                "Filing an ETA invoice as this tenant needs the eta:file_as_issuer permission: the "
                "recorded invoice is the supplier's document, and declaring the tenant its issuer is "
                "a statement that this tenant sold the goods.")
        if len(payload.justification.strip()) < 10:
            raise ValidationFailed(
                "Filing as the issuer needs a written justification (at least 10 characters) "
                "recorded with the document.")
    vat_rate = None
    if payload.vat_rate.strip():
        try:
            vat_rate = Decimal(payload.vat_rate.strip())
        except InvalidOperation as exc:
            raise ValidationFailed("vat_rate must be a decimal number such as 14 or 5") from exc
    codes = {int(key): value for key, value in payload.item_codes.items()}
    try:
        result = await eta_service.prepare(ctx.session, ctx.tenant, invoice_id,
                                           issuer_role=payload.issuer_role, item_codes=codes,
                                           vat_rate=vat_rate,
                                           justification=payload.justification,
                                           actor_id=ctx.user_id)
    except (EtaError, EtaValidationError, EtaConfigurationError) as exc:
        await ctx.session.commit()
        raise _fail(exc) from exc
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="eta.document_prepared",
                actor_id=ctx.user_id, actor_label=ctx.user.email, entity_type="supplier_invoice",
                entity_id=invoice_id,
                after={"issuer_role": payload.issuer_role, "valid": result["valid"],
                       "justification": payload.justification.strip()[:500],
                       "sha256": result["state"]["payload_sha256"],
                       "issues": [i["code"] for i in result["issues"] if i["severity"] == "error"]},
                ip=ctx.ip, request_id=ctx.request_id)
    await ctx.session.commit()
    return result


@router.post("/invoices/{invoice_id}/eta/submit", summary="Submit the prepared ETA document")
async def submit_eta(invoice_id: str, ctx: Context = Depends(require("invoice:approve"))):
    await _invoice(ctx, invoice_id)
    try:
        result = await eta_service.submit(ctx.session, ctx.tenant, invoice_id, actor_id=ctx.user_id)
    except (EtaError, EtaConfigurationError, EtaNotIssuer, EtaRequestError) as exc:
        await ctx.session.commit()
        raise _fail(exc) from exc
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="eta.document_submitted",
                actor_id=ctx.user_id, actor_label=ctx.user.email, entity_type="supplier_invoice",
                entity_id=invoice_id,
                after={"submission_uuid": result["submission_uuid"],
                       "document_uuid": result["document_uuid"], "status": result["status"]},
                ip=ctx.ip, request_id=ctx.request_id)
    await ctx.session.commit()
    return result


@router.post("/invoices/{invoice_id}/eta/refresh", summary="Read the submission's status from the ETA")
async def refresh_eta(invoice_id: str, ctx: Context = Depends(require("invoice:approve"))):
    await _invoice(ctx, invoice_id)
    try:
        result = await eta_service.refresh(ctx.session, ctx.tenant, invoice_id)
    except (EtaError, EtaConfigurationError, EtaRequestError) as exc:
        await ctx.session.commit()
        raise _fail(exc) from exc
    await ctx.session.commit()
    return result
