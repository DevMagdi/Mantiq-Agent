"""The tenant's ETA taxpayer profile: what the ETA needs to know about the taxpayer.

Everything in here belongs to the taxpayer, not to the platform: the registration number, the
activity code (from the ETA's published table), the branch id, the structured address, the ERP
system's Client ID and secret, and the eSeal certificate and key. Nothing is defaulted, guessed or
filled from a plausible constant — an empty field is a named refusal, and an invalid one is rejected
at save time so the mapping can never send it.

Secrets are envelope-encrypted with the tenant's data key (`app.services.crypto`), the same mechanism
the integration store uses, and are never returned by the API.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.base import utcnow
from app.db.models.entities import Tenant, TenantEtaProfile
from app.services import crypto
from app.services.eta import spec
from app.services.eta.activity_codes import ACTIVITY_CODES, is_valid_activity_code
from app.services.eta.errors import EtaConfigurationError, EtaValidationError, Issue
from app.services.eta.mapping import Party
from app.services.eta.signing import SealKey, certificate_summary, load_seal

log = logging.getLogger("procureai.eta")

SECRET_KEYS = ("client_secret", "seal_certificate_pem", "seal_private_key_pem", "seal_key_password")

#: key -> the sentence an operator sees when it is empty. The label says where the value comes from,
#: because "missing client_id" is not actionable and "the Client ID the ETA issued to this ERP system
#: when it was registered on the taxpayer profile" is.
FIELD_LABELS: dict[str, str] = {
    "environment": "the ETA environment (preprod or prod)",
    "taxpayer_registration_number": "the taxpayer registration number from the tax card",
    "taxpayer_name": "the registered taxpayer name",
    "activity_code": "the ETA activity code registered for this branch",
    "branch_id": "the branch id registered with the ETA for this branch",
    "country": "the address country (EG)",
    "governate": "the address governorate",
    "region_city": "the address region and city",
    "street": "the address street",
    "building_number": "the address building number",
    "client_id": "the Client ID the ETA issued to this ERP system",
    "client_secret": "the Client Secret the ETA issued to this ERP system",
    "seal_certificate_pem": "the eSeal certificate (PEM) issued by an ITIDA-licensed provider",
    "seal_private_key_pem": "the eSeal private key (PEM) that goes with that certificate",
}

PLAIN_FIELDS = (
    "environment", "taxpayer_registration_number", "taxpayer_name", "activity_code", "branch_id",
    "country", "governate", "region_city", "street", "building_number", "postal_code", "floor",
    "room", "landmark", "additional_information", "client_id", "on_behalf_of",
)

REQUIRED = tuple(FIELD_LABELS)


@dataclass(frozen=True)
class EtaProfile:
    environment: str
    taxpayer_registration_number: str
    taxpayer_name: str
    activity_code: str
    branch_id: str
    country: str
    governate: str
    region_city: str
    street: str
    building_number: str
    client_id: str
    client_secret: str
    seal_certificate_pem: str
    seal_private_key_pem: str
    seal_key_password: str = ""
    postal_code: str = ""
    floor: str = ""
    room: str = ""
    landmark: str = ""
    additional_information: str = ""
    on_behalf_of: str = ""
    verified_at: datetime | None = None

    @property
    def api_base_url(self) -> str:
        return spec.ENVIRONMENTS[self.environment]["api_base_url"]

    @property
    def identity_base_url(self) -> str:
        return spec.ENVIRONMENTS[self.environment]["identity_base_url"]

    def party(self) -> Party:
        return Party(
            type=spec.PARTY_BUSINESS,
            id=self.taxpayer_registration_number,
            name=self.taxpayer_name,
            country=self.country or "EG",
            governate=self.governate,
            region_city=self.region_city,
            street=self.street,
            building_number=self.building_number,
            postal_code=self.postal_code,
            floor=self.floor,
            room=self.room,
            landmark=self.landmark,
            additional_information=self.additional_information,
            branch_id=self.branch_id,
        )

    def seal(self) -> SealKey:
        return load_seal(self.seal_certificate_pem, self.seal_private_key_pem,
                         self.seal_key_password)


async def _row(session: AsyncSession, tenant_id: str) -> TenantEtaProfile | None:
    return (await session.execute(
        select(TenantEtaProfile).where(TenantEtaProfile.tenant_id == tenant_id)
    )).scalars().first()


async def _secrets(session: AsyncSession, tenant: Tenant,
                   row: TenantEtaProfile | None) -> dict[str, str]:
    if not row or not row.secrets_enc:
        return {}
    try:
        return json.loads(await crypto.decrypt_text(session, tenant, row.secrets_enc, row.key_id))
    except Exception as exc:  # noqa: BLE001 - a wrong key must produce a refusal, not a 500
        log.warning("ETA profile: secrets could not be decrypted (%s)", type(exc).__name__)
        return {}


def _values(row: TenantEtaProfile, secrets: dict[str, str]) -> dict[str, str]:
    values = {key: str(getattr(row, key) or "") for key in PLAIN_FIELDS}
    values.update({key: str(secrets.get(key) or "") for key in SECRET_KEYS})
    return values


def missing_fields(values: dict[str, str]) -> list[str]:
    return [key for key in REQUIRED if not str(values.get(key) or "").strip()]


def validate_values(values: dict[str, str]) -> list[Issue]:
    """Format and code-table checks, applied at save time *and* before every submission."""
    issues: list[Issue] = []
    environment = str(values.get("environment") or "").strip()
    if environment and environment not in spec.ENVIRONMENTS:
        issues.append(Issue("ETA_ENVIRONMENT", "environment",
                            "must be preprod or prod (the two environments the ETA publishes)"))

    registration = str(values.get("taxpayer_registration_number") or "").strip()
    if registration:
        if not registration.isdigit():
            issues.append(Issue("ETA_REGISTRATION_FORMAT", "taxpayer_registration_number",
                                "must be the digits of the tax registration number"))
        elif len(registration) != 9:
            # The ETA does not publish a length rule; every registration number in its own samples
            # (113317713, 313717919, 674859545) is nine digits. A warning, not a block: the ETA is
            # the authority on the number, and refusing a valid one on an inferred rule is worse.
            issues.append(Issue("ETA_REGISTRATION_LENGTH", "taxpayer_registration_number",
                                "is not nine digits; every registration number in the ETA's own "
                                "sample documents is nine digits", severity="warning"))

    activity = str(values.get("activity_code") or "").strip()
    if activity and not is_valid_activity_code(activity):
        issues.append(Issue("ETA_ACTIVITY_CODE", "activity_code",
                            "is not in the ETA's published activity-type table "
                            f"({len(ACTIVITY_CODES)} codes); the value is checked against the "
                            "registered activity of the branch"))

    branch = str(values.get("branch_id") or "").strip()
    if branch and not branch.isdigit():
        issues.append(Issue("ETA_BRANCH_FORMAT", "branch_id",
                            "must be the numeric branch code registered with the ETA",
                            severity="warning"))

    country = str(values.get("country") or "").strip().upper()
    if country and country != "EG":
        issues.append(Issue("ETA_COUNTRY", "country", "must be EG for a business in Egypt"))

    for key in ("governate", "region_city", "street", "building_number"):
        if str(values.get(key) or "").strip() and len(str(values.get(key)).strip()) > 120:
            issues.append(Issue("ETA_ADDRESS_LENGTH", key, "is longer than the ETA's field allows"))

    certificate = str(values.get("seal_certificate_pem") or "")
    private_key = str(values.get("seal_private_key_pem") or "")
    if certificate and private_key:
        try:
            seal = load_seal(certificate, private_key, str(values.get("seal_key_password") or ""))
        except ValueError as exc:
            issues.append(Issue("ETA_SEAL", "seal_certificate_pem", str(exc)))
        else:
            if registration and seal.tax_id and seal.tax_id != registration:
                issues.append(Issue(
                    "ETA_SEAL_TAX_ID", "seal_certificate_pem",
                    f"the certificate carries tax registration number {seal.tax_id}, not "
                    f"{registration}; the ETA rejects a document whose issuer does not match the "
                    "certificate"))
    return issues


async def load(session: AsyncSession, tenant: Tenant) -> tuple[EtaProfile | None, list[str]]:
    """(profile, missing keys). A profile with any missing required value is not returned."""
    row = await _row(session, tenant.id)
    if row is None:
        return None, list(REQUIRED)
    values = _values(row, await _secrets(session, tenant, row))
    missing = missing_fields(values)
    if missing:
        return None, missing
    return EtaProfile(
        environment=values["environment"].strip(),
        taxpayer_registration_number=values["taxpayer_registration_number"].strip(),
        taxpayer_name=values["taxpayer_name"].strip(),
        activity_code=values["activity_code"].strip(),
        branch_id=values["branch_id"].strip(),
        country=(values["country"] or "EG").strip().upper(),
        governate=values["governate"].strip(),
        region_city=values["region_city"].strip(),
        street=values["street"].strip(),
        building_number=values["building_number"].strip(),
        client_id=values["client_id"].strip(),
        client_secret=values["client_secret"],
        seal_certificate_pem=values["seal_certificate_pem"],
        seal_private_key_pem=values["seal_private_key_pem"],
        seal_key_password=values["seal_key_password"],
        postal_code=values["postal_code"].strip(),
        floor=values["floor"].strip(),
        room=values["room"].strip(),
        landmark=values["landmark"].strip(),
        additional_information=values["additional_information"].strip(),
        on_behalf_of=values["on_behalf_of"].strip(),
        verified_at=row.verified_at,
    ), []


async def require(session: AsyncSession, tenant: Tenant) -> EtaProfile:
    """The profile, or a refusal that names every field still missing."""
    profile, missing = await load(session, tenant)
    if profile is None:
        raise EtaConfigurationError(missing, detail=(
            "The ETA taxpayer profile is incomplete. Missing: "
            + "; ".join(FIELD_LABELS.get(key, key) for key in missing)))
    return profile


def snapshot(values: dict[str, str], *, verified_at: datetime | None = None,
             last_error: str = "") -> dict:
    """Everything the settings screen needs, with no secret in it."""
    secret = values.get("client_secret") or ""
    masked = "" if not secret else ("•" * min(12, max(0, len(secret) - 4)) + secret[-4:])
    result = {key: values.get(key, "") for key in PLAIN_FIELDS}
    result["client_secret_masked"] = masked
    result["has_client_secret"] = bool(secret)
    result["has_seal_certificate"] = bool(values.get("seal_certificate_pem"))
    result["has_seal_private_key"] = bool(values.get("seal_private_key_pem"))
    result["verified_at"] = verified_at.isoformat() if verified_at else ""
    result["last_error"] = last_error
    result["missing"] = [{"key": key, "label": FIELD_LABELS.get(key, key)}
                         for key in missing_fields(values)]
    if values.get("seal_certificate_pem") and values.get("seal_private_key_pem"):
        try:
            seal = load_seal(values["seal_certificate_pem"], values["seal_private_key_pem"],
                             values.get("seal_key_password") or "")
            result["certificate"] = certificate_summary(seal)
        except ValueError as exc:
            result["certificate"] = {"error": str(exc)}
    return result


async def current_snapshot(session: AsyncSession, tenant: Tenant) -> dict:
    row = await _row(session, tenant.id)
    if row is None:
        return snapshot({})
    values = _values(row, await _secrets(session, tenant, row))
    return snapshot(values, verified_at=row.verified_at, last_error=row.last_error)


async def save(session: AsyncSession, tenant: Tenant, values: dict[str, str],
               secrets: dict[str, str]) -> dict:
    """Validate and store. A value that would be sent is never stored unvalidated."""
    row = await _row(session, tenant.id)
    existing = await _secrets(session, tenant, row) if row else {}
    merged = {key: str(values.get(key) or "").strip() for key in PLAIN_FIELDS}
    if not merged["country"]:
        merged["country"] = "EG"
    merged["country"] = merged["country"].upper()[:2]
    for key in SECRET_KEYS:
        incoming = str(secrets.get(key) or "")
        # An empty secret field means "keep what is stored"; the screen only ever shows a mask.
        merged[key] = incoming if incoming.strip() else str(existing.get(key) or "")

    issues = validate_values(merged)
    errors = [issue for issue in issues if issue.severity == "error"]
    if errors:
        raise EtaValidationError(errors)

    encrypted, key_id = ("", "")
    payload = {key: merged[key] for key in SECRET_KEYS if merged.get(key)}
    if payload:
        encrypted, key_id = await crypto.encrypt_text(session, tenant, json.dumps(payload))

    if row is None:
        row = TenantEtaProfile(tenant_id=tenant.id)
        session.add(row)
    for key in PLAIN_FIELDS:
        setattr(row, key, merged[key])
    row.secrets_enc = encrypted
    row.key_id = key_id
    row.last_error = ""
    await session.flush()
    return snapshot(merged, verified_at=row.verified_at, last_error=row.last_error)


async def mark_verified(session: AsyncSession, tenant: Tenant, *, error: str = "") -> None:
    row = await _row(session, tenant.id)
    if row is None:
        return
    row.verified_at = utcnow() if not error else row.verified_at
    row.last_error = error[:1000]
    await session.flush()


async def client_for(profile: EtaProfile):
    """The transport, built from the profile. Imported lazily so the service layer stays importable
    without an HTTP client."""
    from app.adapters.eta import EtaClient

    return EtaClient(
        api_base_url=profile.api_base_url,
        identity_base_url=profile.identity_base_url,
        client_id=profile.client_id,
        client_secret=profile.client_secret,
        on_behalf_of=profile.on_behalf_of,
    )
