"""Prepare, sign, submit and track one ETA invoice — with the refusals in front of the wire.

The service is deliberately strict about three things:

* **Who issued the document.** An ETA invoice is signed by its issuer. When the recorded invoice is
  the supplier's (`issuer_role = supplier`), the document can be built and validated but not signed
  or filed by this tenant: the seal and the Client ID belong to the supplier. `submit` refuses with
  `EtaNotIssuer` and names both parties.
* **What the taxpayer profile is missing.** A submission needs the registration number, activity
  code, branch id, structured address, Client ID/secret and eSeal. If any is absent, the refusal
  lists them by name (`EtaConfigurationError.missing`), and nothing is sent.
* **What the ETA answered.** A prepared document is stored with its exact payload text and hash; a
  submission stores the ETA's submission UUID and per-document result. A status is never inferred.
"""
from __future__ import annotations

import hashlib
import logging
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.base import utcnow
from app.db.models.entities import (
    EtaSubmission,
    PurchaseOrder,
    Supplier,
    SupplierInvoice,
    Tenant,
)
from app.services.eta import mapping, signing, validation
from app.services.eta import profile as profile_service
from app.services.eta.canonical import canonical_bytes, dumps_document
from app.services.eta.errors import (
    EtaConfigurationError,
    EtaError,
    EtaNotIssuer,
    EtaRequestError,
    EtaValidationError,
)
from app.services.eta.mapping import IssuerRole

log = logging.getLogger("procureai.eta")

#: Statuses that mean the ETA has the document. Re-preparing one of these would either create a
#: duplicate (the ETA answers 422 DuplicateSubmission for ten minutes) or rewrite the record of what
#: was filed, so it is refused.
FILED_STATUSES = ("submitted", "valid", "invalid_document", "rejected", "cancelled")


async def _context(session: AsyncSession, tenant_id: str, invoice_id: str):
    invoice = (await session.execute(
        select(SupplierInvoice).where(SupplierInvoice.id == invoice_id,
                                      SupplierInvoice.tenant_id == tenant_id)
    )).scalar_one_or_none()
    if invoice is None:
        return None, None, None
    po = (await session.execute(
        select(PurchaseOrder).where(PurchaseOrder.id == invoice.po_id,
                                    PurchaseOrder.tenant_id == tenant_id)
    )).scalar_one_or_none()
    supplier = (await session.execute(
        select(Supplier).where(Supplier.id == invoice.supplier_id,
                               Supplier.tenant_id == tenant_id)
    )).scalar_one_or_none()
    return invoice, po, supplier


async def _row(session: AsyncSession, tenant_id: str, invoice_id: str) -> EtaSubmission | None:
    return (await session.execute(
        select(EtaSubmission).where(EtaSubmission.tenant_id == tenant_id,
                                    EtaSubmission.invoice_id == invoice_id)
    )).scalars().first()


def view(row: EtaSubmission | None) -> dict:
    if row is None:
        return {"prepared": False, "status": "not_prepared"}
    return {
        "prepared": True,
        "status": row.status,
        "issuer_role": row.issuer_role,
        "environment": row.environment,
        "internal_id": row.internal_id,
        "submission_uuid": row.submission_uuid,
        "document_uuid": row.document_uuid,
        "long_id": row.long_id,
        "eta_status": row.eta_status,
        "last_error": row.last_error,
        "payload_sha256": row.payload_sha256,
        "signed": bool(row.signature),
        "submitted_at": row.submitted_at.isoformat() if row.submitted_at else "",
        "last_checked_at": row.last_checked_at.isoformat() if row.last_checked_at else "",
        "validation": row.validation or {},
    }


async def prepare(session: AsyncSession, tenant: Tenant, invoice_id: str, *,
                  issuer_role: str, item_codes: dict[int, dict] | None = None,
                  vat_rate: Decimal | None = None, justification: str = "",
                  actor_id: str | None = None) -> dict:
    """Build, validate and (when the tenant is the issuer) sign one ETA document.

    Returns the document, its validation findings and the stored state. An invalid document is
    returned, not raised: the screen needs to show which fields are missing. `submit` is what refuses.
    """
    try:
        role = IssuerRole(str(issuer_role))
    except ValueError as exc:
        raise EtaValidationError([validation.Issue(
            "ETA_ISSUER_ROLE", "issuer_role",
            "must be 'tenant' (this taxpayer sold the goods) or 'supplier' (the invoice is the "
            "supplier's document)")]) from exc

    invoice, po, supplier = await _context(session, tenant.id, invoice_id)
    if invoice is None:
        raise EtaError("invoice not found")
    if po is None or supplier is None:
        raise EtaError("the invoice's purchase order or supplier is missing")
    existing = await _row(session, tenant.id, invoice_id)
    if existing and existing.status in FILED_STATUSES:
        raise EtaError(
            f"This invoice already has an ETA document in status '{existing.status}'. A filed "
            "document is not re-prepared; cancel it at the ETA or issue a credit note.")

    eta_profile = await profile_service.require(session, tenant)

    try:
        document = mapping.invoice_from_procurement(
            invoice=invoice, po=po, supplier=supplier, receiver=eta_profile.party(),
            issuer_role=role,
            activity_code=eta_profile.activity_code if role is IssuerRole.TENANT else "",
            item_codes=item_codes,
            issued_at=invoice.invoice_date or invoice.created_at,
            vat_rate=vat_rate,
        )
    except ValueError as exc:
        raise EtaValidationError([validation.Issue("ETA_MAPPING", "invoice", str(exc))]) from exc
    issues = validation.validate_invoice(document)
    errors = [issue for issue in issues if issue.severity == "error"]

    signature = ""
    if not errors and role is IssuerRole.TENANT:
        seal = eta_profile.seal()
        if seal.tax_id and seal.tax_id != eta_profile.taxpayer_registration_number:
            raise EtaConfigurationError(
                ["seal_certificate_pem"],
                detail=(f"The eSeal certificate carries tax registration number {seal.tax_id}, not "
                        f"{eta_profile.taxpayer_registration_number}. The ETA rejects a document "
                        "whose issuer does not match the signing certificate."))
        signature = signing.sign_document(document, seal)
        document["signatures"] = [{mapping.spec.WIRE_SIGNATURE_TYPE: mapping.spec.SIGNATURE_ISSUER,
                                   "value": signature}]

    payload_text = dumps_document(document)
    row = existing or EtaSubmission(tenant_id=tenant.id, invoice_id=invoice.id)
    row.environment = eta_profile.environment
    row.issuer_role = role.value
    row.internal_id = str(invoice.number)
    row.status = "invalid" if errors else ("ready" if signature else "draft")
    row.payload = payload_text
    row.payload_sha256 = hashlib.sha256(canonical_bytes(document)).hexdigest()
    row.signature = signature
    row.validation = {"issues": [issue.as_dict() for issue in issues],
                      "valid": not errors}
    row.last_error = ""
    row.justification = justification.strip()[:2000]
    row.created_by = row.created_by or actor_id
    if existing is None:
        session.add(row)
    await session.flush()

    return {"valid": not errors, "document": document,
            "issues": [issue.as_dict() for issue in issues], "state": view(row),
            "issuer_role": role.value,
            "submission_blocked": _blocked_reason(role, eta_profile)}


def _blocked_reason(role: IssuerRole, eta_profile) -> str:
    if role is IssuerRole.SUPPLIER:
        return ("This document is the supplier's invoice. Only the supplier can sign and submit it, "
                "with its own eSeal and Client ID; this tenant is the receiver. The payload is shown "
                "so the buyer can check it against the published structure.")
    return ""


async def submit(session: AsyncSession, tenant: Tenant, invoice_id: str, *,
                 actor_id: str | None = None) -> dict:
    """Send the prepared document. Refuses before the wire when authority or credentials are absent."""
    row = await _row(session, tenant.id, invoice_id)
    if row is None:
        raise EtaError("No ETA document has been prepared for this invoice; prepare it first.")
    if row.status in ("submitted", "valid"):
        return view(row)
    if row.issuer_role != IssuerRole.TENANT.value:
        issuer = ""
        invoice, _po, supplier = await _context(session, tenant.id, invoice_id)
        if supplier is not None:
            issuer = (supplier.vat_id or supplier.name or "").strip()
        eta_profile, _missing = await profile_service.load(session, tenant)
        raise EtaNotIssuer(issuer, eta_profile.taxpayer_registration_number if eta_profile else "",
                           detail=(
                               "This invoice is the supplier's document, so the issuer is the "
                               f"supplier ({issuer or 'unknown'}), not this taxpayer. Only the issuer "
                               "can sign and submit an ETA invoice; the buyer cannot file it on the "
                               "supplier's behalf."))
    if not row.signature:
        raise EtaError("The document is not signed. Prepare it again once the taxpayer profile is "
                       "complete.")
    eta_profile = await profile_service.require(session, tenant)

    client = await profile_service.client_for(eta_profile)
    try:
        answer = await client.submit_text(row.payload)
    except EtaRequestError as exc:
        row.status = "error"
        row.last_error = str(exc)[:1000]
        await session.flush()
        raise

    accepted = answer.get("acceptedDocuments") or []
    rejected = answer.get("rejectedDocuments") or []
    row.submission_uuid = str(answer.get("submissionUUID") or "")
    row.submitted_at = utcnow()
    if accepted:
        first = accepted[0]
        row.document_uuid = str(first.get("uuid") or "")
        row.long_id = str(first.get("longId") or "")
        row.status = "submitted"
        row.eta_status = "submitted"
        row.last_error = ""
    else:
        row.status = "rejected"
        error = (rejected[0] or {}).get("error") if rejected else {}
        row.last_error = str((error or {}).get("message") or "the ETA accepted no document")[:1000]
    await session.flush()
    log.info("ETA submission tenant=%s invoice=%s submission=%s accepted=%d rejected=%d",
             tenant.id, invoice_id, row.submission_uuid, len(accepted), len(rejected))
    return {**view(row), "accepted": accepted, "rejected": rejected}


async def refresh(session: AsyncSession, tenant: Tenant, invoice_id: str) -> dict:
    """Ask the ETA for the submission's status and, when accepted, the document's validation."""
    row = await _row(session, tenant.id, invoice_id)
    if row is None or not row.submission_uuid:
        raise EtaError("This invoice has no ETA submission to check.")
    eta_profile = await profile_service.require(session, tenant)
    client = await profile_service.client_for(eta_profile)
    answer = await client.submission(row.submission_uuid)
    overall = str(answer.get("overallStatus") or "")
    row.eta_status = overall
    row.last_checked_at = datetime.now(UTC)
    summaries = answer.get("documentSummary") or []
    if summaries:
        summary = summaries[0]
        row.document_uuid = str(summary.get("uuid") or row.document_uuid)
        status = str(summary.get("status") or "").lower()
        if status == "valid":
            row.status = "valid"
        elif status in ("invalid", "rejected", "cancelled"):
            row.status = "invalid_document" if status == "invalid" else status
    if row.document_uuid and row.status in ("submitted", "valid", "invalid_document"):
        try:
            details = await client.document_details(row.document_uuid)
        except EtaRequestError as exc:
            row.last_error = str(exc)[:1000]
        else:
            row.eta_status = str(details.get("status") or row.eta_status)
            row.validation = {**(row.validation or {}),
                              "eta": {"status": details.get("status"),
                                      "validationResults": details.get("validationResults")}}
    await session.flush()
    return view(row)


async def state(session: AsyncSession, tenant: Tenant, invoice_id: str) -> dict:
    return view(await _row(session, tenant.id, invoice_id))
