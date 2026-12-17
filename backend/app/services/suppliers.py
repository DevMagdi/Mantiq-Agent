"""Supplier master data: CRUD helpers, import, scoring, dedup and sanctions screening."""
from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.base import SupplierCandidateData
from app.core.config import settings
from app.db.models.entities import (
    Supplier,
    SupplierCertification,
    SupplierContact,
    SupplierFlag,
    SupplierRatingHistory,
    Tenant,
)
from app.services.crypto import decrypt_text, encrypt_text
from app.services.taxonomy import tokens

log = logging.getLogger("procureai.suppliers")

#: The three answers screening can give. `clear` means a configured list was consulted and the
#: supplier is not on it; `flagged` means it matched; `not_configured` means no list is loaded, so
#: nobody has screened this supplier. The third is the honest answer and it is the default.
SANCTIONS_CLEAR = "clear"
SANCTIONS_FLAGGED = "flagged"
SANCTIONS_NOT_CONFIGURED = "not_configured"

WEIGHTS = {"price": 0.30, "lead_time": 0.25, "quality": 0.25, "responsiveness": 0.20}


def normalize_domain(url_or_domain: str) -> str:
    if not url_or_domain:
        return ""
    value = re.sub(r"^https?://", "", url_or_domain.strip().lower())
    value = value.split("/")[0]
    return re.sub(r"^www\.", "", value)


def normalize_phone(phone: str) -> str:
    return re.sub(r"\D", "", phone or "")[-9:]


async def find_duplicates(session: AsyncSession, tenant_id: str, candidate: SupplierCandidateData,
                          existing: list[Supplier]) -> tuple[str, str | None]:
    """Return (dedup_status, matched_supplier_id) using domain/phone/VAT + name trigrams."""
    from app.services.taxonomy import jaccard, trigrams

    domain = normalize_domain(candidate.domain or candidate.website)
    phone = normalize_phone(candidate.phone)
    name_tokens = tokens(candidate.name)
    for supplier in existing:
        if domain and supplier.domain and normalize_domain(supplier.domain) == domain:
            return "duplicate", supplier.id
        if phone and supplier.notes and phone in normalize_phone(supplier.notes):
            return "duplicate", supplier.id
        similarity = jaccard(name_tokens, tokens(supplier.name))
        if similarity >= 0.75 or jaccard(trigrams(candidate.name), trigrams(supplier.name)) >= 0.7:
            return "likely_duplicate", supplier.id
    return "novel", None


def sanctions_list() -> list[dict]:
    """The entries of the configured screening list, or an empty list when none is loaded.

    A missing or unreadable list is logged once per call and treated as "not configured": it must
    never turn into a pass. That is the whole point of this function existing - the previous version
    matched against three hardcoded names and answered `clear` for every other company in the world.
    """
    path = (getattr(settings, "sanctions_list_file", "") or "").strip()
    if not path:
        return []
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        log.error("SANCTIONS_LIST_FILE=%s could not be read (%s); screening is not configured",
                  path, exc)
        return []
    entries = data.get("entries", []) if isinstance(data, dict) else data
    if not isinstance(entries, list):
        log.error("SANCTIONS_LIST_FILE=%s is not a list of entries; screening is not configured", path)
        return []
    return [entry for entry in entries if isinstance(entry, dict) and entry.get("name")]


def screening_configured() -> bool:
    return bool(sanctions_list())


def screen_sanctions(name: str, country: str = "") -> tuple[str, list[dict]]:
    """Fuzzy match against the configured list: (status, hits).

    No list configured means `not_configured` with no hits - not `clear`. Reporting clear from a
    sample that holds three names gave a buyer false assurance about every other supplier, which is
    worse than having no screening at all, and it is what the supplier screen and the policy engine
    both read.
    """
    entries = sanctions_list()
    if not entries:
        return SANCTIONS_NOT_CONFIGURED, []
    name_tokens = tokens(name)
    hits: list[dict] = []
    for entry in entries:
        entry_tokens = tokens(entry["name"])
        if not entry_tokens:
            continue
        overlap = len(name_tokens & entry_tokens) / len(name_tokens | entry_tokens)
        entry_country = (entry.get("country") or "").upper()
        country_match = bool(country) and country.upper() == entry_country
        if overlap >= 0.6 or (country_match and overlap >= 0.34):
            hits.append({"name": entry["name"], "program": entry.get("program", ""),
                         "country": entry_country, "similarity": round(overlap, 3)})
    return (SANCTIONS_FLAGGED if hits else SANCTIONS_CLEAR), hits


async def upsert_contact(session: AsyncSession, tenant: Tenant, supplier: Supplier, *, name: str,
                         email: str, phone: str, language: str = "ar", is_primary: bool = True,
                         whatsapp: bool = False) -> SupplierContact:
    email_enc, key_id = await encrypt_text(session, tenant, email)
    phone_enc, _ = await encrypt_text(session, tenant, phone)
    contact = SupplierContact(
        tenant_id=tenant.id, supplier_id=supplier.id, name=name, email=email_enc, phone=phone_enc,
        key_id=key_id, language=language, is_primary=is_primary, whatsapp_opt_in=whatsapp,
        email_opt_in=bool(email),
    )
    session.add(contact)
    await session.flush()
    return contact


async def contact_pii(session: AsyncSession, tenant: Tenant, contact: SupplierContact) -> tuple[str, str]:
    email = await decrypt_text(session, tenant, contact.email, contact.key_id)
    phone = await decrypt_text(session, tenant, contact.phone, contact.key_id)
    return email, phone


async def primary_contact(session: AsyncSession, tenant: Tenant, supplier_id: str) -> SupplierContact | None:
    return (await session.execute(
        select(SupplierContact).where(SupplierContact.tenant_id == tenant.id,
                                     SupplierContact.supplier_id == supplier_id)
        .order_by(SupplierContact.is_primary.desc(), SupplierContact.created_at.asc()).limit(1)
    )).scalar_one_or_none()


async def create_supplier(session: AsyncSession, tenant: Tenant, *, name: str, name_ar: str = "",
                          country: str = "EG", city: str = "", city_ar: str = "", website: str = "",
                          source_url: str = "", address: str = "", legal_name: str = "",
                          categories: list[str] | None = None, email: str = "", phone: str = "",
                          language: str = "ar", status: str = "approved", confidence: float = 1.0,
                          vat_id: str | None = None, commercial_registry_no: str | None = None,
                          commercial_registry_office: str | None = None,
                          commercial_registry_office_ar: str | None = None,
                          governate: str = "", building_number: str = "", postal_code: str = "",
                          notes: str = "", flags: list | None = None,
                          created_by: str | None = None) -> Supplier:
    supplier = Supplier(
        tenant_id=tenant.id, name=name, name_ar=name_ar, legal_name=legal_name, country=country,
        city=city, city_ar=city_ar or None, website=website, address=address,
        governate=governate, building_number=building_number, postal_code=postal_code,
        domain=normalize_domain(website), categories=categories or [], source_url=source_url,
        status=status, confidence=Decimal(str(confidence)), languages=[language],
        vat_id=vat_id, commercial_registry_no=commercial_registry_no,
        commercial_registry_office=commercial_registry_office,
        commercial_registry_office_ar=commercial_registry_office_ar,
        notes=notes, flags=flags or [], created_by=created_by,
    )
    sanctions_status, hits = screen_sanctions(name, country)
    supplier.sanctions_status = sanctions_status
    # A check that never happened is not a check that passed: the timestamp only moves when a list
    # was actually consulted.
    supplier.sanctions_checked_at = (datetime.now(UTC)
                                    if sanctions_status != SANCTIONS_NOT_CONFIGURED else None)
    if hits:
        supplier.flags = [{"type": "sanctions", "hits": hits}]
        supplier.status = "blacklisted" if status != "discovered" else status
        supplier.notes = f"Sanctions screening hit: {hits[0]['program']} ({hits[0]['similarity']})."
    session.add(supplier)
    await session.flush()
    if email or phone:
        await upsert_contact(session, tenant, supplier, name="Primary contact", email=email, phone=phone,
                             language=language, whatsapp=bool(phone))
    from app.services.embeddings import index_supplier

    await index_supplier(session, supplier)
    return supplier


async def add_flag(session: AsyncSession, tenant: Tenant, supplier: Supplier, flag: str, reason: str,
                   created_by: str | None = None) -> SupplierFlag:
    row = SupplierFlag(tenant_id=tenant.id, supplier_id=supplier.id, flag=flag, reason=reason,
                       created_by=created_by)
    session.add(row)
    if flag == "blacklisted":
        supplier.status = "blacklisted"
    elif flag == "preferred":
        supplier.status = "preferred"
    flags = list(supplier.flags or [])
    flags.append({"type": flag, "reason": reason, "at": datetime.now(UTC).isoformat()})
    supplier.flags = flags
    await session.flush()
    return row


def recompute_score(supplier: Supplier) -> Decimal:
    score = (
        Decimal(str(supplier.rating_price or 0)) * Decimal(str(WEIGHTS["price"]))
        + Decimal(str(supplier.rating_lead_time or 0)) * Decimal(str(WEIGHTS["lead_time"]))
        + Decimal(str(supplier.rating_quality or 0)) * Decimal(str(WEIGHTS["quality"]))
        + Decimal(str(supplier.rating_responsiveness or 0)) * Decimal(str(WEIGHTS["responsiveness"]))
    )
    return score.quantize(Decimal("0.01"))


async def update_ratings(session: AsyncSession, tenant: Tenant, supplier: Supplier, *,
                         price: float | None = None, lead_time: float | None = None,
                         responsiveness: float | None = None,
                         source: str = "rfq_outcome") -> Supplier:
    """Blend the quote-stage signals (price, lead time, responsiveness) into the running ratings.

    Quality is deliberately not a parameter: it is measured from what actually arrived at receipt
    (``services/supplier_performance.py``), and a manual quality figure goes through the explicit,
    attributed override so the scorecard can say who set it and why. Passing it in here was how a
    rejected delivery could leave the score untouched.
    """
    if price is not None:
        supplier.rating_price = Decimal(str(round(price, 2)))
    if lead_time is not None:
        supplier.rating_lead_time = Decimal(str(round(lead_time, 2)))
    if responsiveness is not None:
        supplier.rating_responsiveness = Decimal(str(round(responsiveness, 2)))
    supplier.overall_score = recompute_score(supplier)
    session.add(SupplierRatingHistory(
        tenant_id=tenant.id, supplier_id=supplier.id, price=supplier.rating_price,
        lead_time=supplier.rating_lead_time, quality=supplier.rating_quality,
        responsiveness=supplier.rating_responsiveness, overall=supplier.overall_score, source=source,
    ))
    await session.flush()
    return supplier


async def rate_from_outcomes(session: AsyncSession, tenant: Tenant, supplier: Supplier,
                             *, responded: bool, lead_time_days: int | None, price_index: float | None) -> Supplier:
    """Blend new quote-stage outcome signals into the running ratings (exponential smoothing).

    Quality is not touched here: it belongs to the delivery, not the quote. It used to be passed
    straight through, which meant a supplier whose goods were rejected at inspection kept the same
    quality score for ever.
    """
    def blend(old: Decimal | None, new: float, alpha: float = 0.3) -> Decimal:
        old_f = float(old or 60)
        return Decimal(str(round(old_f * (1 - alpha) + new * alpha, 2)))

    responsiveness = 95.0 if responded else 35.0
    price_score = None
    if price_index is not None:
        price_score = max(0.0, min(100.0, 100 - (price_index - 1) * 100))
    lead_score = None
    if lead_time_days is not None:
        lead_score = max(0.0, min(100.0, 100 - max(0, lead_time_days - 14) * 1.5))
    return await update_ratings(
        session, tenant, supplier,
        price=price_score if price_score is not None else float(supplier.rating_price or 60),
        lead_time=lead_score if lead_time_days is not None else float(supplier.rating_lead_time or 60),
        responsiveness=float(blend(supplier.rating_responsiveness, responsiveness)),
        source="rfq_outcome",
    )


async def search_suppliers(session: AsyncSession, tenant_id: str, query: str = "", *,
                           category: str | None = None, country: str | None = None,
                           status: str | None = None, limit: int = 50, offset: int = 0) -> tuple[list[Supplier], int]:
    from sqlalchemy import String, cast

    filters = [Supplier.tenant_id == tenant_id, Supplier.deleted_at.is_(None)]
    # The caller's own conditions, kept apart from the query's lexical predicate: the semantic path
    # must honour country/status/category while *not* being restricted to keyword matches, which is
    # the whole reason it exists.
    scope: list = []
    if query:
        like = f"%{query.strip()}%"
        filters.append(or_(Supplier.name.ilike(like), Supplier.name_ar.ilike(like),
                           Supplier.city.ilike(like), cast(Supplier.categories, String).ilike(like)))
    if country:
        scope.append(Supplier.country == country)
    if status:
        scope.append(Supplier.status == status)
    if category:
        scope.append(cast(Supplier.categories, String).ilike(f"%{category}%"))
    filters.extend(scope)
    total = (await session.execute(select(func.count()).select_from(Supplier).where(*filters))).scalar_one()
    # Embeddings, when configured, re-rank the lexical hits. With the provider off this is the
    # original score-ordered page, unchanged.
    from app.services.embeddings import nearest, provider_configured, rerank

    if query and provider_configured():
        window = min(200, max(limit + offset, limit))
        rows = list((await session.execute(
            select(Supplier).where(*filters).order_by(Supplier.overall_score.desc(), Supplier.name.asc())
            .limit(window)
        )).scalars().all())
        if not rows:
            found = await nearest(session, tenant_id, query, limit=window, filters=tuple(scope))
            return found[offset:offset + limit], len(found)
        ranked = await rerank(query, rows)
        return ranked[offset:offset + limit], int(total)
    rows = (await session.execute(
        select(Supplier).where(*filters).order_by(Supplier.overall_score.desc(), Supplier.name.asc())
        .limit(limit).offset(offset)
    )).scalars().all()
    return list(rows), int(total)


async def supplier_brief(session: AsyncSession, tenant: Tenant, supplier: Supplier) -> dict:
    briefs = await supplier_briefs(session, tenant, [supplier])
    return briefs[supplier.id]


async def supplier_briefs(session: AsyncSession, tenant: Tenant,
                          suppliers: list[Supplier]) -> dict[str, dict]:
    """The list view of many suppliers in two queries instead of two per supplier.

    The supplier list used to fetch the primary contact and the certifications once per row; a
    25-row page therefore ran ~50 queries. Both lookups are now issued once for the whole page and
    the same row is picked per supplier (primary first, then oldest), so the payload is unchanged.
    """
    if not suppliers:
        return {}
    ids = [supplier.id for supplier in suppliers]
    contacts: dict[str, SupplierContact] = {}
    for contact in (await session.execute(
        select(SupplierContact).where(SupplierContact.tenant_id == tenant.id,
                                      SupplierContact.supplier_id.in_(ids))
        .order_by(SupplierContact.is_primary.desc(), SupplierContact.created_at.asc())
    )).scalars().all():
        contacts.setdefault(contact.supplier_id, contact)
    certs: dict[str, list[SupplierCertification]] = {}
    for cert in (await session.execute(
        select(SupplierCertification).where(SupplierCertification.supplier_id.in_(ids))
    )).scalars().all():
        certs.setdefault(cert.supplier_id, []).append(cert)

    briefs: dict[str, dict] = {}
    for supplier in suppliers:
        contact = contacts.get(supplier.id)
        email, phone = await contact_pii(session, tenant, contact) if contact else ("", "")
        briefs[supplier.id] = {
            "id": supplier.id,
            "name": supplier.name,
            "name_ar": supplier.name_ar,
            "country": supplier.country,
            "city": supplier.city,
            "city_ar": supplier.city_ar,
            "address": supplier.address,
            # What an Egyptian buyer checks before treating a quote as a quote: the tax registration
            # number and the commercial register number with its issuing office.
            "tax_registration_no": supplier.vat_id,
            "commercial_registry_no": supplier.commercial_registry_no,
            "commercial_registry_office": supplier.commercial_registry_office,
            "commercial_registry_office_ar": supplier.commercial_registry_office_ar,
            # Seeded suppliers carry a `demo_data` flag: invented firms with invented registration
            # numbers, and the screen has to say so somewhere a client can see it.
            "demo_data": any((flag or {}).get("type") == "demo_data" for flag in (supplier.flags or [])),
            "website": supplier.website,
            "status": supplier.status,
            "overall_score": float(supplier.overall_score or 0),
            "categories": supplier.categories or [],
            "contact": {
                "name": contact.name if contact else "",
                "email": email,
                "phone": phone,
                "language": contact.language if contact else "ar",
                "email_opt_in": contact.email_opt_in if contact else False,
                "whatsapp_opt_in": contact.whatsapp_opt_in if contact else False,
            },
            "sanctions_status": supplier.sanctions_status,
            "certifications": [
                {"code": c.code, "issuer": c.issuer, "expires_at": c.expires_at}
                for c in certs.get(supplier.id, [])
            ],
            "source_url": supplier.source_url,
            "confidence": float(supplier.confidence or 0),
        }
    return briefs
