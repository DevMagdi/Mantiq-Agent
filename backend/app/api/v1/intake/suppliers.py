"""Requirement intake and master-data endpoints (FR-IN-1..7, FR-SUP-1..6)."""
from __future__ import annotations

import logging
import re
from datetime import UTC, date, datetime, time

from fastapi import APIRouter, Depends, File, Query, UploadFile
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from app.api.deps import Context, require
from app.api.v1.pagination import Page, paged
from app.api.v1.uploads import read_upload
from app.core.errors import Conflict, NotFound, ValidationFailed
from app.db.models.entities import (
    Supplier,
    SupplierCertification,
)
from app.services import supplier_performance
from app.services.audit import audit
from app.services.portal import create_portal_token
from app.services.suppliers import (
    add_flag,
    create_supplier,
    search_suppliers,
    supplier_brief,
    supplier_briefs,
    update_ratings,
)

log = logging.getLogger("procureai.api.intake")
router = APIRouter(tags=["intake"])


# ------------------------------------------------------------------ suppliers
@router.get("/suppliers", summary="List/search suppliers")
async def suppliers(ctx: Context = Depends(require("supplier:read")), q: str = "",
                    country: str | None = None, category: str | None = None, status: str | None = None,
                    pager: Page = Depends(paged())):
    rows, total = await search_suppliers(ctx.session, ctx.tenant_id, q, category=category, country=country,
                                         status=status, limit=pager.size, offset=pager.offset)
    brief_by_id = await supplier_briefs(ctx.session, ctx.tenant, list(rows))
    briefs = [brief_by_id[row.id] for row in rows]
    return {"items": briefs, "total": total, "page": pager.number, "page_size": pager.size}


class SupplierIn(BaseModel):
    # The column is VARCHAR(240): an unbounded string here reached PostgreSQL as an insert that
    # failed there and nowhere else, and the client got a 500 for its own input. The validator now
    # enforces what the column enforces.
    name: str = Field(min_length=1, max_length=240)
    name_ar: str = ""
    legal_name: str = ""
    #: The supplier's tax registration number. It is the receiver's id on an ETA invoice.
    vat_id: str = ""
    country: str = "EG"
    city: str = ""
    address: str = ""
    #: The ETA's receiver address takes these separately; a single address line cannot fill it.
    governate: str = ""
    building_number: str = ""
    postal_code: str = ""
    website: str = ""
    categories: list[str] = Field(default_factory=list)
    email: str = ""
    phone: str = ""
    language: str = "ar"
    source_url: str = ""


_EMAIL_SHAPE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_COUNTRY_SHAPE = re.compile(r"^[A-Za-z]{2}$")
_VAT_SHAPE = re.compile(r"^\d{3}-?\d{3}-?\d{3}$")


def _supplier_field_checks(payload: SupplierIn) -> None:
    """Refuse master data that cannot be true.

    A supplier record is copied onto every RFQ, offer and purchase order that follows, so an address
    with no @ or a country of "XYZ" was stored as typed and repeated down the chain. Each refusal
    names the field it is about, so the screen can point at it.
    """
    email = (payload.email or "").strip()
    if email and not _EMAIL_SHAPE.match(email):
        raise ValidationFailed("Enter a valid email address, for example sales@supplier.com.",
                               code="invalid_email", extra={"field": "email"})
    country = (payload.country or "").strip()
    if country and not _COUNTRY_SHAPE.match(country):
        raise ValidationFailed("The country is a two-letter code, for example EG.",
                               code="invalid_country", extra={"field": "country"})
    vat = (payload.vat_id or "").strip()
    if vat and not _VAT_SHAPE.match(vat):
        raise ValidationFailed("The tax registration number is nine digits, for example 214-583-901.",
                               code="invalid_vat", extra={"field": "vat_id"})
    phone = (payload.phone or "").strip()
    if phone and len(re.sub(r"\D", "", phone)) < 7:
        raise ValidationFailed("Enter a phone number with at least seven digits.",
                               code="invalid_phone", extra={"field": "phone"})


@router.post("/suppliers", status_code=201, summary="Create a supplier")
async def create_supplier_endpoint(payload: SupplierIn, ctx: Context = Depends(require("supplier:create"))):
    _supplier_field_checks(payload)
    # Two rows with one name split the supplier's history, price list and score in half, and the
    # second one looks identical in every picker. The list already carries a dedupe check for
    # discovered candidates; the manual form went straight past it.
    wanted = " ".join(payload.name.split()).casefold()
    existing = (await ctx.session.execute(
        select(Supplier).where(Supplier.tenant_id == ctx.tenant_id)
    )).scalars().all()
    for row in existing:
        if " ".join((row.name or "").split()).casefold() == wanted:
            raise Conflict(f"{row.name} is already in the supplier list.", code="duplicate_supplier",
                           extra={"existing_id": row.id, "existing_name": row.name})
    supplier = await create_supplier(ctx.session, ctx.tenant, name=payload.name, name_ar=payload.name_ar,
                                     country=(payload.country or "EG").strip().upper(),
                                     city=payload.city, website=payload.website,
                                     categories=payload.categories, email=payload.email, phone=payload.phone,
                                     language=payload.language, source_url=payload.source_url,
                                     legal_name=payload.legal_name, vat_id=(payload.vat_id or None),
                                     address=payload.address, governate=payload.governate,
                                     building_number=payload.building_number,
                                     postal_code=payload.postal_code, created_by=ctx.user_id)
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="supplier.created", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="supplier", entity_id=supplier.id,
                after={"name": supplier.name}, ip=ctx.ip, request_id=ctx.request_id)
    await ctx.session.commit()
    brief = await supplier_brief(ctx.session, ctx.tenant, supplier)
    brief.update({"id": supplier.id, "sanctions_status": supplier.sanctions_status, "status": supplier.status})
    return brief


class SupplierUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=240)
    name_ar: str | None = None
    legal_name: str | None = None
    vat_id: str | None = None
    country: str | None = None
    city: str | None = None
    address: str | None = None
    governate: str | None = None
    building_number: str | None = None
    postal_code: str | None = None
    website: str | None = None


@router.patch("/suppliers/{supplier_id}", summary="Edit a supplier's identity and address")
async def update_supplier_endpoint(supplier_id: str, payload: SupplierUpdateIn,
                                   ctx: Context = Depends(require("supplier:update"))):
    """The fields an ETA receiver needs, editable by a human.

    Without this route a supplier's registration number and structured address could only arrive
    through discovery, and an ETA invoice to that supplier could never pass the receiver checks.
    """
    supplier = (await ctx.session.execute(
        select(Supplier).where(Supplier.id == supplier_id, Supplier.tenant_id == ctx.tenant_id)
    )).scalar_one_or_none()
    if not supplier:
        raise NotFound("Supplier not found.")
    changes = {key: value for key, value in payload.model_dump(exclude_unset=True).items()
               if value is not None}
    for key, value in changes.items():
        setattr(supplier, key, value.strip() if isinstance(value, str) else value)
    if "vat_id" in changes and not str(changes["vat_id"]).strip():
        supplier.vat_id = None
    if "website" in changes:
        from app.services.suppliers import normalize_domain

        supplier.domain = normalize_domain(supplier.website)
    await ctx.session.flush()
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="supplier.updated",
                actor_id=ctx.user_id, actor_label=ctx.user.email, entity_type="supplier",
                entity_id=supplier.id, after={"fields": sorted(changes)},
                ip=ctx.ip, request_id=ctx.request_id)
    await ctx.session.commit()
    brief = await supplier_brief(ctx.session, ctx.tenant, supplier)
    brief.update({"id": supplier.id, "sanctions_status": supplier.sanctions_status,
                  "status": supplier.status})
    return brief


@router.get("/suppliers/{supplier_id}", summary="Supplier detail with contacts (PII decrypted for authorised users)")
async def supplier_detail(supplier_id: str, ctx: Context = Depends(require("supplier:read"))):
    supplier = (await ctx.session.execute(
        select(Supplier).where(Supplier.id == supplier_id, Supplier.tenant_id == ctx.tenant_id)
    )).scalar_one_or_none()
    if not supplier:
        raise NotFound("Supplier not found.")
    brief = await supplier_brief(ctx.session, ctx.tenant, supplier)
    brief["notes"] = supplier.notes
    brief["flags"] = supplier.flags
    brief["ratings"] = {
        "price": float(supplier.rating_price or 0), "lead_time": float(supplier.rating_lead_time or 0),
        "quality": supplier_performance.effective_quality(supplier),
        "responsiveness": float(supplier.rating_responsiveness or 0),
    }
    # Which quality number is in force, where it came from, and who overrode it if anyone did. The
    # screen shows this beside the score so a number on a supplier card always has a provenance.
    brief["quality_in_force"] = supplier_performance.quality_view(supplier)
    return brief


class RatingIn(BaseModel):
    price: float | None = None
    lead_time: float | None = None
    quality: float | None = Field(default=None, ge=0, le=100)
    responsiveness: float | None = None
    # A quality figure typed by a human is a judgement, not a measurement: it is stored as an
    # attributed override and needs the reason that goes into the audit chain with it.
    reason: str = ""


@router.post("/suppliers/{supplier_id}/ratings", summary="Record supplier rating inputs")
async def rate_supplier(supplier_id: str, payload: RatingIn, ctx: Context = Depends(require("supplier:update"))):
    supplier = (await ctx.session.execute(
        select(Supplier).where(Supplier.id == supplier_id, Supplier.tenant_id == ctx.tenant_id)
    )).scalar_one_or_none()
    if not supplier:
        raise NotFound("Supplier not found.")
    if payload.quality is not None:
        if len(payload.reason.strip()) < 8:
            raise ValidationFailed(
                "A manual quality figure needs a reason (at least 8 characters) so the next buyer can "
                "judge it. Measured quality comes from confirmed receipts and needs none."
            )
        applied = await supplier_performance.set_quality_override(
            ctx.session, ctx.tenant, supplier, value=payload.quality, reason=payload.reason,
            actor_id=ctx.user_id, actor_label=ctx.user.email,
        )
        if not applied.get("ok"):
            raise ValidationFailed(applied.get("error") or "The quality override was refused.")
    rest = payload.model_dump(exclude_none=True, exclude={"quality", "reason"})
    if rest:
        await update_ratings(ctx.session, ctx.tenant, supplier, **rest, source="manual")
    await ctx.session.commit()
    return {"overall_score": float(supplier.overall_score or 0),
            "quality_in_force": supplier_performance.quality_view(supplier)}


async def _supplier_or_404(ctx: Context, supplier_id: str) -> Supplier:
    supplier = (await ctx.session.execute(
        select(Supplier).where(Supplier.id == supplier_id, Supplier.tenant_id == ctx.tenant_id)
    )).scalar_one_or_none()
    if not supplier:
        raise NotFound("Supplier not found.")
    return supplier


def _period(period_start: date | None, period_end: date | None) -> tuple[datetime | None, datetime | None]:
    """Inclusive calendar days as an inclusive UTC range, so a screen can pass two dates."""
    start = (datetime.combine(period_start, time.min, tzinfo=UTC) if period_start else None)
    end = (datetime.combine(period_end, time.max, tzinfo=UTC) if period_end else None)
    return start, end


@router.get("/suppliers/{supplier_id}/scorecard", summary="Supplier performance scorecard (measured from deliveries)")
async def supplier_scorecard(supplier_id: str, period_start: date | None = Query(default=None),
                            period_end: date | None = Query(default=None),
                            ctx: Context = Depends(require("supplier:read"))):
    supplier = await _supplier_or_404(ctx, supplier_id)
    start, end = _period(period_start, period_end)
    card = await supplier_performance.scorecard(ctx.session, ctx.tenant, supplier,
                                               period_start=start, period_end=end)
    card["reviews"] = [supplier_performance.review_view(row)
                       for row in await supplier_performance.reviews_for(ctx.session, ctx.tenant_id, supplier.id, limit=5)]
    return card


class ReviewIn(BaseModel):
    period_start: date
    period_end: date
    decision: str = Field(default="no_change", pattern="^(approved|watch|probation|suspended|no_change)$")
    notes: str = ""


@router.get("/suppliers/{supplier_id}/reviews", summary="Periodic performance reviews for a supplier")
async def list_supplier_reviews(supplier_id: str, ctx: Context = Depends(require("supplier:read"))):
    supplier = await _supplier_or_404(ctx, supplier_id)
    rows = await supplier_performance.reviews_for(ctx.session, ctx.tenant_id, supplier.id)
    return {"items": [supplier_performance.review_view(row) for row in rows]}


@router.post("/suppliers/{supplier_id}/reviews", status_code=201,
             summary="Record a periodic performance review (judges a period, not a lifetime)")
async def record_supplier_review(supplier_id: str, payload: ReviewIn,
                                ctx: Context = Depends(require("supplier:update"))):
    supplier = await _supplier_or_404(ctx, supplier_id)
    start, end = _period(payload.period_start, payload.period_end)
    result = await supplier_performance.record_review(
        ctx.session, ctx.tenant, supplier, period_start=start, period_end=end,
        decision=payload.decision, notes=payload.notes, reviewer_id=ctx.user_id,
        reviewer_label=ctx.user.email,
    )
    if not result.get("ok"):
        raise Conflict(result.get("error") or "The review was refused.",
                       extra={"review_id": result.get("review_id")})
    await ctx.session.commit()
    return result


class QualityOverrideIn(BaseModel):
    quality: float = Field(ge=0, le=100)
    reason: str = Field(min_length=8, max_length=1000)


@router.post("/suppliers/{supplier_id}/quality-override",
             summary="Override measured quality, with an actor and a reason on record")
async def set_quality_override(supplier_id: str, payload: QualityOverrideIn,
                               ctx: Context = Depends(require("supplier:update"))):
    supplier = await _supplier_or_404(ctx, supplier_id)
    result = await supplier_performance.set_quality_override(
        ctx.session, ctx.tenant, supplier, value=payload.quality, reason=payload.reason,
        actor_id=ctx.user_id, actor_label=ctx.user.email,
    )
    if not result.get("ok"):
        raise ValidationFailed(result.get("error") or "The quality override was refused.")
    await ctx.session.commit()
    return result


@router.post("/suppliers/{supplier_id}/quality-override/clear",
             summary="Drop a quality override and go back to the measured figure")
async def clear_quality_override(supplier_id: str, reason: str = Query(default=""),
                                 ctx: Context = Depends(require("supplier:update"))):
    supplier = await _supplier_or_404(ctx, supplier_id)
    result = await supplier_performance.clear_quality_override(
        ctx.session, ctx.tenant, supplier, reason=reason, actor_id=ctx.user_id,
        actor_label=ctx.user.email,
    )
    if not result.get("ok"):
        raise Conflict(result.get("error") or "The override could not be cleared.")
    await ctx.session.commit()
    return result


class FlagIn(BaseModel):
    flag: str = Field(pattern="^(blacklisted|preferred|approved)$")
    reason: str


@router.post("/suppliers/{supplier_id}/flags", summary="Blacklist / prefer / approve a supplier")
async def flag_supplier(supplier_id: str, payload: FlagIn, ctx: Context = Depends(require("supplier:approve"))):
    supplier = (await ctx.session.execute(
        select(Supplier).where(Supplier.id == supplier_id, Supplier.tenant_id == ctx.tenant_id)
    )).scalar_one_or_none()
    if not supplier:
        raise NotFound("Supplier not found.")
    await add_flag(ctx.session, ctx.tenant, supplier, payload.flag, payload.reason, ctx.user_id)
    await audit(ctx.session, tenant_id=ctx.tenant_id, action=f"supplier.{payload.flag}", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="supplier", entity_id=supplier.id,
                after={"flag": payload.flag, "reason": payload.reason}, ip=ctx.ip, request_id=ctx.request_id)
    await ctx.session.commit()
    return {"ok": True, "status": supplier.status}


class CertificationIn(BaseModel):
    code: str
    issuer: str = ""
    expires_at: datetime | None = None
    evidence_url: str = ""


@router.post("/suppliers/{supplier_id}/certifications", status_code=201, summary="Add a certification")
async def add_certification(supplier_id: str, payload: CertificationIn,
                            ctx: Context = Depends(require("supplier:update"))):
    supplier = (await ctx.session.execute(
        select(Supplier).where(Supplier.id == supplier_id, Supplier.tenant_id == ctx.tenant_id)
    )).scalar_one_or_none()
    if not supplier:
        raise NotFound("Supplier not found.")
    cert = SupplierCertification(tenant_id=ctx.tenant_id, supplier_id=supplier.id, **payload.model_dump())
    ctx.session.add(cert)
    await ctx.session.flush()
    await ctx.session.commit()
    return {"id": cert.id}


@router.post("/suppliers/import", summary="Bulk import suppliers from Excel/CSV")
async def import_suppliers(ctx: Context = Depends(require("supplier:import")), file: UploadFile = File(...)):
    data, filename = await read_upload(file, fallback_name="suppliers.xlsx")
    filename = filename.lower()
    if filename.endswith(".csv"):
        import csv
        import io

        rows = list(csv.DictReader(io.StringIO(data.decode("utf-8-sig", "ignore"))))
    else:
        import openpyxl

        workbook = openpyxl.load_workbook(__import__("io").BytesIO(data), data_only=True, read_only=True)
        sheet = workbook.worksheets[0]
        values = list(sheet.iter_rows(values_only=True))
        headers = [str(h or "").strip().lower() for h in values[0]] if values else []
        rows = [dict(zip(headers, [str(c or "").strip() for c in row], strict=False)) for row in values[1:] if any(row)]
    created, skipped = [], []
    for row in rows:
        name = row.get("name") or row.get("supplier") or row.get("اسم المورد") or row.get("الاسم") or ""
        if not name:
            skipped.append({"row": row, "reason": "MISSING_NAME"})
            continue
        supplier = await create_supplier(
            ctx.session, ctx.tenant, name=name, name_ar=row.get("name_ar", "") or row.get("الاسم العربي", ""),
            country=(row.get("country") or "EG")[:2].upper(), city=row.get("city", ""),
            website=row.get("website", ""), email=row.get("email", ""), phone=row.get("phone", ""),
            categories=[c.strip() for c in (row.get("categories") or "").split(",") if c.strip()],
            created_by=ctx.user_id,
        )
        created.append({"id": supplier.id, "name": supplier.name})
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="supplier.imported", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="supplier", after={"created": len(created)}, ip=ctx.ip)
    await ctx.session.commit()
    return {"created": created, "skipped": skipped}


@router.post("/suppliers/{supplier_id}/portal-link", summary="Signed, expiring supplier self-service link")
async def portal_link(supplier_id: str, ctx: Context = Depends(require("supplier:update")),
                      purpose: str = Query("profile", pattern="^(profile|catalog)$")):
    owned = (await ctx.session.execute(
        select(Supplier.id).where(Supplier.id == supplier_id, Supplier.tenant_id == ctx.tenant_id)
    )).scalar_one_or_none()
    if not owned:
        raise NotFound("Supplier not found.")
    url = await create_portal_token(ctx.session, ctx.tenant, supplier_id, purpose=purpose)
    await ctx.session.commit()
    return {"url": url, "expires_in_days": 14,
            "note": "Share this link with the supplier; no account is required."}


