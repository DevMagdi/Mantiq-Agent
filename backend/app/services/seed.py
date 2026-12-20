"""Realistic Egyptian-market demo data for one tenant (Section 14). Never runs in prod."""
from __future__ import annotations

import logging
import random
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.db.models.entities import (
    RFQ,
    Approval,
    ApprovalChain,
    BenchmarkPrice,
    Comment,
    GoodsReceipt,
    Offer,
    OfferLine,
    Plant,
    PriceHistory,
    RFQLine,
    RFQSupplier,
    Supplier,
    SupplierCertification,
    SupplierInvoice,
    Tenant,
    User,
)
from app.services import invoicing, receiving
from app.services.catalog_data import CATEGORIES, DEMO_DATA_NOTE, DEMO_PLANTS, DEMO_SUPPLIERS
from app.services.intake import answer_clarification, ask_clarifications, create_pr
from app.services.negotiation import upsert_policy
from app.services.offers import write_offer
from app.services.po import create_po_for_offer
from app.services.rfq import create_rfq_from_pr, dispatch_rfq
from app.services.suppliers import create_supplier

log = logging.getLogger("procureai.seed")
random.seed(11)

def _make_price_history(session: AsyncSession, tenant: Tenant, item_key: str, base_price: float,
                        supplier_id: str | None, months: int = 8) -> None:
    for month in range(months, 0, -1):
        drift = 1 + random.uniform(-0.035, 0.045)
        price = round(base_price * (1 + (months - month) * 0.004) * drift, 2)
        session.add(PriceHistory(
            tenant_id=tenant.id, item_key=item_key, supplier_id=supplier_id,
            unit_price=Decimal(str(price)), currency="EGP", unit_price_base=Decimal(str(price)),
            observed_at=datetime.now(UTC) - timedelta(days=month * 30),
        ))
    for period in ["last_month", "last_quarter"]:
        session.add(BenchmarkPrice(
            tenant_id=tenant.id, item_key=item_key, period=period,
            p25=Decimal(str(round(base_price * 0.94, 2))), p50=Decimal(str(round(base_price, 2))),
            p75=Decimal(str(round(base_price * 1.07, 2))), currency="EGP", sample_size=12,
        ))



def _warehouse_name(tenant: Tenant, english: str, arabic: str) -> str:
    """The demo warehouse in the tenant's own language.

    A goods receipt stores the warehouse as free text a clerk typed, and the document prints it as typed -
    there is no bilingual warehouse record to resolve, so translating it would mean guessing. What this
    does instead is seed the Arabic demo tenant with Arabic text, so the demo receipt an Arabic buyer opens
    is in Arabic, while a clerk typing English on an Arabic tenant still gets their own words back.
    """
    from app.services import documents

    return arabic if documents.is_rtl(tenant) else english


def _ago(days: int = 0, hours: int = 0) -> datetime:
    """A moment before the seed ran, for a story whose dates have to be in the past."""
    return datetime.now(UTC) - timedelta(days=days, hours=hours)


async def _backdate_rfq(session: AsyncSession, rfq: RFQ, *, created: datetime, sent: datetime,
                        replied: datetime, closed: datetime | None = None,
                        actor_id: str | None = None) -> None:
    """Write one RFQ's timeline as one story, in order.

    `dispatch_rfq` stamps the send at the moment the seed runs, while the events around it are
    backdated, so the seeded rows used to say an RFQ was sent now, answered before it was sent, and
    closed eleven days ago. A reviewer reading the rows - and a client reading the stage history -
    sees the inversion. Everything that carries a time on this RFQ is therefore set here, together,
    from the same three or four moments:

        created  <=  sent  <=  replied  <=  closed

    The offers are stamped just after the reply they came from, and the invitations carry the send
    they were actually sent at and the reply they actually got.
    """
    if not (created <= sent <= replied and (closed is None or replied <= closed)):
        raise ValueError("seed timeline out of order")
    actor = actor_id or "system"
    rfq.created_at = created
    rfq.sent_at = sent
    rfq.closed_at = closed
    rfq.updated_at = closed or replied
    stages = [
        {"stage": "draft", "at": created.isoformat(), "actor": actor},
        {"stage": "sent", "at": sent.isoformat(), "actor": actor},
        {"stage": "replied", "at": replied.isoformat(), "actor": "system"},
    ]
    if closed is not None:
        stages.append({"stage": "closed", "at": closed.isoformat(), "actor": actor})
    rfq.stage_history = stages
    rfq.status = "closed" if closed is not None else "replied"

    answered = replied + timedelta(minutes=7)
    for invitation in (await session.execute(
        select(RFQSupplier).where(RFQSupplier.rfq_id == rfq.id)
    )).scalars().all():
        invitation.sent_at = sent
        if invitation.status == "responded":
            invitation.responded_at = replied
    offers = list((await session.execute(
        select(Offer).where(Offer.rfq_id == rfq.id)
    )).scalars().all())
    for offer in offers:
        offer.created_at = answered
        offer.updated_at = answered
        for line in (await session.execute(
            select(OfferLine).where(OfferLine.offer_id == offer.id)
        )).scalars().all():
            line.created_at = answered
    await session.flush()


async def _seed_delivery(session: AsyncSession, tenant: Tenant, po, users: dict[str, User]) -> None:
    """Walk the demo PO through one short delivery, an invoice and a partial payment.

    The story a demo user sees: half the steel arrived first, was confirmed by the requester and
    invoiced; a partial payment settled 40% of that invoice; the balance then arrived and the PO
    is waiting to be closed.
    """
    lines = receiving.po_lines(po)
    await receiving.mark_in_transit(session, tenant, po, actor_id=users["buyer"].id,
                                    carrier="Nile Logistics", expected_at=datetime.now(UTC) + timedelta(days=3))
    first = [{"line_no": row["line_no"],
              "received_qty": str(row["quantity"] * Decimal("0.6") if index == 0 else row["quantity"]),
              "accepted_qty": str(row["quantity"] * Decimal("0.6") if index == 0 else row["quantity"]),
              "condition": "ok"}
             for index, row in enumerate(lines)]
    receipt = await receiving.create_receipt(
        session, tenant, po, lines=first, received_by=users["buyer"].id,
        delivery_note_ref="DN-88421", carrier="Nile Logistics", warehouse=_warehouse_name(tenant, "Alexandria central stores", "مخازن الإسكندرية المركزية"),
        notes="First delivery; steel arrived in two trucks.",
        received_at=datetime.now(UTC) - timedelta(days=4),
    )
    receipt_row = await session.get(GoodsReceipt, receipt["receipt_id"])
    await receiving.confirm_receipt(session, tenant, receipt_row, confirmed_by=users["requester"].id,
                                    checks={"quantity_ok": True, "quality_ok": True, "spec_ok": True},
                                    comment="Rebar and film match the specification.",
                                    decision="confirm")
    invoice_line_rows = []
    for index, row in enumerate(lines):
        quantity = Decimal(row["quantity"]) * Decimal("0.6") if index == 0 else Decimal(row["quantity"])
        invoice_line_rows.append({"line_no": row["line_no"], "description": row["description"],
                                  "uom": row["uom"], "quantity": str(quantity),
                                  "unit_price": str(row["unit_price"])})
    invoice = await invoicing.create_invoice(
        session, tenant, po, number=f"INV-{po.code.split('-')[-1]}", lines=invoice_line_rows,
        received_by=users["finance_approver"].id, currency=po.currency, tax_amount="0",
        invoice_date=datetime.now(UTC) - timedelta(days=3), due_date=datetime.now(UTC) + timedelta(days=27),
        notes="Delivered quantity only; balance to be invoiced on the second delivery.",
    )
    invoice_row = await session.get(SupplierInvoice, invoice["invoice_id"])
    await invoicing.approve_invoice(session, tenant, invoice_row, approved_by=users["finance_approver"].id,
                                    comment="Matched against the confirmed receipt.")
    await invoicing.record_payment(session, tenant, invoice_row, amount=str(invoice_row.total * Decimal("0.4")),
                                   method="bank_transfer", reference="CIB-TRF-90211",
                                   actor_id=users["finance_approver"].id, note="First instalment")
    remaining = [{"line_no": row["line_no"], "received_qty": str(Decimal(row["quantity"]) * Decimal("0.4")),
                  "accepted_qty": str(Decimal(row["quantity"]) * Decimal("0.4"))}
                 for index, row in enumerate(lines) if index == 0]
    second = await receiving.create_receipt(session, tenant, po, lines=remaining,
                                            received_by=users["buyer"].id,
                                            delivery_note_ref="DN-88510", carrier="Nile Logistics",
                                            warehouse=_warehouse_name(tenant, "Alexandria central stores", "مخازن الإسكندرية المركزية"),
                                            received_at=datetime.now(UTC) - timedelta(days=1))
    second_row = await session.get(GoodsReceipt, second["receipt_id"])
    await receiving.confirm_receipt(session, tenant, second_row, confirmed_by=users["requester"].id,
                                    checks={"quantity_ok": True, "quality_ok": True, "spec_ok": True},
                                    comment="Balance of the steel received; weights verified.",
                                    decision="confirm")
    await session.flush()

async def seed_demo_tenant(
    session: AsyncSession, slug: str = "nile", *, demo_password: str = "Demo!Pilot2026"
) -> dict:
    """Seed reference data and the demo dataset for one tenant (used by the CLI and startup)."""
    from app.services.bootstrap import ensure_tenant, seed_reference_data

    await seed_reference_data(session)
    tenant = (await session.execute(select(Tenant).where(Tenant.slug == slug))).scalar_one_or_none()
    if tenant is None:
        tenant = await ensure_tenant(session, name="Nile Manufacturing Group", slug=slug)
    return await seed_demo(session, tenant, demo_password=demo_password)


async def seed_demo(session: AsyncSession, tenant: Tenant, *, demo_password: str = "Demo!Pilot2026") -> dict:
    from app.db.session import bind_tenant

    # Every row below belongs to this tenant, and under row-level security a session with no tenant
    # bound can neither read nor write them.
    await bind_tenant(session, tenant.id)
    if (tenant.settings or {}).get("demo_seeded"):
        return {"skipped": True, "reason": "demo data already seeded"}
    if func is None:  # pragma: no cover
        raise RuntimeError

    plants = []
    for plant_def in DEMO_PLANTS:
        plant = Plant(tenant_id=tenant.id, **plant_def)
        session.add(plant)
        plants.append(plant)
    await session.flush()

    users = {}
    # The demo addresses belong to the tenant they were seeded into, not to one hardcoded domain: two
    # seeded tenants that both hand out manager@nile.example.com make sign-in ambiguous about which
    # tenant a person lands in. Deriving the domain from the slug keeps nile's addresses exactly as
    # they were and gives every other tenant its own.
    domain = f"{tenant.slug}.example.com"
    # One account per role. The two addresses that used to hold a role of their own keep working and
    # now land in the merged role: `requester@` signs in as the buyer / requester, `auditor@` as the
    # controller, so an old link or a saved password is never a dead end.
    for mailbox, name, name_ar, role in [
        ("manager", "Hala Mansour", "هالة منصور", "procurement_manager"),
        # A second procurement manager, on purpose: the product refuses to let the person who raised
        # or buys a request approve its award (segregation of duties). With one manager in the seed, a
        # fresh demo dead-ends at the award step for anyone who tries it - the buyer cannot approve
        # their own award, and there is nobody else. Two people with the same role make the demo show
        # the rule working instead of hitting a wall.
        ("manager2", "Karim Adel", "كريم عادل", "procurement_manager"),
        ("buyer", "Omar Khaled", "عمر خالد", "buyer"),
        ("requester", "Mariam Adel", "مريم عادل", "buyer"),
        ("finance", "Tarek Nabil", "طارق نبيل", "finance_approver"),
        ("storekeeper", "Youssef Samir", "يوسف سمير", "warehouse"),
        ("controller", "Nour El-Sayed", "نور السيد", "controller"),
        ("auditor", "Rania Fouad", "رانيا فؤاد", "controller"),
    ]:
        email = f"{mailbox}@{domain}"
        user = (await session.execute(
            select(User).where(User.tenant_id == tenant.id, User.email == email)
        )).scalar_one_or_none()
        if not user:
            user = User(tenant_id=tenant.id, email=email, hashed_password=hash_password(demo_password),
                        full_name=name, full_name_ar=name_ar, roles=[role], primary_role=role,
                        must_change_password=False, job_title=role.replace("_", " ").title(),
                        locale="ar")
            session.add(user)
        # Two keys per account: the role (what the demo data asks for) and the mailbox (the address
        # that used to hold a role of its own and now lands in the merged one).
        users.setdefault(role, user)
        users.setdefault(mailbox, user)
    await session.flush()

    # The master data a client recognises: firms named the way this market names them, a governorate
    # and an industrial zone, the phone prefix that zone uses, and the two registration numbers a
    # buyer checks on a quote's letterhead. Every one of them is invented and says so (`DEMO_DATA_NOTE`).
    suppliers: list[Supplier] = []
    for _index, definition in enumerate(DEMO_SUPPLIERS):
        supplier = await create_supplier(
            session, tenant, name=definition["name"], name_ar=definition["name_ar"],
            legal_name=definition.get("legal_name", ""),
            country=definition["country"], city=definition["city"],
            city_ar=definition.get("city_ar", ""), address=definition.get("address", ""),
            website=definition["website"], email=definition["email"], phone=definition["phone"],
            language=definition.get("language", "ar"), categories=[definition["category"]],
            vat_id=definition.get("vat_id"),
            commercial_registry_no=definition.get("commercial_registry_no"),
            commercial_registry_office=definition.get("governorate"),
            commercial_registry_office_ar=definition.get("governorate_ar"),
            notes=DEMO_DATA_NOTE,
            flags=[{"type": "demo_data",
                    "reason": "seeded demo dataset: invented firm, tax registration and commercial register",
                    "at": datetime.now(UTC).isoformat()}],
            confidence=0.95, created_by=users["buyer"].id,
        )
        # Demo channel preferences: the market default is WhatsApp, recorded *without* consent so
        # resolution falls back to email until someone records an opt-in. That is the honest state.
        supplier.preferred_channel = "whatsapp" if _index % 3 != 2 else "email"
        supplier.secondary_channels = ["email"] if supplier.preferred_channel == "whatsapp" else ["whatsapp"]
        supplier.preferred_language = definition.get("language", "ar")
        score = definition.get("score", 75)
        supplier.rating_price = Decimal(str(score - 4))
        supplier.rating_lead_time = Decimal(str(min(100, score + 3)))
        supplier.rating_quality = Decimal(str(score))
        supplier.rating_responsiveness = Decimal(str(min(100, score + 5)))
        supplier.overall_score = Decimal(str(score))
        session.add(SupplierCertification(tenant_id=tenant.id, supplier_id=supplier.id, code="ISO 9001",
                                          issuer="TÜV", expires_at=datetime.now(UTC) + timedelta(days=400)))
        suppliers.append(supplier)
    await session.flush()

    # Eight months of observed prices per item, in the market's own numbers: rebar around 40,000 EGP a
    # tonne and stretch film around 650 a roll in this quarter, not a round 21,000 from an older sheet.
    for item_key, base_price in [
        ("حديد تسليح 12 مم B420D أطوال — درفلة محلية", 40100),
        ("استرتش فيلم 500 مم 23 ميكرون — رول 15 كجم", 655),
        ("زيت تروس EP 80W-90 — تعبئة 20 لتر", 245),
        ("رولمان بلي SKF 6205-2RS — أصلي", 455),
        ("قاطع كهربائي MCB 32A — شنايدر", 780),
    ]:
        _make_price_history(session, tenant, item_key, base_price,
                            suppliers[random.randrange(len(suppliers))].id)

    # ------------------------------------------------ historical RFQ 1 (closed + PO)
    pr1 = await create_pr(session, tenant, lines=[
        {"description": "حديد تسليح 12 مم B420D أطوال — درفلة محلية", "quantity": "500", "uom": "t",
         "target_price": "41000", "taxonomy_code": "30102400", "category_code": "STEEL"},
        {"description": "استرتش فيلم 500 مم 23 ميكرون — رول 15 كجم", "quantity": "200", "uom": "roll",
         "target_price": "650", "taxonomy_code": "24112000", "category_code": "PACKAGING"},
    ], title="احتياج الربع الثالث — حديد تسليح واسترتش", source="excel", plant_code=plants[1].code,
        requested_by=users["requester"].id, currency="EGP")
    steel_suppliers = [s for s in suppliers if "STEEL" in (s.categories or [])][:3]
    rfq1 = await create_rfq_from_pr(session, tenant, pr1, supplier_ids=[s.id for s in steel_suppliers],
                                    buyer_id=users["buyer"].id, deadline_days=7, mode="semi_auto")
    await dispatch_rfq(session, tenant, rfq1, actor_id=users["buyer"].id)
    rfq_lines1 = list((await session.execute(select(RFQLine).where(RFQLine.rfq_id == rfq1.id))).scalars().all())
    quotes1 = [
        {"30102400": Decimal("40180"), "24112000": Decimal("655"), "lead_time_days": 14,
         "payment_terms": "Net 30"},
        {"30102400": Decimal("39850"), "24112000": Decimal("668"), "lead_time_days": 21,
         "payment_terms": "Net 45"},
        {"30102400": Decimal("40420"), "24112000": Decimal("640"), "lead_time_days": 12,
         "payment_terms": "Net 30"},
    ]
    offers1 = []
    for index, supplier in enumerate(steel_suppliers):
        quote = quotes1[index]
        offer = await write_offer(
            session, tenant, rfq=rfq1, supplier=supplier,
            lines=[{"rfq_line_id": line.id, "description": line.description, "quantity": line.quantity,
                    "uom": line.uom, "unit_price": quote[line.taxonomy_code]}
                   for line in rfq_lines1],
            currency="EGP", incoterm="DAP", payment_terms=quote["payment_terms"],
            lead_time_days=quote["lead_time_days"],
            validity_date=datetime.now(UTC) + timedelta(days=21), moq=None,
            status="verified", confidence=Decimal("0.96"), is_low_confidence=False,
            created_by=users["buyer"].id,
        )
        offers1.append(offer)
    await session.flush()
    best = min(offers1, key=lambda o: o.subtotal)
    best.status = "selected"
    chain = (await session.execute(
        select(ApprovalChain).where(ApprovalChain.tenant_id == tenant.id)
    )).scalars().first()
    first_decision = _ago(days=12, hours=3)
    second_decision = _ago(days=11, hours=2)
    session.add(Approval(tenant_id=tenant.id, rfq_id=rfq1.id, offer_id=best.id,
                         chain_id=chain.id if chain else None, step_no=1,
                         approver_role="procurement_manager", approver_id=users["procurement_manager"].id,
                         status="approved", amount=best.subtotal, currency="EGP", decision="approve",
                         comment="Approved per budget", decided_at=first_decision,
                         created_at=first_decision - timedelta(hours=5)))
    finance_approval = Approval(tenant_id=tenant.id, rfq_id=rfq1.id, offer_id=best.id,
                         chain_id=chain.id if chain else None, step_no=2,
                         approver_role="finance_approver", approver_id=users["finance_approver"].id,
                         status="approved", amount=best.subtotal, currency="EGP", decision="approve",
                         comment="Cash flow confirmed", decided_at=second_decision,
                         created_at=second_decision - timedelta(hours=4))
    session.add(finance_approval)
    await session.flush()
    po1 = await create_po_for_offer(session, tenant, rfq1, best, created_by=users["buyer"].id,
                                    award_approval=finance_approval)
    # The order is issued because the approval was given, so it is stamped after that decision and
    # not at the moment the seed happened to run.
    po1.created_at = second_decision + timedelta(hours=1)
    po1.issued_at = po1.created_at
    po1.promised_at = (po1.created_at + timedelta(days=int(best.lead_time_days))
                       if best.lead_time_days else None)
    comment1 = Comment(tenant_id=tenant.id, rfq_id=rfq1.id, author_id=users["buyer"].id,
                       author_name="Omar Khaled",
                       body="Approved and PO issued to the lowest TCO offer.", mentions=[])
    session.add(comment1)
    await _seed_delivery(session, tenant, po1, users)
    await _backdate_rfq(session, rfq1, created=_ago(days=22), sent=_ago(days=21),
                        replied=_ago(days=18), closed=_ago(days=11),
                        actor_id=users["buyer"].id)
    comment1.created_at = _ago(days=11)

    # ------------------------------------------------ historical RFQ 2 (closed, lubricants)
    pr2 = await create_pr(session, tenant, lines=[
        {"description": "زيت تروس EP 80W-90 — تعبئة 20 لتر", "quantity": "800", "uom": "l",
         "target_price": "250", "taxonomy_code": "12180000", "category_code": "LUBRICANTS"},
    ], title="زيوت تروس لمصنع الإسكندرية", source="text", plant_code=plants[2].code,
        requested_by=users["requester"].id, currency="EGP")
    lube_suppliers = [s for s in suppliers if "LUBRICANTS" in (s.categories or [])][:2]
    rfq2 = await create_rfq_from_pr(session, tenant, pr2, supplier_ids=[s.id for s in lube_suppliers],
                                    buyer_id=users["procurement_manager"].id, deadline_days=6, mode="draft_only")
    await dispatch_rfq(session, tenant, rfq2, actor_id=users["procurement_manager"].id)
    line2 = (await session.execute(select(RFQLine).where(RFQLine.rfq_id == rfq2.id))).scalars().first()
    for index, supplier in enumerate(lube_suppliers):
        unit = Decimal("236") if index == 0 else Decimal("248")
        await write_offer(
            session, tenant, rfq=rfq2, supplier=supplier,
            lines=[{"rfq_line_id": line2.id, "description": line2.description,
                    "quantity": line2.quantity, "uom": line2.uom, "unit_price": unit}],
            currency="EGP", incoterm="DAP", payment_terms="Net 45", lead_time_days=10,
            validity_date=datetime.now(UTC) + timedelta(days=14), moq=None,
            status="verified", confidence=Decimal("0.94"), is_low_confidence=False,
            created_by=users["procurement_manager"].id,
        )
    # Closed without an award: both quotes came in above the Q4 budget for lubricants and nobody
    # bought. That is a real end to a competition, and it is the only honest reading of this RFQ - it
    # used to carry an offer marked "selected" with no approval and no purchase order behind it, and
    # `services/analytics.py:_award_offer` reads "selected" as an award, so the dashboard was
    # reporting savings on an order that was never placed. `selected` is written by
    # `services/approval.py:finalize_award` and nowhere else, and that function always issues a PO.
    rfq2.notes = "مغلق بدون ترسية: العروض أعلى من موازنة الربع الرابع للزيوت. | Closed without award: both quotes above the Q4 lubricants budget."
    await _backdate_rfq(session, rfq2, created=_ago(days=10), sent=_ago(days=9),
                        replied=_ago(days=8), closed=_ago(days=3),
                        actor_id=users["procurement_manager"].id)

    # ------------------------------------------------ open RFQ mid-negotiation
    pr3 = await create_pr(session, tenant, lines=[
        {"description": "حديد تسليح 16 مم B420D أطوال — درفلة محلية", "quantity": "300", "uom": "t",
         "target_price": "41500", "taxonomy_code": "30102400", "category_code": "STEEL"},
        {"description": "رولمان بلي SKF 6205-2RS — أصلي", "quantity": "120", "uom": "pcs",
         "target_price": "480", "taxonomy_code": "31171500", "category_code": "SPARE_PARTS"},
    ], title="تسليح 16 مم ورولمان — مصنع السادات (الربع الرابع)", source="excel", plant_code=plants[0].code,
        requested_by=users["requester"].id, currency="EGP")
    chosen = [s for s in suppliers if "STEEL" in (s.categories or [])][:2] + \
             [s for s in suppliers if "SPARE_PARTS" in (s.categories or [])][:1]
    rfq3 = await create_rfq_from_pr(session, tenant, pr3, supplier_ids=[s.id for s in chosen],
                                    buyer_id=users["buyer"].id, deadline_days=9, mode="semi_auto")
    await dispatch_rfq(session, tenant, rfq3, actor_id=users["buyer"].id)
    await upsert_policy(session, tenant, rfq=rfq3, supplier_id=None, target_price=Decimal("40500"),
                        walkaway_price=Decimal("42000"), max_rounds=3,
                        allowed_concessions=["volume", "payment_terms", "lead_time"],
                        tone="professional", mode="semi_auto", value_threshold=Decimal("500000"),
                        currency="EGP", notes="سوق الحديد نازل؛ خلّينا عند 40,500 أو أقل إن أمكن.",
                        created_by=users["procurement_manager"].id)
    # Offers behind the invitations. This RFQ used to be seeded with three invitations marked
    # "responded" and no offer behind any of them, so the comparison screen - the main flow of the
    # demo - opened empty and everything downstream of an award (recommendation, approval, PO) was
    # unreachable without a buyer hand-building data first. The quotes below are ordinary market
    # answers to the two lines: two steel houses quoting both lines, and the bearings house quoting
    # the line it actually sells.
    rfq_lines3 = list((await session.execute(
        select(RFQLine).where(RFQLine.rfq_id == rfq3.id).order_by(RFQLine.line_no)
    )).scalars().all())
    open_quotes: dict[str, dict] = {
        chosen[0].id: {"30102400": Decimal("40880"), "31171500": Decimal("470"),
                       "lead_time_days": 12, "payment_terms": "Net 30", "incoterm": "DAP",
                       "confidence": Decimal("0.96")},
        chosen[1].id: {"30102400": Decimal("40150"), "31171500": Decimal("492"),
                       "lead_time_days": 18, "payment_terms": "Net 45", "incoterm": "DAP",
                       "confidence": Decimal("0.94")},
        chosen[2].id: {"31171500": Decimal("431"),
                       "lead_time_days": 9, "payment_terms": "Net 30", "incoterm": "EXW",
                       "confidence": Decimal("0.91")},
    }
    for supplier in chosen:
        quote = open_quotes[supplier.id]
        await write_offer(
            session, tenant, rfq=rfq3, supplier=supplier,
            lines=[{"rfq_line_id": line.id, "description": line.description,
                    "quantity": line.quantity, "uom": line.uom, "unit_price": quote[line.taxonomy_code]}
                   for line in rfq_lines3 if line.taxonomy_code in quote],
            currency="EGP", incoterm=quote["incoterm"], payment_terms=quote["payment_terms"],
            lead_time_days=quote["lead_time_days"],
            validity_date=datetime.now(UTC) + timedelta(days=14), moq=None,
            status="verified", confidence=quote["confidence"], is_low_confidence=False,
            created_by=users["buyer"].id,
        )
    # The suppliers answered twenty hours ago; the RFQ went out three days ago. Both of those are
    # facts the screen shows, so they are written as facts rather than as "whenever the seed ran".
    await _backdate_rfq(session, rfq3, created=_ago(days=3, hours=2), sent=_ago(days=3),
                        replied=_ago(hours=20), actor_id=users["buyer"].id)

    # A requisition in the ready state. The New RFQ drawer's requisition picker offers only ready
    # ones, and the browser spec compares the picker's rendered options against that subset of the
    # payload - so without a ready requisition the comparison is satisfied by an empty control and
    # proves nothing. It goes through the same two steps a person does: raise the clarifications,
    # then waive them, which is what makes a requisition ready.
    pr_ready = await create_pr(session, tenant, lines=[
        {"description": "رولمان بلي SKF 6205 — أصلي", "quantity": "40", "uom": "pcs", "target_price": "470",
         "taxonomy_code": "31171504", "category_code": "BEARINGS"},
    ], title="إعادة تخزين رولمان — جاهز للطرح", source="text", plant_code=plants[0].code,
        requested_by=users["requester"].id, currency="EGP")
    for question in await ask_clarifications(session, tenant, pr_ready):
        await answer_clarification(session, tenant, question, answer=None, waived=True,
                                   user_id=users["requester"].id)
    await session.flush()

    # A decision waiting on someone. The approvals inbox is the screen a procurement manager
    # opens first, and it opened empty: every seeded approval had already been decided. The best
    # verified offer on the open RFQ goes forward on the two-step chain the tenant already carries,
    # one step for the manager and one for finance.
    offers3 = list((await session.execute(
        select(Offer).where(Offer.rfq_id == rfq3.id)
    )).scalars().all())
    if offers3:
        leader = min(offers3, key=lambda o: o.subtotal)
        # The chain on this RFQ is still open, so nothing has been awarded yet: an offer marked
        # 'selected' with no purchase order behind it reads as a winner the buyer never chose.
        submitted = _ago(hours=18)
        for step, role in ((1, "procurement_manager"), (2, "finance_approver")):
            # Only the step that is actually waiting is `pending`; the one behind it is `queued`
            # until the step before it is decided. Two pending steps on one award put the same
            # decision in two inboxes at once and let the second approver skip the first.
            session.add(Approval(tenant_id=tenant.id, rfq_id=rfq3.id, offer_id=leader.id,
                                 chain_id=chain.id if chain else None, step_no=step,
                                 approver_role=role, approver_id=users[role].id,
                                 status="pending" if step == 1 else "queued",
                                 amount=leader.subtotal, currency="EGP", created_at=submitted))
        await session.flush()

    tenant.settings = {**(tenant.settings or {}), "demo_seeded": True,
                       "demo_seeded_at": datetime.now(UTC).isoformat()}
    session.add(tenant)
    await session.flush()
    return {
        "suppliers": len(suppliers), "plants": len(plants), "users": len(users) + 1,
        "ready_requisition": pr_ready.code,
        "rfqs": [{"code": rfq1.code, "status": rfq1.status}, {"code": rfq2.code, "status": rfq2.status},
                 {"code": rfq3.code, "status": rfq3.status, "open_for_demo": True}],
        "demo_password": demo_password,
        "categories": [c["code"] for c in CATEGORIES],
        "note": "Demo credentials are for development only; change them before any shared deployment.",
    }
