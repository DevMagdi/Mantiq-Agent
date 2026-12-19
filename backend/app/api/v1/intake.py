"""Requirement intake and master-data endpoints (FR-IN-1..7, FR-SUP-1..6)."""
from __future__ import annotations

import logging
import re
from datetime import UTC, date, datetime, time

from fastapi import APIRouter, Depends, File, Query, UploadFile
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from app.api.deps import Context, require, require_any
from app.api.v1.pagination import Page, paged
from app.api.v1.uploads import read_upload
from app.api.validation import CleanText
from app.core.errors import Conflict, NotFound, ValidationFailed
from app.db.models.entities import (
    Attachment,
    Category,
    ClarificationQuestion,
    Plant,
    PRLine,
    PurchaseRequisition,
    Supplier,
    SupplierCertification,
    TaxonomyNode,
    User,
)
from app.services import intake, numbers, supplier_performance
from app.services.audit import audit
from app.services.common import notify
from app.services.discovery import approve_candidates, list_candidates, reject_candidates, run_discovery
from app.services.erp_service import import_requisitions, test_connection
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


# ------------------------------------------------------------------ masters
@router.get("/plants", summary="List plants")
async def list_plants(ctx: Context = Depends(require("pr:read"))):
    rows = list((await ctx.session.execute(
        select(Plant).where(Plant.tenant_id == ctx.tenant_id, Plant.deleted_at.is_(None)).order_by(Plant.name)
    )).scalars().all())
    return {"items": [{"id": p.id, "code": p.code, "name": p.name, "name_ar": p.name_ar,
                       "city": p.city, "country": p.country, "is_active": p.is_active} for p in rows]}


class PlantIn(BaseModel):
    code: str
    name: str
    name_ar: str = ""
    city: str = ""
    country: str = "EG"
    address: str = ""


@router.post("/plants", status_code=201, summary="Create a plant")
async def create_plant(payload: PlantIn, ctx: Context = Depends(require("settings:update"))):
    plant = Plant(tenant_id=ctx.tenant_id, created_by=ctx.user_id, **payload.model_dump())
    ctx.session.add(plant)
    await ctx.session.flush()
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="plant.created", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="plant", entity_id=plant.id, after=payload.model_dump())
    await ctx.session.commit()
    return {"id": plant.id}


@router.get("/categories", summary="List tenant categories")
async def list_categories(ctx: Context = Depends(require("pr:read"))):
    rows = list((await ctx.session.execute(
        select(Category).where(Category.tenant_id == ctx.tenant_id).order_by(Category.code)
    )).scalars().all())
    return {"items": [{"id": c.id, "code": c.code, "name": c.name, "name_ar": c.name_ar,
                       "taxonomy_code": c.taxonomy_code, "weights": c.default_weights} for c in rows]}


@router.get("/taxonomy", summary="UNSPSC-based taxonomy (searchable)")
async def taxonomy(ctx: Context = Depends(require("pr:read")), q: str = ""):
    rows = list((await ctx.session.execute(select(TaxonomyNode).order_by(TaxonomyNode.code))).scalars().all())
    if q:
        from app.services.taxonomy import normalize_text

        needle = normalize_text(q)
        rows = [r for r in rows if needle in normalize_text(r.name) or needle in normalize_text(r.name_ar)
                or any(needle in normalize_text(k) for k in (r.keywords or []))]
    return {"items": [{"code": r.code, "name": r.name, "name_ar": r.name_ar, "parent_code": r.parent_code,
                       "default_uom": r.default_uom, "keywords": r.keywords} for r in rows]}


@router.get("/unit-conversions", summary="Unit conversion table used by normalization")
async def unit_conversions(ctx: Context = Depends(require("pr:read"))):
    return {"items": [
        {"from": from_unit, "to": to_unit,
         "factor": str(numbers.unit_factor(from_unit, to_unit) or "")}
        for from_unit, to_unit in [("t", "kg"), ("kg", "t"), ("lb", "kg"), ("m", "ft"), ("doz", "pcs"),
                                    ("drum", "l")]
    ]}


# ------------------------------------------------------------------ PRs
@router.get("/requests", summary="List purchase requisitions")
async def list_prs(ctx: Context = Depends(require("pr:read")), status: str | None = None,
                   q: str | None = None, pager: Page = Depends(paged())):
    from sqlalchemy import func

    filters = [PurchaseRequisition.tenant_id == ctx.tenant_id, PurchaseRequisition.deleted_at.is_(None)]
    if status:
        filters.append(PurchaseRequisition.status == status)
    if q:
        filters.append(PurchaseRequisition.title.ilike(f"%{q}%"))
    total = (await ctx.session.execute(
        select(func.count()).select_from(PurchaseRequisition).where(*filters)
    )).scalar_one()
    rows = list((await ctx.session.execute(
        select(PurchaseRequisition).where(*filters)
        .order_by(PurchaseRequisition.created_at.desc())
        .limit(pager.size).offset(pager.offset)
    )).scalars().all())
    return {"items": [{
        "id": pr.id, "code": pr.code, "title": pr.title, "status": pr.status, "source": pr.source,
        "currency": pr.currency, "total_estimate": str(pr.total_estimate),
        "confidence": float(pr.confidence or 0), "needed_by": pr.needed_by,
        "clarification_resolved": pr.clarification_resolved, "created_at": pr.created_at,
        "department": pr.department, "assigned_to": pr.assigned_to, "assigned_at": pr.assigned_at,
    } for pr in rows], "total": int(total), "page": pager.number, "page_size": pager.size}


@router.get("/requests/{pr_id}", summary="Requisition detail with lines and open questions")
async def get_pr(pr_id: str, ctx: Context = Depends(require("pr:read"))):
    pr = (await ctx.session.execute(
        select(PurchaseRequisition).where(PurchaseRequisition.id == pr_id,
                                          PurchaseRequisition.tenant_id == ctx.tenant_id)
    )).scalar_one_or_none()
    if not pr:
        raise NotFound("Requisition not found.")
    lines = list((await ctx.session.execute(
        select(PRLine).where(PRLine.pr_id == pr.id).order_by(PRLine.line_no)
    )).scalars().all())
    questions = list((await ctx.session.execute(
        select(ClarificationQuestion).where(ClarificationQuestion.pr_id == pr.id)
        .order_by(ClarificationQuestion.asked_at)
    )).scalars().all())
    from app.services.catalog_data import TAXONOMY
    from app.services.taxonomy import Classifier

    classifier = Classifier(TAXONOMY)
    return {
        "id": pr.id, "code": pr.code, "title": pr.title, "status": pr.status, "source": pr.source,
        "currency": pr.currency, "total_estimate": str(pr.total_estimate),
        "confidence": float(pr.confidence or 0), "needed_by": pr.needed_by,
        "clarification_resolved": pr.clarification_resolved, "notes": pr.notes,
        "plant_id": pr.plant_id, "raw_input": pr.raw_input[:4000],
        "department": pr.department, "assigned_to": pr.assigned_to, "assigned_at": pr.assigned_at,
        "requested_by": pr.requested_by,
        "lines": [{
            "id": line.id, "line_no": line.line_no, "description": line.description,
            "quantity": str(line.quantity), "uom": line.uom, "taxonomy_code": line.taxonomy_code,
            "category_code": line.category_code, "target_price": str(line.target_price or ""),
            "currency": line.currency, "confidence": float(line.normalization_confidence or 0),
            "needs_review": float(line.normalization_confidence or 0) < 0.75,
            "candidates": [c.__dict__ for c in classifier.classify(line.description)],
            "attributes": line.attributes, "quoted_text": line.quoted_text,
        } for line in lines],
        "clarifications": [{
            "id": q.id, "field": q.field, "question": q.question, "question_ar": q.question_ar,
            "status": q.status, "answer": q.answer,
        } for q in questions],
    }


# ------------------------------------------------------------------ Excel intake
@router.post("/intake/excel/preview", summary="Upload Excel/CSV and preview auto-mapping + validation")
async def excel_preview(ctx: Context = Depends(require("pr:create")), file: UploadFile = File(...)):
    filename = file.filename or "upload.xlsx"
    if not filename.lower().endswith((".xlsx", ".xls", ".xlsm", ".csv")):
        raise ValidationFailed("Only .xlsx, .xls, .xlsm and .csv are supported.")
    data, filename = await read_upload(file, fallback_name=filename)
    payload = await intake.parse_spreadsheet(ctx.session, ctx.tenant, data=data, filename=filename)
    attachment = await intake.store_upload(ctx.session, ctx.tenant, data=data, filename=filename,
                                           payload=payload, uploaded_by=ctx.user_id)
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="intake.excel_parsed", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="attachment", entity_id=attachment.id,
                after={"rows": payload["stats"]["rows"]}, ip=ctx.ip, request_id=ctx.request_id)
    await ctx.session.commit()
    return {**payload, "attachment_id": attachment.id}


class ImportConfirmIn(BaseModel):
    attachment_id: str
    mapping: dict[str, str] = Field(default_factory=dict)
    rows: list[dict] = Field(default_factory=list)
    plant_code: str | None = None
    title: str | None = None


@router.post("/intake/excel/confirm", status_code=201, summary="Confirm mapping and create the requisition")
async def excel_confirm(payload: ImportConfirmIn, ctx: Context = Depends(require("pr:create"))):
    attachment = (await ctx.session.execute(
        select(Attachment).where(Attachment.id == payload.attachment_id,
                                 Attachment.tenant_id == ctx.tenant_id)
    )).scalar_one_or_none()
    if not attachment:
        raise NotFound("Upload not found.")
    pr = await intake.confirm_excel_import(ctx.session, ctx.tenant, attachment=attachment,
                                           rows=payload.rows, mapping=payload.mapping,
                                           plant_code=payload.plant_code, requested_by=ctx.user_id,
                                           title=payload.title)
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="intake.excel_imported", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="purchase_requisition", entity_id=pr.id,
                after={"code": pr.code}, ip=ctx.ip, request_id=ctx.request_id)
    await ctx.session.commit()
    return {"id": pr.id, "code": pr.code, "status": pr.status,
            "clarification_resolved": pr.clarification_resolved}


# ------------------------------------------------------------------ text / voice / scan / email
class TextIntakeIn(BaseModel):
    # `CleanText` refuses a NUL byte: PostgreSQL cannot store one, and the client used to get a 500.
    # `title` is bounded by `purchase_requisition.title` (varchar 240) — an unbounded title was the
    # same overflow class as the settings and API-key names, reachable from this route.
    text: CleanText = Field(min_length=2, max_length=20000)
    plant_code: str | None = Field(None, max_length=32)
    title: CleanText | None = Field(None, max_length=240)


@router.post("/intake/text", status_code=201, summary="Create a requisition from free text (AR/EN)")
async def intake_text(payload: TextIntakeIn, ctx: Context = Depends(require("pr:create"))):
    pr = await intake.intake_free_text(ctx.session, ctx.tenant, text=payload.text, source="text",
                                       requested_by=ctx.user_id, plant_code=payload.plant_code,
                                       title=payload.title)
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="intake.text", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="purchase_requisition", entity_id=pr.id,
                after={"code": pr.code}, ip=ctx.ip, request_id=ctx.request_id)
    await ctx.session.commit()
    return {"id": pr.id, "code": pr.code, "status": pr.status}


@router.post("/intake/voice", status_code=201, summary="Voice request via the STT adapter")
async def intake_voice(ctx: Context = Depends(require("pr:create")), file: UploadFile = File(...)):
    data, filename = await read_upload(file, fallback_name="voice.webm")
    pr, transcript = await intake.intake_voice(ctx.session, ctx.tenant, data=data,
                                               filename=filename,
                                               requested_by=ctx.user_id)
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="intake.voice", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="purchase_requisition", entity_id=pr.id,
                after={"code": pr.code}, ip=ctx.ip, request_id=ctx.request_id)
    await ctx.session.commit()
    return {"id": pr.id, "code": pr.code, "status": pr.status, "transcript": transcript}


@router.post("/intake/scan", status_code=201, summary="Scanned / photographed request via OCR")
async def intake_scan(ctx: Context = Depends(require("pr:create")), file: UploadFile = File(...)):
    data, filename = await read_upload(file, fallback_name="scan.png")
    pr, text = await intake.intake_scan(ctx.session, ctx.tenant, data=data,
                                        filename=filename, requested_by=ctx.user_id)
    await ctx.session.commit()
    return {"id": pr.id, "code": pr.code, "status": pr.status, "ocr_text": text}


class EmailIntakeIn(BaseModel):
    sender: str = Field(max_length=320)
    subject: CleanText = Field(max_length=240)
    body: CleanText = Field(max_length=20000)


@router.post("/intake/email", status_code=201, summary="Email-to-PR (inbound address / forwarded mail)")
async def intake_email(payload: EmailIntakeIn, ctx: Context = Depends(require("pr:create"))):
    pr = await intake.intake_email(ctx.session, ctx.tenant, sender=payload.sender, subject=payload.subject,
                                   body=payload.body, requested_by=ctx.user_id)
    await ctx.session.commit()
    return {"id": pr.id, "code": pr.code, "status": pr.status}


@router.get("/intake/inbound-address", summary="Per-tenant inbound email address")
async def inbound_address(ctx: Context = Depends(require("pr:read"))):
    from app.services.common import inbound_address as address

    return {"address": address(ctx.tenant), "note": "Forward or send requirements to this address."}


# ------------------------------------------------------------------ clarifications & normalization
class AnswerIn(BaseModel):
    answer: str | None = None
    waive: bool = False


@router.post("/requests/{pr_id}/clarifications/{question_id}/answer", summary="Answer or waive a clarification")
async def answer_clarification(pr_id: str, question_id: str, payload: AnswerIn,
                               ctx: Context = Depends(require("pr:update"))):
    question = (await ctx.session.execute(
        select(ClarificationQuestion).where(ClarificationQuestion.id == question_id,
                                            ClarificationQuestion.tenant_id == ctx.tenant_id,
                                            ClarificationQuestion.pr_id == pr_id)
    )).scalar_one_or_none()
    if not question:
        raise NotFound("Question not found.")
    if not payload.waive and not payload.answer:
        raise ValidationFailed("Provide an answer or waive the question.")
    await intake.answer_clarification(ctx.session, ctx.tenant, question, answer=payload.answer,
                                      waived=payload.waive, user_id=ctx.user_id)
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="pr.clarification_answered",
                actor_id=ctx.user_id, actor_label=ctx.user.email, entity_type="clarification_question",
                entity_id=question.id, after={"status": question.status}, ip=ctx.ip,
                request_id=ctx.request_id)
    await ctx.session.commit()
    return {"ok": True, "status": question.status}


class NormalizeIn(BaseModel):
    taxonomy_code: str


@router.post("/requests/{pr_id}/lines/{line_id}/normalize", summary="Confirm/correct item normalization")
async def normalize_line_endpoint(pr_id: str, line_id: str, payload: NormalizeIn,
                                  ctx: Context = Depends(require_any("pr:update", "pr:verify"))):
    line = (await ctx.session.execute(
        select(PRLine).where(PRLine.id == line_id, PRLine.pr_id == pr_id, PRLine.tenant_id == ctx.tenant_id)
    )).scalar_one_or_none()
    if not line:
        raise NotFound("Line not found.")
    node = (await ctx.session.execute(
        select(TaxonomyNode).where(TaxonomyNode.code == payload.taxonomy_code)
    )).scalar_one_or_none()
    if not node:
        raise ValidationFailed("Unknown taxonomy code.")
    await intake.confirm_line_normalization(ctx.session, ctx.tenant, line, payload.taxonomy_code, ctx.user)
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="pr.line_normalized", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="pr_line", entity_id=line.id,
                after={"taxonomy_code": payload.taxonomy_code})
    await ctx.session.commit()
    return {"ok": True, "taxonomy_code": line.taxonomy_code}


@router.post("/requests/{pr_id}/submit", summary="Mark a requisition ready for RFQ creation")
async def submit_pr(pr_id: str, ctx: Context = Depends(require("pr:update"))):
    pr = (await ctx.session.execute(
        select(PurchaseRequisition).where(PurchaseRequisition.id == pr_id,
                                          PurchaseRequisition.tenant_id == ctx.tenant_id)
    )).scalar_one_or_none()
    if not pr:
        raise NotFound("Requisition not found.")
    open_questions = list((await ctx.session.execute(
        select(ClarificationQuestion).where(ClarificationQuestion.pr_id == pr.id,
                                            ClarificationQuestion.status == "open")
    )).scalars().all())
    if open_questions:
        raise ValidationFailed("Resolve or waive all clarification questions before creating an RFQ.",
                               extra={"open_questions": [q.field for q in open_questions]})
    # Commitment control: the requisition's money is decided here, once, and the decision is audited
    # whether it allows or refuses. It used to be skipped whenever the estimate was missing or zero,
    # which made "no estimate" a way to spend without a decision. With enforcement off for this
    # tenant nothing is refused and the decision says so in the response; with it on, an uncoded,
    # unpriced or over-cap requisition is refused with the numbers and the remedies that fix it.
    from app.api.v1.budget import refusal as budget_refusal
    from app.services import budget as budget_service

    try:
        budget_decision = await budget_service.commit_document(
            ctx.session, ctx.tenant, ref_type="requisition", ref_id=pr.id,
            amount=pr.total_estimate, currency=pr.currency,
            cost_center_id=pr.cost_center_id, category_code=pr.category_code,
            actor_type="user", actor_id=ctx.user_id, reason=f"requisition {pr.code}",
            label=f"requisition {pr.code}",
        )
    except budget_service.BudgetRefused as refused:
        await audit(ctx.session, tenant_id=ctx.tenant_id, action="budget.requisition_refused",
                    actor_id=ctx.user_id, actor_label=ctx.user.email, entity_type="purchase_requisition",
                    entity_id=pr.id, after={"pr_id": pr.id, "code": refused.code,
                                            "detail": budget_service.jsonable(refused.detail)})
        await ctx.session.commit()
        raise budget_refusal(refused) from refused
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="budget.requisition_checked",
                actor_id=ctx.user_id, actor_label=ctx.user.email, entity_type="budget",
                entity_id=budget_decision.get("budget") or pr.id,
                after={"pr_id": pr.id, "decision": budget_service.jsonable(budget_decision),
                       "mode": budget_decision.get("mode")})
    pr.status = "ready"
    pr.clarification_resolved = True
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="pr.submitted", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="purchase_requisition", entity_id=pr.id)
    await ctx.session.commit()
    # The decision travels with the answer: a screen that says "submitted" without saying whether the
    # money was checked is the state this branch exists to remove.
    return {"ok": True, "status": pr.status,
            "budget": budget_service.jsonable(budget_decision)}


class AssignIn(BaseModel):
    """Route a requisition to a named procurement owner (phase 2, requirement 1.1)."""

    assigned_to: str | None = None
    department: str = ""


@router.post("/requests/{pr_id}/assign", summary="Route a requisition to a procurement owner")
async def assign_pr(pr_id: str, payload: AssignIn, ctx: Context = Depends(require("pr:update"))):
    pr = (await ctx.session.execute(
        select(PurchaseRequisition).where(PurchaseRequisition.id == pr_id,
                                          PurchaseRequisition.tenant_id == ctx.tenant_id)
    )).scalar_one_or_none()
    if not pr:
        raise NotFound("Requisition not found.")
    if pr.status in {"cancelled", "rfq_created"}:
        raise Conflict(f"A requisition in status '{pr.status}' can no longer be routed.")
    owner_id = payload.assigned_to or ctx.user_id
    owner = (await ctx.session.execute(
        select(User).where(User.id == owner_id, User.tenant_id == ctx.tenant_id)
    )).scalar_one_or_none()
    if not owner:
        raise NotFound("The named owner is not a user of this tenant.")
    if not ({owner.primary_role, *(owner.roles or [])} & {"buyer", "procurement_manager", "admin"}):
        raise ValidationFailed("A requisition can only be routed to procurement (buyer or manager).")
    before = {"status": pr.status, "assigned_to": pr.assigned_to, "department": pr.department}
    pr.assigned_to = owner.id
    pr.assigned_at = datetime.now(UTC)
    if payload.department.strip():
        pr.department = payload.department.strip()[:120]
    # Routing is what moves a request from the requesting department into procurement.
    if pr.status in {"draft", "clarifying", "ready"}:
        pr.status = "in_procurement"
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="pr.assigned", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="purchase_requisition", entity_id=pr.id,
                before=before, after={"status": pr.status, "assigned_to": pr.assigned_to,
                                      "department": pr.department},
                ip=ctx.ip, request_id=ctx.request_id)
    await notify(ctx.session, tenant_id=ctx.tenant_id, user_id=owner.id, kind="requisition_assigned",
                 title=f"Requisition {pr.code} routed to you",
                 title_ar=f"تم تحويل الطلب {pr.code} إليك",
                 body=f"{pr.title} · {payload.department or pr.department}".strip(" ·"),
                 link=f"/requests/{pr.id}", severity="warning")
    await ctx.session.commit()
    return {"ok": True, "status": pr.status, "assigned_to": pr.assigned_to,
            "assigned_to_name": owner.full_name or owner.email, "department": pr.department,
            "assigned_at": pr.assigned_at}


# ------------------------------------------------------------------ ERP
@router.get("/erp/test", summary="Test the configured ERP connector")
async def erp_test(ctx: Context = Depends(require("admin:integrations"))):
    return await test_connection()


@router.post("/erp/import", summary="Import requisitions from the ERP connector")
async def erp_import(ctx: Context = Depends(require("pr:create")), limit: int = Query(20, le=100)):
    created = await import_requisitions(ctx.session, ctx.tenant, limit=limit, requested_by=ctx.user_id)
    await ctx.session.commit()
    return {"imported": created, "count": len(created)}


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


def _supplier_field_checks(payload: "SupplierIn") -> None:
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


# ------------------------------------------------------------------ discovery
class DiscoveryIn(BaseModel):
    query: str
    country: str = "EG"
    category_code: str | None = None
    max_results: int = Field(24, ge=1, le=60)


@router.post("/suppliers/discovery", status_code=201, summary="Run autonomous supplier discovery")
async def discover(payload: DiscoveryIn, ctx: Context = Depends(require("supplier:discovery"))):
    job = await run_discovery(ctx.session, ctx.tenant, query=payload.query, country=payload.country,
                              category_code=payload.category_code, max_results=payload.max_results,
                              requested_by=ctx.user_id)
    candidates = await list_candidates(ctx.session, ctx.tenant_id, job.id)
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="discovery.run", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="discovery_job", entity_id=job.id,
                after={"query": payload.query, "found": job.found_count}, ip=ctx.ip, request_id=ctx.request_id)
    await ctx.session.commit()
    return {"job_id": job.id, "status": job.status, "provider": job.provider,
            "found": job.found_count, "candidates": [{
                "id": c.id, "name": c.name, "name_ar": c.name_ar, "website": c.website,
                "city": c.city, "country": c.country, "confidence": float(c.confidence or 0),
                "source_url": c.source_url, "dedup_status": c.dedup_status, "status": c.status,
                "contact_email": c.contact_email, "evidence": c.evidence,
            } for c in candidates]}


@router.get("/suppliers/discovery/{job_id}", summary="Discovery job results")
async def discovery_job(job_id: str, ctx: Context = Depends(require("supplier:read"))):
    candidates = await list_candidates(ctx.session, ctx.tenant_id, job_id)
    return {"job_id": job_id, "candidates": [{
        "id": c.id, "name": c.name, "name_ar": c.name_ar, "website": c.website, "city": c.city,
        "confidence": float(c.confidence or 0), "source_url": c.source_url,
        "dedup_status": c.dedup_status, "status": c.status, "evidence": c.evidence,
    } for c in candidates]}


class ApproveCandidatesIn(BaseModel):
    candidate_ids: list[str]


@router.post("/suppliers/discovery/approve", summary="Buyer approves discovered candidates (gate before contact)")
async def approve_discovered(payload: ApproveCandidatesIn, ctx: Context = Depends(require("supplier:approve"))):
    suppliers = await approve_candidates(ctx.session, ctx.tenant, payload.candidate_ids, created_by=ctx.user_id)
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="discovery.approved", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="supplier", after={"count": len(suppliers)}, ip=ctx.ip)
    await ctx.session.commit()
    return {"created": [{"id": s.id, "name": s.name} for s in suppliers]}


@router.post("/suppliers/discovery/reject", summary="Reject discovered candidates")
async def reject_discovered(payload: ApproveCandidatesIn, ctx: Context = Depends(require("supplier:approve"))):
    count = await reject_candidates(ctx.session, ctx.tenant_id, payload.candidate_ids)
    await ctx.session.commit()
    return {"rejected": count}
