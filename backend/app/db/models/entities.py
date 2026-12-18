"""SQLAlchemy 2 models for the full ProcureAI domain (SRS 7.1 + supporting tables)."""
from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import (
    AuditMixin,
    Base,
    JSONVariant,
    TenantMixin,
    TimestampMixin,
    UTCDateTime,
    UUIDMixin,
)

# Predicates of the partial unique indexes 0020 and 0021 create. They are repeated here because the
# ORM must describe the same index the migration built, partial predicate included.
OPEN_RFQ_PREDICATE = "status IN ('draft', 'sent', 'replied', 'negotiating') AND pr_id IS NOT NULL"
PAYMENT_REFERENCE_PREDICATE = "kind = 'payment' AND reference <> ''"


def money() -> Numeric:
    return Numeric(18, 4)


def qty() -> Numeric:
    return Numeric(18, 6)


# =====================================================================  tenancy & identity
class Tenant(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "tenant"
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    slug: Mapped[str] = mapped_column(String(80), unique=True, nullable=False)
    kind: Mapped[str] = mapped_column(String(20), default="customer")  # customer | platform
    plan_code: Mapped[str] = mapped_column(String(40), default="growth")
    status: Mapped[str] = mapped_column(String(20), default="active")
    locale: Mapped[str] = mapped_column(String(8), default="ar")
    timezone: Mapped[str] = mapped_column(String(64), default="Africa/Cairo")
    currency: Mapped[str] = mapped_column(String(3), default="EGP")
    data_region: Mapped[str] = mapped_column(String(32), default="me-central")
    #: Whether this tenant refuses a commitment that would take a budget past its cap. `""` means the
    #: tenant has not decided and inherits the deployment default (`BUDGET_ENFORCEMENT_ENABLED`); `"off"`
    #: records commitments and refuses nothing; `"enforce"` refuses with a reason. Resolved in one place
    #: (`services/budget.enforcement_state`), which also reports which layer decided.
    budget_enforcement: Mapped[str] = mapped_column(String(16), default="")
    settings: Mapped[dict] = mapped_column(JSONVariant, default=dict)


class User(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "app_user"
    __table_args__ = (UniqueConstraint("tenant_id", "email", name="uq_user_tenant_email"),)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    email: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    hashed_password: Mapped[str] = mapped_column(String(255), default="")
    full_name: Mapped[str] = mapped_column(String(160), default="")
    full_name_ar: Mapped[str] = mapped_column(String(160), default="")
    job_title: Mapped[str] = mapped_column(String(120), default="")
    primary_role: Mapped[str] = mapped_column(String(40), default="requester")
    roles: Mapped[list] = mapped_column(JSONVariant, default=list)
    is_superadmin: Mapped[bool] = mapped_column(Boolean, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=False)
    mfa_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    # 80 characters once wrapped: 12-byte nonce + AES-GCM ciphertext of the 32-byte secret, base64url.
    # varchar(64) held the bare Base32 secret; see migration 0032.
    totp_secret: Mapped[str] = mapped_column(String(128), default="")
    backup_codes: Mapped[list] = mapped_column(JSONVariant, default=list)
    locale: Mapped[str] = mapped_column(String(8), default="ar")
    preferred_currency: Mapped[str] = mapped_column(String(3), default="EGP")
    phone: Mapped[str] = mapped_column(String(40), default="")
    last_login_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    failed_logins: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(UTCDateTime)
    notification_prefs: Mapped[dict] = mapped_column(JSONVariant, default=dict)
    plant_id: Mapped[str | None] = mapped_column(String(36))


class Role(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "role"
    code: Mapped[str] = mapped_column(String(40), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(80))
    name_ar: Mapped[str] = mapped_column(String(80))
    description: Mapped[str] = mapped_column(String(255), default="")
    permissions: Mapped[list] = mapped_column(JSONVariant, default=list)
    is_system: Mapped[bool] = mapped_column(Boolean, default=True)


class RolePermission(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "role_permission"
    __table_args__ = (UniqueConstraint("role_code", "permission", name="uq_role_permission"),)
    role_code: Mapped[str] = mapped_column(String(40), index=True)
    permission: Mapped[str] = mapped_column(String(80))


class UserRoleAssignment(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "user_role_assignment"
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    role_code: Mapped[str] = mapped_column(String(40))


class RefreshSession(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "refresh_session"
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    jti: Mapped[str] = mapped_column(String(80), unique=True)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime)
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    user_agent: Mapped[str] = mapped_column(String(255), default="")
    ip: Mapped[str] = mapped_column(String(64), default="")


class ApiKey(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "api_key"
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    name: Mapped[str] = mapped_column(String(120))
    prefix: Mapped[str] = mapped_column(String(16), index=True)
    hashed_key: Mapped[str] = mapped_column(String(128))
    scopes: Mapped[list] = mapped_column(JSONVariant, default=list)
    created_by: Mapped[str | None] = mapped_column(String(36))
    last_used_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class ApprovalLimit(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "approval_limit"
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    role_code: Mapped[str] = mapped_column(String(40))
    category_code: Mapped[str | None] = mapped_column(String(60))
    max_amount: Mapped[Decimal] = mapped_column(money(), default=Decimal("0"))
    currency: Mapped[str] = mapped_column(String(3), default="EGP")


# =====================================================================  master data
class Plant(Base, UUIDMixin, AuditMixin, TenantMixin):
    __tablename__ = "plant"
    code: Mapped[str] = mapped_column(String(40))
    name: Mapped[str] = mapped_column(String(160))
    name_ar: Mapped[str] = mapped_column(String(160), default="")
    country: Mapped[str] = mapped_column(String(2), default="EG")
    city: Mapped[str] = mapped_column(String(80), default="")
    address: Mapped[str] = mapped_column(String(255), default="")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class TaxonomyNode(Base, UUIDMixin, TimestampMixin):
    """Global UNSPSC-based taxonomy (reference data, not tenant scoped)."""
    __tablename__ = "taxonomy_node"
    code: Mapped[str] = mapped_column(String(20), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    name_ar: Mapped[str] = mapped_column(String(200), default="")
    parent_code: Mapped[str | None] = mapped_column(String(20))
    level: Mapped[int] = mapped_column(Integer, default=1)
    keywords: Mapped[list] = mapped_column(JSONVariant, default=list)
    default_uom: Mapped[str] = mapped_column(String(16), default="pcs")


class Category(Base, UUIDMixin, AuditMixin, TenantMixin):
    __tablename__ = "category"
    code: Mapped[str] = mapped_column(String(60))
    name: Mapped[str] = mapped_column(String(120))
    name_ar: Mapped[str] = mapped_column(String(120), default="")
    taxonomy_code: Mapped[str | None] = mapped_column(String(20))
    default_weights: Mapped[dict] = mapped_column(JSONVariant, default=dict)


class Item(Base, UUIDMixin, AuditMixin, TenantMixin):
    __tablename__ = "item"
    sku: Mapped[str] = mapped_column(String(80))
    name: Mapped[str] = mapped_column(String(240))
    name_ar: Mapped[str] = mapped_column(String(240), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    category_code: Mapped[str | None] = mapped_column(String(60))
    taxonomy_code: Mapped[str | None] = mapped_column(String(20))
    uom: Mapped[str] = mapped_column(String(16), default="pcs")
    attributes: Mapped[dict] = mapped_column(JSONVariant, default=dict)
    embedding: Mapped[list | None] = mapped_column(JSONVariant)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class UnitConversion(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "unit_conversion"
    __table_args__ = (UniqueConstraint("from_unit", "to_unit", name="uq_unit_conversion"),)
    from_unit: Mapped[str] = mapped_column(String(16))
    to_unit: Mapped[str] = mapped_column(String(16))
    factor: Mapped[Decimal] = mapped_column(Numeric(24, 10))
    dimension: Mapped[str] = mapped_column(String(24), default="mass")


class Supplier(Base, UUIDMixin, AuditMixin, TenantMixin):
    __tablename__ = "supplier"
    name: Mapped[str] = mapped_column(String(240), index=True)
    name_ar: Mapped[str] = mapped_column(String(240), default="")
    legal_name: Mapped[str] = mapped_column(String(240), default="")
    country: Mapped[str] = mapped_column(String(2), default="EG")
    city: Mapped[str] = mapped_column(String(120), default="")
    # 0025 added the Arabic city; without it in the model the PO renderer's getattr(supplier, "city_ar")
    # always returned None and Arabic purchase orders printed the English city.
    city_ar: Mapped[str | None] = mapped_column(String(120))
    address: Mapped[str] = mapped_column(String(255), default="")
    # The ETA's receiver address takes the governorate, street, building number and city as separate
    # fields; a single free-text line cannot fill it. 0042 adds these beside `city` (regionCity) and
    # `address` (street).
    governate: Mapped[str] = mapped_column(String(120), default="")
    building_number: Mapped[str] = mapped_column(String(40), default="")
    postal_code: Mapped[str] = mapped_column(String(20), default="")
    website: Mapped[str] = mapped_column(String(255), default="")
    domain: Mapped[str | None] = mapped_column(String(160), index=True)
    #: The tax registration number. In Egypt this is nine digits and is the same number as the VAT
    #: registration, so it lives here rather than in a second column.
    vat_id: Mapped[str | None] = mapped_column(String(60))
    #: The commercial register number as printed on the register extract, and the governorate office
    #: that issued it. The number is unique only within its office, so the pair is the identifier -
    #: migration 0042 added these three columns for exactly that.
    commercial_registry_no: Mapped[str | None] = mapped_column(String(20))
    commercial_registry_office: Mapped[str | None] = mapped_column(String(80))
    commercial_registry_office_ar: Mapped[str | None] = mapped_column(String(80))
    status: Mapped[str] = mapped_column(String(24), default="approved")  # discovered|approved|preferred|blacklisted
    source_url: Mapped[str] = mapped_column(String(500), default="")
    confidence: Mapped[float] = mapped_column(Numeric(5, 4), default=1)
    languages: Mapped[list] = mapped_column(JSONVariant, default=list)
    categories: Mapped[list] = mapped_column(JSONVariant, default=list)
    rating_price: Mapped[float] = mapped_column(Numeric(5, 2), default=0)
    rating_lead_time: Mapped[float] = mapped_column(Numeric(5, 2), default=0)
    rating_quality: Mapped[float] = mapped_column(Numeric(5, 2), default=0)
    rating_responsiveness: Mapped[float] = mapped_column(Numeric(5, 2), default=0)
    overall_score: Mapped[float] = mapped_column(Numeric(5, 2), default=0)
    # Quality is measured from what actually arrived (services/supplier_performance.py). The derived
    # value and an explicit, attributed manual override are kept side by side rather than sharing one
    # column: a screen can then say which number is in force and who put it there, instead of showing
    # a field nobody can explain.
    rating_quality_derived: Mapped[float | None] = mapped_column(Numeric(5, 2))
    rating_quality_override: Mapped[float | None] = mapped_column(Numeric(5, 2))
    rating_quality_override_by: Mapped[str | None] = mapped_column(String(36))
    rating_quality_override_reason: Mapped[str] = mapped_column(Text, default="")
    rating_quality_override_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    # The rating that was in force when the override was set. Clearing an override has to restore it
    # from here: reading it back out of the rating history lets a later edit made *while the override
    # was in force* be mistaken for the pre-override value.
    rating_quality_before_override: Mapped[float | None] = mapped_column(Numeric(5, 2))
    performance_updated_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    # 0039_sanctions_not_configured: an install that never screened a supplier must not claim it did.
    sanctions_status: Mapped[str] = mapped_column(String(24), default="not_configured")
    sanctions_checked_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    notes: Mapped[str] = mapped_column(Text, default="")
    embedding: Mapped[list | None] = mapped_column(JSONVariant)
    flags: Mapped[list] = mapped_column(JSONVariant, default=list)
    # Self-service submissions from the supplier portal stay here until a buyer approves them.
    pending_profile: Mapped[dict] = mapped_column(JSONVariant, default=dict)
    # Channel preferences for the Egyptian / Saudi market: WhatsApp first, then voice, then email.
    preferred_channel: Mapped[str] = mapped_column(String(20), default="email")
    secondary_channels: Mapped[list] = mapped_column(JSONVariant, default=list)
    preferred_language: Mapped[str] = mapped_column(String(8), default="ar")


class SupplierContact(Base, UUIDMixin, AuditMixin, TenantMixin):
    __tablename__ = "supplier_contact"
    supplier_id: Mapped[str] = mapped_column(String(36), index=True)
    name: Mapped[str] = mapped_column(String(160), default="")
    role: Mapped[str] = mapped_column(String(80), default="")
    email: Mapped[str] = mapped_column(String(255), default="")  # envelope-encrypted at rest
    phone: Mapped[str] = mapped_column(String(64), default="")  # envelope-encrypted at rest
    key_id: Mapped[str] = mapped_column(String(40), default="")
    language: Mapped[str] = mapped_column(String(8), default="ar")
    is_primary: Mapped[bool] = mapped_column(Boolean, default=False)
    email_opt_in: Mapped[bool] = mapped_column(Boolean, default=True)
    whatsapp_opt_in: Mapped[bool] = mapped_column(Boolean, default=False)
    # Supplier-submitted contact changes await buyer approval (never applied directly).
    pending_update: Mapped[dict] = mapped_column(JSONVariant, default=dict)


class SupplierCertification(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "supplier_certification"
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    supplier_id: Mapped[str] = mapped_column(String(36), index=True)
    code: Mapped[str] = mapped_column(String(60))
    issuer: Mapped[str] = mapped_column(String(120), default="")
    issued_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    evidence_url: Mapped[str] = mapped_column(String(500), default="")


class SupplierFlag(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "supplier_flag"
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    supplier_id: Mapped[str] = mapped_column(String(36), index=True)
    flag: Mapped[str] = mapped_column(String(24))  # blacklisted|preferred|approved
    reason: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str | None] = mapped_column(String(36))


class SupplierPerformanceReview(Base, UUIDMixin, AuditMixin, TenantMixin):
    """One periodic assessment of a supplier over a stated period.

    Performance has to be judged over a period, not as a lifetime average that never forgets a bad
    year. The snapshot is stored with the review so the record still explains itself after the
    receipts and invoices it was computed from have moved on.
    """

    __tablename__ = "supplier_performance_review"
    __table_args__ = (UniqueConstraint("tenant_id", "supplier_id", "period_start", "period_end",
                                       name="uq_supplier_performance_review_period"),)
    supplier_id: Mapped[str] = mapped_column(String(36), index=True)
    period_start: Mapped[datetime] = mapped_column(UTCDateTime)
    period_end: Mapped[datetime] = mapped_column(UTCDateTime)
    # approved | watch | probation | suspended | no_change
    decision: Mapped[str] = mapped_column(String(24), default="no_change")
    score: Mapped[float | None] = mapped_column(Numeric(5, 2))
    metrics: Mapped[dict] = mapped_column(JSONVariant, default=dict)
    reviewer_id: Mapped[str | None] = mapped_column(String(36))
    reviewer_label: Mapped[str] = mapped_column(String(160), default="")
    notes: Mapped[str] = mapped_column(Text, default="")


class SupplierRatingHistory(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "supplier_rating_history"
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    supplier_id: Mapped[str] = mapped_column(String(36), index=True)
    price: Mapped[float] = mapped_column(Numeric(5, 2), default=0)
    lead_time: Mapped[float] = mapped_column(Numeric(5, 2), default=0)
    quality: Mapped[float] = mapped_column(Numeric(5, 2), default=0)
    responsiveness: Mapped[float] = mapped_column(Numeric(5, 2), default=0)
    overall: Mapped[float] = mapped_column(Numeric(5, 2), default=0)
    source: Mapped[str] = mapped_column(String(60), default="rfq_outcome")


# =====================================================================  requisition & RFQ
class PurchaseRequisition(Base, UUIDMixin, AuditMixin, TenantMixin):
    __tablename__ = "purchase_requisition"
    # 0020 enforces this in the database; declaring it here keeps autogenerate from proposing to drop it.
    __table_args__ = (Index("uq_purchase_requisition_tenant_code", "tenant_id", "code", unique=True),)
    code: Mapped[str] = mapped_column(String(40), index=True)
    title: Mapped[str] = mapped_column(String(240))
    source: Mapped[str] = mapped_column(String(24), default="manual")  # excel|text|voice|ocr|email|erp|manual
    # draft|clarifying|ready|in_procurement|rfq_created|cancelled
    status: Mapped[str] = mapped_column(String(24), default="draft")
    plant_id: Mapped[str | None] = mapped_column(String(36))
    requested_by: Mapped[str | None] = mapped_column(String(36))
    # Ownership: the requesting department owns the need, procurement owns the process. Routing a
    # requisition to a named buyer is a human act and is what moves it into procurement.
    department: Mapped[str] = mapped_column(String(120), default="")
    assigned_to: Mapped[str | None] = mapped_column(String(36), index=True)
    assigned_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    needed_by: Mapped[datetime | None] = mapped_column(UTCDateTime)
    currency: Mapped[str] = mapped_column(String(3), default="EGP")
    total_estimate: Mapped[Decimal] = mapped_column(money(), default=Decimal("0"))
    # The budget scope the need is charged to. Nullable: a tenant that does not run budgets, or a
    # requisition that has not been coded yet, keeps working exactly as before.
    cost_center_id: Mapped[str | None] = mapped_column(String(36), index=True)
    category_code: Mapped[str | None] = mapped_column(String(60), index=True)
    notes: Mapped[str] = mapped_column(Text, default="")
    raw_input: Mapped[str] = mapped_column(Text, default="")
    confidence: Mapped[float] = mapped_column(Numeric(5, 4), default=1)
    clarification_resolved: Mapped[bool] = mapped_column(Boolean, default=True)
    #: Buying against an agreement instead of running a competition. Set by the requester or the
    #: buyer; `price_agreement_line_id` records which agreed price the need was priced at, so the
    #: target price on the line stops being a number a human typed. Both nullable: a need that is
    #: not covered by a contract works exactly as it did before migration 0040.
    contract_id: Mapped[str | None] = mapped_column(String(36), index=True)
    price_agreement_line_id: Mapped[str | None] = mapped_column(String(36), index=True)


class PRLine(Base, UUIDMixin, AuditMixin, TenantMixin):
    __tablename__ = "pr_line"
    pr_id: Mapped[str] = mapped_column(String(36), index=True)
    line_no: Mapped[int] = mapped_column(Integer)
    description: Mapped[str] = mapped_column(String(400))
    description_ar: Mapped[str] = mapped_column(String(400), default="")
    quantity: Mapped[Decimal] = mapped_column(qty(), default=Decimal("1"))
    uom: Mapped[str] = mapped_column(String(16), default="pcs")
    taxonomy_code: Mapped[str | None] = mapped_column(String(20))
    category_code: Mapped[str | None] = mapped_column(String(60))
    target_price: Mapped[Decimal | None] = mapped_column(money())
    currency: Mapped[str] = mapped_column(String(3), default="EGP")
    needed_by: Mapped[datetime | None] = mapped_column(UTCDateTime)
    attributes: Mapped[dict] = mapped_column(JSONVariant, default=dict)
    normalization_confidence: Mapped[float] = mapped_column(Numeric(5, 4), default=1)
    quoted_text: Mapped[str] = mapped_column(Text, default="")


class RFQ(Base, UUIDMixin, AuditMixin, TenantMixin):
    __tablename__ = "rfq"
    __table_args__ = (
        Index("uq_rfq_tenant_code", "tenant_id", "code", unique=True),
        Index(
            "uq_rfq_one_open_per_pr", "tenant_id", "pr_id", unique=True,
            postgresql_where=text(OPEN_RFQ_PREDICATE), sqlite_where=text(OPEN_RFQ_PREDICATE),
        ),
    )
    code: Mapped[str] = mapped_column(String(40), index=True)
    title: Mapped[str] = mapped_column(String(240))
    pr_id: Mapped[str | None] = mapped_column(String(36), index=True)
    status: Mapped[str] = mapped_column(String(24), default="draft", index=True)
    currency: Mapped[str] = mapped_column(String(3), default="EGP")
    incoterm: Mapped[str] = mapped_column(String(12), default="DAP")
    payment_terms: Mapped[str] = mapped_column(String(120), default="Net 30")
    delivery_location: Mapped[str] = mapped_column(String(160), default="")
    deadline: Mapped[datetime | None] = mapped_column(UTCDateTime)
    validity_date: Mapped[datetime | None] = mapped_column(UTCDateTime)
    buyer_id: Mapped[str | None] = mapped_column(String(36))
    mode: Mapped[str] = mapped_column(String(20), default="draft_only")  # draft_only|semi_auto|auto
    template_id: Mapped[str | None] = mapped_column(String(36))
    scoring_weights: Mapped[dict] = mapped_column(JSONVariant, default=dict)
    sent_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    closed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    stage_history: Mapped[list] = mapped_column(JSONVariant, default=list)
    notes: Mapped[str] = mapped_column(Text, default="")
    #: The RFQ this one replaced. The replaced RFQ is cancelled, never deleted, so the audit trail keeps both.
    supersedes_id: Mapped[str | None] = mapped_column(String(36))


class RFQLine(Base, UUIDMixin, AuditMixin, TenantMixin):
    __tablename__ = "rfq_line"
    rfq_id: Mapped[str] = mapped_column(String(36), index=True)
    line_no: Mapped[int] = mapped_column(Integer)
    description: Mapped[str] = mapped_column(String(400))
    quantity: Mapped[Decimal] = mapped_column(qty(), default=Decimal("1"))
    uom: Mapped[str] = mapped_column(String(16), default="pcs")
    target_price: Mapped[Decimal | None] = mapped_column(money())
    taxonomy_code: Mapped[str | None] = mapped_column(String(20), index=True)
    specs: Mapped[dict] = mapped_column(JSONVariant, default=dict)
    pr_line_id: Mapped[str | None] = mapped_column(String(36))


class RFQSupplier(Base, UUIDMixin, AuditMixin, TenantMixin):
    __tablename__ = "rfq_supplier"
    __table_args__ = (UniqueConstraint("rfq_id", "supplier_id", name="uq_rfq_supplier"),)
    rfq_id: Mapped[str] = mapped_column(String(36), index=True)
    supplier_id: Mapped[str] = mapped_column(String(36), index=True)
    channel: Mapped[str] = mapped_column(String(20), default="email")
    status: Mapped[str] = mapped_column(String(24), default="invited")
    sent_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    reminder_count: Mapped[int] = mapped_column(Integer, default=0)
    last_reminder_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    token: Mapped[str] = mapped_column(String(120), default="", index=True)
    responded_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    # An RFQ may override the supplier's own preference; `channel_source` says which rule won.
    channel_override: Mapped[str | None] = mapped_column(String(20))
    channel_source: Mapped[str] = mapped_column(String(24), default="supplier_preference")
    # pending|sent|delivered|read|replied|bounced|no_response — derived from message events.
    comm_status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    delivered_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    read_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    reply_count: Mapped[int] = mapped_column(Integer, default=0)


class MessageTemplate(Base, UUIDMixin, AuditMixin, TenantMixin):
    __tablename__ = "message_template"
    code: Mapped[str] = mapped_column(String(80))
    channel: Mapped[str] = mapped_column(String(20), default="email")
    locale: Mapped[str] = mapped_column(String(8), default="ar")
    name: Mapped[str] = mapped_column(String(160), default="")
    subject: Mapped[str] = mapped_column(String(300), default="")
    body: Mapped[str] = mapped_column(Text, default="")
    whatsapp_template_name: Mapped[str] = mapped_column(String(120), default="")
    version: Mapped[int] = mapped_column(Integer, default=1)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    # invitation|reminder|negotiation|quote_request|clarification|voice_script
    kind: Mapped[str] = mapped_column(String(40), default="invitation", index=True)
    description: Mapped[str] = mapped_column(String(300), default="")
    variables: Mapped[list] = mapped_column(JSONVariant, default=list)


class WebFormToken(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "web_form_token"
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    token: Mapped[str] = mapped_column(String(120), unique=True)
    rfq_id: Mapped[str] = mapped_column(String(36), index=True)
    supplier_id: Mapped[str] = mapped_column(String(36), index=True)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime)
    used_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class ClarificationQuestion(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "clarification_question"
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    pr_id: Mapped[str] = mapped_column(String(36), index=True)
    pr_line_id: Mapped[str | None] = mapped_column(String(36))
    field: Mapped[str] = mapped_column(String(60))
    question: Mapped[str] = mapped_column(String(400))
    question_ar: Mapped[str] = mapped_column(String(400), default="")
    answer: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="open")  # open|answered|waived
    asked_at: Mapped[datetime] = mapped_column(UTCDateTime)
    answered_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    answered_by: Mapped[str | None] = mapped_column(String(36))


# =====================================================================  channels & responses
class MessageThread(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "message_thread"
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    rfq_id: Mapped[str] = mapped_column(String(36), index=True)
    supplier_id: Mapped[str] = mapped_column(String(36), index=True)
    channel: Mapped[str] = mapped_column(String(20), default="email")
    subject: Mapped[str] = mapped_column(String(300), default="")
    external_thread_id: Mapped[str] = mapped_column(String(200), default="")
    last_message_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class ChannelMessage(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "channel_message"
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    thread_id: Mapped[str] = mapped_column(String(36), index=True)
    rfq_id: Mapped[str] = mapped_column(String(36), index=True)
    supplier_id: Mapped[str] = mapped_column(String(36), index=True)
    direction: Mapped[str] = mapped_column(String(10))  # inbound|outbound
    channel: Mapped[str] = mapped_column(String(20))
    body: Mapped[str] = mapped_column(Text, default="")
    body_ar: Mapped[str] = mapped_column(Text, default="")
    subject: Mapped[str] = mapped_column(String(300), default="")
    status: Mapped[str] = mapped_column(String(20), default="sent")  # draft|sent|received|failed
    author_type: Mapped[str] = mapped_column(String(12), default="system")  # user|agent|supplier|system
    author_id: Mapped[str | None] = mapped_column(String(36))
    agent_run_id: Mapped[str | None] = mapped_column(String(36))
    sent_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    received_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    provider_message_id: Mapped[str] = mapped_column(String(200), default="")
    extra: Mapped[dict] = mapped_column(JSONVariant, default=dict)
    # Delivery lifecycle as the provider reports it (WhatsApp Cloud API sends status webhooks).
    delivery_status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    delivered_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    read_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    media_type: Mapped[str] = mapped_column(String(24), default="")   # text|document|audio|image|interactive
    template_code: Mapped[str] = mapped_column(String(80), default="")
    locale: Mapped[str] = mapped_column(String(8), default="ar")
    # Set when the conversation moved from another channel, so history is never ambiguous.
    switched_from: Mapped[str] = mapped_column(String(20), default="")


class Attachment(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "attachment"
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    kind: Mapped[str] = mapped_column(String(20), default="supplier_reply")
    filename: Mapped[str] = mapped_column(String(255), default="")
    mime: Mapped[str] = mapped_column(String(120), default="")
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    storage_key: Mapped[str] = mapped_column(String(300), default="")
    sha256: Mapped[str] = mapped_column(String(64), default="")
    extracted_text: Mapped[str] = mapped_column(Text, default="")
    message_id: Mapped[str | None] = mapped_column(String(36), index=True)
    rfq_id: Mapped[str | None] = mapped_column(String(36), index=True)
    uploaded_by: Mapped[str | None] = mapped_column(String(36))


class ExtractionResult(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "extraction_result"
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    rfq_id: Mapped[str] = mapped_column(String(36), index=True)
    supplier_id: Mapped[str] = mapped_column(String(36), index=True)
    message_id: Mapped[str | None] = mapped_column(String(36))
    attachment_id: Mapped[str | None] = mapped_column(String(36))
    offer_id: Mapped[str | None] = mapped_column(String(36))
    source_kind: Mapped[str] = mapped_column(String(20), default="text")
    status: Mapped[str] = mapped_column(String(24), default="pending")
    confidence: Mapped[float] = mapped_column(Numeric(5, 4), default=0)
    raw_text: Mapped[str] = mapped_column(Text, default="")
    model: Mapped[str] = mapped_column(String(80), default="")
    parser_version: Mapped[str] = mapped_column(String(20), default="1.0")
    needs_review: Mapped[bool] = mapped_column(Boolean, default=False)
    issues: Mapped[list] = mapped_column(JSONVariant, default=list)


class ExtractedField(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "extracted_field"
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    extraction_id: Mapped[str] = mapped_column(String(36), index=True)
    field_name: Mapped[str] = mapped_column(String(80))
    label: Mapped[str] = mapped_column(String(120), default="")
    value: Mapped[str] = mapped_column(String(400), default="")
    value_numeric: Mapped[Decimal | None] = mapped_column(Numeric(24, 6))
    currency: Mapped[str | None] = mapped_column(String(3))
    confidence: Mapped[float] = mapped_column(Numeric(5, 4), default=0)
    source_span: Mapped[str] = mapped_column(Text, default="")
    source_offset: Mapped[int] = mapped_column(Integer, default=0)
    page: Mapped[int] = mapped_column(Integer, default=1)
    verified_by: Mapped[str | None] = mapped_column(String(36))
    verified_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    is_low_confidence: Mapped[bool] = mapped_column(Boolean, default=False)


class VoiceCall(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "voice_call"
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    rfq_id: Mapped[str] = mapped_column(String(36), index=True)
    supplier_id: Mapped[str] = mapped_column(String(36), index=True)
    provider: Mapped[str] = mapped_column(String(20), default="fake")
    provider_call_id: Mapped[str] = mapped_column(String(120), default="")
    status: Mapped[str] = mapped_column(String(24), default="queued")
    country: Mapped[str] = mapped_column(String(2), default="EG")
    disclosure_played: Mapped[bool] = mapped_column(Boolean, default=False)
    consent_given: Mapped[bool] = mapped_column(Boolean, default=False)
    recording_uri: Mapped[str] = mapped_column(String(400), default="")
    transcript: Mapped[str] = mapped_column(Text, default="")
    language: Mapped[str] = mapped_column(String(12), default="ar-EG")
    duration_seconds: Mapped[int] = mapped_column(Integer, default=0)
    extracted_offer_id: Mapped[str | None] = mapped_column(String(36))
    summary: Mapped[str] = mapped_column(Text, default="")
    policy_snapshot: Mapped[dict] = mapped_column(JSONVariant, default=dict)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    ended_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    created_by: Mapped[str | None] = mapped_column(String(36))


class OptInRegistry(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "opt_in_registry"
    __table_args__ = (UniqueConstraint("tenant_id", "supplier_id", "channel", name="uq_optin"),)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    supplier_id: Mapped[str] = mapped_column(String(36), index=True)
    channel: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(20), default="opted_in")
    source: Mapped[str] = mapped_column(String(80), default="manual")
    evidence: Mapped[str] = mapped_column(Text, default="")


class FxRate(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "fx_rate"
    tenant_id: Mapped[str | None] = mapped_column(String(36), index=True)
    base: Mapped[str] = mapped_column(String(3))
    quote: Mapped[str] = mapped_column(String(3))
    rate: Mapped[Decimal] = mapped_column(Numeric(24, 10))
    as_of: Mapped[datetime] = mapped_column(UTCDateTime)
    source: Mapped[str] = mapped_column(String(40), default="manual")


class LandedCostComponent(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "landed_cost_component"
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    offer_id: Mapped[str | None] = mapped_column(String(36), index=True)
    rfq_id: Mapped[str | None] = mapped_column(String(36), index=True)
    kind: Mapped[str] = mapped_column(String(24))  # freight|duty|vat|insurance|other
    amount: Mapped[Decimal] = mapped_column(money(), default=Decimal("0"))
    currency: Mapped[str] = mapped_column(String(3), default="EGP")
    notes: Mapped[str] = mapped_column(String(200), default="")


# =====================================================================  budget control
class Budget(Base, UUIDMixin, AuditMixin, TenantMixin):
    """A spending envelope: one cost centre, one category, one period, one currency.

    The amount is the cap. What has been spent against it is never stored here: it is the sum of the
    append-only ledger, so a number on this row can never drift from the entries that justify it.
    """

    __tablename__ = "budget"
    __table_args__ = (
        UniqueConstraint("tenant_id", "cost_center_id", "category_code", "period_start",
                         name="uq_budget_scope"),
    )
    code: Mapped[str] = mapped_column(String(24), index=True)
    name: Mapped[str] = mapped_column(String(160))
    name_ar: Mapped[str] = mapped_column(String(160), default="")
    period_start: Mapped[datetime] = mapped_column(UTCDateTime)
    period_end: Mapped[datetime] = mapped_column(UTCDateTime)
    cost_center_id: Mapped[str | None] = mapped_column(String(36), index=True)
    category_code: Mapped[str | None] = mapped_column(String(60), index=True)
    amount: Mapped[Decimal] = mapped_column(money(), default=Decimal("0"))
    currency: Mapped[str] = mapped_column(String(3), default="EGP")
    status: Mapped[str] = mapped_column(String(16), default="active")  # active|closed
    notes: Mapped[str] = mapped_column(Text, default="")


class BudgetOverride(Base, UUIDMixin, TenantMixin):
    """A named person's grant that one document may exceed its budget, and why.

    A grant is a record, not a flag: it names the document, the ceiling it allows, who granted it and
    the reason, and the refusal path reads it before refusing. Revoking it keeps the row (append-only
    history) and stops it from being honoured.
    """

    __tablename__ = "budget_override"
    __table_args__ = (Index("ix_budget_override_ref", "ref_type", "ref_id"),)
    budget_id: Mapped[str] = mapped_column(String(36), index=True)
    ref_type: Mapped[str] = mapped_column(String(24))
    ref_id: Mapped[str] = mapped_column(String(36))
    amount: Mapped[Decimal] = mapped_column(money(), default=Decimal("0"))
    currency: Mapped[str] = mapped_column(String(3), default="EGP")
    reason: Mapped[str] = mapped_column(String(400), default="")
    granted_by: Mapped[str] = mapped_column(String(36))
    granted_at: Mapped[datetime] = mapped_column(UTCDateTime, default=lambda: datetime.now(UTC))
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    revoked_by: Mapped[str | None] = mapped_column(String(36))
    revoke_reason: Mapped[str] = mapped_column(String(400), default="")
    status: Mapped[str] = mapped_column(String(16), default="active")  # active|revoked


class BudgetLedgerEntry(Base, UUIDMixin, TenantMixin):
    """Append-only movement against a budget. No update path, no delete path, ever.

    `amount` is in the entry's own currency; `rate_to_base` is the rate actually used, so a later FX
    change can never rewrite what a commitment cost on the day it was made.
    """

    __tablename__ = "budget_ledger_entry"
    __table_args__ = (
        Index("ix_budget_ledger_budget_created", "budget_id", "created_at"),
        Index("ix_budget_ledger_ref", "ref_type", "ref_id"),
    )
    budget_id: Mapped[str] = mapped_column(String(36), index=True)
    kind: Mapped[str] = mapped_column(String(16))  # commit|consume|release|adjust
    amount: Mapped[Decimal] = mapped_column(money(), default=Decimal("0"))
    currency: Mapped[str] = mapped_column(String(3), default="EGP")
    rate_to_base: Mapped[Decimal] = mapped_column(Numeric(24, 10), default=Decimal("1"))
    amount_base: Mapped[Decimal] = mapped_column(money(), default=Decimal("0"))
    ref_type: Mapped[str] = mapped_column(String(24), default="")
    ref_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    actor_type: Mapped[str] = mapped_column(String(16), default="system")  # user|agent|system
    actor_id: Mapped[str | None] = mapped_column(String(36))
    reason: Mapped[str] = mapped_column(String(400), default="")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=lambda: datetime.now(UTC))


# =====================================================================  offers & negotiation
class Offer(Base, UUIDMixin, AuditMixin, TenantMixin):
    __tablename__ = "offer"
    rfq_id: Mapped[str] = mapped_column(String(36), index=True)
    supplier_id: Mapped[str] = mapped_column(String(36), index=True)
    currency: Mapped[str] = mapped_column(String(3), default="EGP")
    incoterm: Mapped[str] = mapped_column(String(12), default="DAP")
    payment_terms: Mapped[str] = mapped_column(String(120), default="")
    lead_time_days: Mapped[int | None] = mapped_column(Integer)
    validity_date: Mapped[datetime | None] = mapped_column(UTCDateTime)
    moq: Mapped[Decimal | None] = mapped_column(qty())
    subtotal: Mapped[Decimal] = mapped_column(money(), default=Decimal("0"))
    fx_rate: Mapped[Decimal] = mapped_column(Numeric(24, 10), default=Decimal("1"))
    landed_cost_total: Mapped[Decimal] = mapped_column(money(), default=Decimal("0"))
    tco_total: Mapped[Decimal] = mapped_column(money(), default=Decimal("0"))
    total_base: Mapped[Decimal] = mapped_column(money(), default=Decimal("0"))
    scores: Mapped[dict] = mapped_column(JSONVariant, default=dict)
    weighted_score: Mapped[float] = mapped_column(Numeric(6, 3), default=0)
    confidence: Mapped[float] = mapped_column(Numeric(5, 4), default=0)
    status: Mapped[str] = mapped_column(String(24), default="received")  # received|verified|rejected|selected
    is_low_confidence: Mapped[bool] = mapped_column(Boolean, default=False)
    notes: Mapped[str] = mapped_column(Text, default="")
    extraction_id: Mapped[str | None] = mapped_column(String(36))
    round_no: Mapped[int] = mapped_column(Integer, default=1)
    parent_offer_id: Mapped[str | None] = mapped_column(String(36))


class OfferLine(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "offer_line"
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    offer_id: Mapped[str] = mapped_column(String(36), index=True)
    rfq_line_id: Mapped[str | None] = mapped_column(String(36))
    description: Mapped[str] = mapped_column(String(400), default="")
    quantity: Mapped[Decimal] = mapped_column(qty(), default=Decimal("0"))
    uom: Mapped[str] = mapped_column(String(16), default="pcs")
    unit_price: Mapped[Decimal] = mapped_column(money(), default=Decimal("0"))
    currency: Mapped[str] = mapped_column(String(3), default="EGP")
    line_total: Mapped[Decimal] = mapped_column(money(), default=Decimal("0"))
    lead_time_days: Mapped[int | None] = mapped_column(Integer)
    moq: Mapped[Decimal | None] = mapped_column(qty())
    confidence: Mapped[float] = mapped_column(Numeric(5, 4), default=0)
    notes: Mapped[str] = mapped_column(String(400), default="")


class PriceHistory(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "price_history"
    __table_args__ = (Index("ix_price_history_item_key_norm", "tenant_id", "item_key_norm"),)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    item_key: Mapped[str] = mapped_column(String(200), index=True)
    #: The canonical form of `item_key` (see `services.contracts.normalise_item_key`), and the only
    #: key a contract price comparison joins on. `item_key` is the raw first RFQ line's description
    #: truncated to 120 characters and compared by exact equality, so a normalised key agreed with it
    #: only where normalisation changed nothing. Migration 0040 backfills this column truncating
    #: first; `services/extraction.py` and `services/seed.py` write it from now on.
    item_key_norm: Mapped[str | None] = mapped_column(String(200))
    #: No capped flag here. `item_key` is already truncated to 120 characters when it is written, so
    #: the cap cannot be recovered for a historical row, and this table makes no exact-match decision
    #: that the flag would inform.
    supplier_id: Mapped[str | None] = mapped_column(String(36), index=True)
    rfq_id: Mapped[str | None] = mapped_column(String(36))
    unit_price: Mapped[Decimal] = mapped_column(money())
    currency: Mapped[str] = mapped_column(String(3), default="EGP")
    unit_price_base: Mapped[Decimal] = mapped_column(money())
    observed_at: Mapped[datetime] = mapped_column(UTCDateTime)


class BenchmarkPrice(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "benchmark_price"
    tenant_id: Mapped[str | None] = mapped_column(String(36), index=True)
    item_key: Mapped[str] = mapped_column(String(200), index=True)
    period: Mapped[str] = mapped_column(String(20))
    p25: Mapped[Decimal] = mapped_column(money(), default=Decimal("0"))
    p50: Mapped[Decimal] = mapped_column(money(), default=Decimal("0"))
    p75: Mapped[Decimal] = mapped_column(money(), default=Decimal("0"))
    currency: Mapped[str] = mapped_column(String(3), default="EGP")
    sample_size: Mapped[int] = mapped_column(Integer, default=0)


class NegotiationPolicy(Base, UUIDMixin, AuditMixin, TenantMixin):
    __tablename__ = "negotiation_policy"
    rfq_id: Mapped[str | None] = mapped_column(String(36), index=True)
    supplier_id: Mapped[str | None] = mapped_column(String(36), index=True)
    category_code: Mapped[str | None] = mapped_column(String(60))
    currency: Mapped[str] = mapped_column(String(3), default="EGP")
    target_price: Mapped[Decimal] = mapped_column(money(), default=Decimal("0"))
    walkaway_price: Mapped[Decimal] = mapped_column(money(), default=Decimal("0"))
    max_rounds: Mapped[int] = mapped_column(Integer, default=3)
    allowed_concessions: Mapped[list] = mapped_column(JSONVariant, default=list)
    tone: Mapped[str] = mapped_column(String(20), default="professional")
    mode: Mapped[str] = mapped_column(String(20), default="draft_only")
    value_threshold: Mapped[Decimal] = mapped_column(money(), default=Decimal("0"))
    version: Mapped[int] = mapped_column(Integer, default=1)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    notes: Mapped[str] = mapped_column(Text, default="")


class NegotiationRound(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "negotiation_round"
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    rfq_id: Mapped[str] = mapped_column(String(36), index=True)
    supplier_id: Mapped[str] = mapped_column(String(36), index=True)
    round_no: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(20), default="open")
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    closed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class NegotiationMessage(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "negotiation_message"
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    rfq_id: Mapped[str] = mapped_column(String(36), index=True)
    supplier_id: Mapped[str] = mapped_column(String(36), index=True)
    round_no: Mapped[int] = mapped_column(Integer, default=1)
    direction: Mapped[str] = mapped_column(String(10), default="outbound")
    actor_type: Mapped[str] = mapped_column(String(12), default="agent")
    body: Mapped[str] = mapped_column(Text, default="")
    body_ar: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20), default="draft")  # draft|sent|received
    channel: Mapped[str] = mapped_column(String(20), default="email")
    proposed_price: Mapped[Decimal | None] = mapped_column(money())
    policy_decision: Mapped[dict] = mapped_column(JSONVariant, default=dict)
    agent_reasoning: Mapped[str] = mapped_column(Text, default="")
    agent_run_id: Mapped[str | None] = mapped_column(String(36))
    offer_id: Mapped[str | None] = mapped_column(String(36))
    sent_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


# =====================================================================  approval & PO
class ApprovalChain(Base, UUIDMixin, AuditMixin, TenantMixin):
    __tablename__ = "approval_chain"
    name: Mapped[str] = mapped_column(String(160))
    category_code: Mapped[str | None] = mapped_column(String(60))
    min_amount: Mapped[Decimal] = mapped_column(money(), default=Decimal("0"))
    max_amount: Mapped[Decimal | None] = mapped_column(money())
    currency: Mapped[str] = mapped_column(String(3), default="EGP")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class ApprovalStep(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "approval_step"
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    chain_id: Mapped[str] = mapped_column(String(36), index=True)
    step_no: Mapped[int] = mapped_column(Integer)
    role_code: Mapped[str] = mapped_column(String(40))
    threshold_amount: Mapped[Decimal] = mapped_column(money(), default=Decimal("0"))
    sla_hours: Mapped[int] = mapped_column(Integer, default=24)


class Approval(Base, UUIDMixin, AuditMixin, TenantMixin):
    __tablename__ = "approval"
    #: Nullable since migration 0040, for the same reason as `purchase_order.rfq_id`: an approval
    #: raised on a call-off that breaches a contract ceiling has a contract and a call-off, not an
    #: RFQ. `services.approval.authority` resolves the requester and the buyer through whichever of
    #: the two is present, so segregation of duties still fires on a contract award.
    rfq_id: Mapped[str | None] = mapped_column(String(36), index=True)
    contract_id: Mapped[str | None] = mapped_column(String(36), index=True)
    call_off_id: Mapped[str | None] = mapped_column(String(36), index=True)
    #: A ceiling raise, a period extension or a scope change is a commitment, so it carries an
    #: approval of its own; the person who raised it cannot approve it.
    amendment_id: Mapped[str | None] = mapped_column(String(36), index=True)
    offer_id: Mapped[str | None] = mapped_column(String(36))
    chain_id: Mapped[str | None] = mapped_column(String(36))
    step_no: Mapped[int] = mapped_column(Integer, default=1)
    approver_role: Mapped[str] = mapped_column(String(40))
    approver_id: Mapped[str | None] = mapped_column(String(36))
    status: Mapped[str] = mapped_column(String(20), default="pending")
    amount: Mapped[Decimal] = mapped_column(money(), default=Decimal("0"))
    currency: Mapped[str] = mapped_column(String(3), default="EGP")
    decision: Mapped[str | None] = mapped_column(String(20))
    comment: Mapped[str] = mapped_column(Text, default="")
    decided_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    due_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    delegated_to: Mapped[str | None] = mapped_column(String(36))
    split_award: Mapped[list] = mapped_column(JSONVariant, default=list)


class PurchaseOrder(Base, UUIDMixin, AuditMixin, TenantMixin):
    __tablename__ = "purchase_order"
    __table_args__ = (
        Index("uq_purchase_order_tenant_code", "tenant_id", "code", unique=True),
        # One order per call-off: a second issue would overwrite `contract_call_off.po_id` and leave
        # the first order pointing at a release that no longer names it.
        Index(
            "uq_purchase_order_call_off", "tenant_id", "call_off_id", unique=True,
            postgresql_where=text("call_off_id IS NOT NULL"),
            sqlite_where=text("call_off_id IS NOT NULL"),
        ),
    )
    code: Mapped[str] = mapped_column(String(40), index=True)
    #: Nullable since migration 0040: an order raised as a call-off against a contract has no RFQ,
    #: because the competition happened once when the agreement was awarded. The invariant that an
    #: order comes from an RFQ or from a call-off, never from neither, is enforced in
    #: `services.contracts` and by the `ck_purchase_order_source` CHECK constraint (see the 0040 docstring).
    rfq_id: Mapped[str | None] = mapped_column(String(36), index=True)
    #: The agreement this order was placed under, and the call-off it releases.
    #: What the database guarantees is only this: an order has an `rfq_id` or a `call_off_id`
    #: (`ck_purchase_order_source`). It does not guarantee that a contract order carries a
    #: `call_off_id`, because `contract_id` plus `rfq_id` with no call-off also passes. Setting both
    #: on a contract order is a service rule, not a constraint.
    contract_id: Mapped[str | None] = mapped_column(String(36), index=True)
    call_off_id: Mapped[str | None] = mapped_column(String(36), index=True)
    supplier_id: Mapped[str] = mapped_column(String(36), index=True)
    offer_id: Mapped[str | None] = mapped_column(String(36))
    #: The approval step that authorised this order. Written when the order is created and looked up
    #: afterwards, never inferred: the cancelling authority is that step, and searching the RFQ's
    #: approvals for a high step number can land on a different award on the same RFQ.
    award_approval_id: Mapped[str | None] = mapped_column(String(36), index=True)
    amount: Mapped[Decimal] = mapped_column(money(), default=Decimal("0"))
    currency: Mapped[str] = mapped_column(String(3), default="EGP")
    # delivery lifecycle: issued -> in_transit -> partially_received -> received -> confirmed -> closed
    # (or, from any of them, `cancelled`: see the cancellation columns below)
    status: Mapped[str] = mapped_column(String(20), default="issued")
    issued_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    # The date the supplier promised to deliver: the offer's lead time at issue, or the ETA recorded
    # when the buyer was told the goods shipped. On-time-in-full is measured against this date, and an
    # order with no promise is reported as unmeasured rather than assumed on time.
    promised_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    promised_source: Mapped[str] = mapped_column(String(24), default="")
    closed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    lines: Mapped[list] = mapped_column(JSONVariant, default=list)
    document_html: Mapped[str] = mapped_column(Text, default="")
    erp_status: Mapped[str] = mapped_column(String(24), default="not_exported")
    # Sending the order to the supplier. The audit trail stays the record of every send; these columns
    # are a projection so a screen can render the state without folding the trail. `sent_to` holds the
    # most recent recipient only — the trail holds all of them.
    sent_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    sent_to: Mapped[str] = mapped_column(String(255), default="")
    send_count: Mapped[int] = mapped_column(Integer, default=0)
    last_send_error: Mapped[str] = mapped_column(String(400), default="")
    # Cancellation is a second, terminal outcome, not a step on the delivery axis: the order can be
    # cancelled from any status, and `cancelled_from_status` keeps where it came from. These columns
    # are a projection of the `po.cancelled` audit row so a screen can render the state without
    # folding the trail; `cancellation` keeps the route and the obligations as they stood that moment,
    # while the obligations themselves are re-derived from the receipts and invoices on every read.
    cancelled_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    cancelled_by: Mapped[str | None] = mapped_column(String(36))
    cancel_reason: Mapped[str] = mapped_column(Text, default="")
    cancelled_from_status: Mapped[str] = mapped_column(String(20), default="")
    cancellation: Mapped[dict] = mapped_column(JSONVariant, default=dict)


# =====================================================================  post-PO lifecycle
# Delivery and settlement live *after* the award. Every row here is created by a named human
# action (warehouse, requester, finance); no agent tool can write to these tables.
class GoodsReceipt(Base, UUIDMixin, AuditMixin, TenantMixin):
    """Physical receipt of a PO at the warehouse, then confirmed by the requesting team."""

    __tablename__ = "goods_receipt"
    code: Mapped[str] = mapped_column(String(40), index=True)  # GR-YYYY-NNNNN
    po_id: Mapped[str] = mapped_column(String(36), index=True)
    supplier_id: Mapped[str] = mapped_column(String(36), index=True)
    delivery_note_ref: Mapped[str] = mapped_column(String(80), default="")
    carrier: Mapped[str] = mapped_column(String(120), default="")
    warehouse: Mapped[str] = mapped_column(String(120), default="")
    # received -> confirmed | rejected (the requester is the only one who can move it out of received)
    status: Mapped[str] = mapped_column(String(24), default="received")
    received_by: Mapped[str | None] = mapped_column(String(36))
    received_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    lines: Mapped[list] = mapped_column(JSONVariant, default=list)
    discrepancy: Mapped[dict] = mapped_column(JSONVariant, default=dict)
    notes: Mapped[str] = mapped_column(Text, default="")
    confirmed_by: Mapped[str | None] = mapped_column(String(36))
    confirmed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    confirmation_checks: Mapped[dict] = mapped_column(JSONVariant, default=dict)
    confirmation_comment: Mapped[str] = mapped_column(Text, default="")


class SupplierCreditNote(Base, UUIDMixin, AuditMixin, TenantMixin):
    """A supplier's credit against a recorded invoice: a separate document, not a negative invoice."""

    __tablename__ = "supplier_credit_note"
    __table_args__ = (UniqueConstraint("tenant_id", "number", name="uq_supplier_credit_note_number"),)
    invoice_id: Mapped[str] = mapped_column(String(36), index=True)
    number: Mapped[str] = mapped_column(String(60), index=True)
    currency: Mapped[str] = mapped_column(String(3), default="EGP")
    amount: Mapped[Decimal] = mapped_column(money(), default=Decimal("0"))
    reason: Mapped[str] = mapped_column(String(400), default="")
    status: Mapped[str] = mapped_column(String(16), default="issued")


class SupplierInvoice(Base, UUIDMixin, AuditMixin, TenantMixin):
    """A supplier invoice, matched 3-way against the PO and the confirmed receipts."""

    __tablename__ = "supplier_invoice"
    __table_args__ = (UniqueConstraint("tenant_id", "number", name="uq_supplier_invoice_number"),)
    po_id: Mapped[str] = mapped_column(String(36), index=True)
    supplier_id: Mapped[str] = mapped_column(String(36), index=True)
    number: Mapped[str] = mapped_column(String(60), index=True)
    invoice_date: Mapped[datetime | None] = mapped_column(UTCDateTime)
    due_date: Mapped[datetime | None] = mapped_column(UTCDateTime)
    currency: Mapped[str] = mapped_column(String(3), default="EGP")
    subtotal: Mapped[Decimal] = mapped_column(money(), default=Decimal("0"))
    tax_amount: Mapped[Decimal] = mapped_column(money(), default=Decimal("0"))
    total: Mapped[Decimal] = mapped_column(money(), default=Decimal("0"))
    # received -> matched | mismatched -> approved -> partially_paid | paid (or disputed)
    status: Mapped[str] = mapped_column(String(24), default="received")
    lines: Mapped[list] = mapped_column(JSONVariant, default=list)
    match_result: Mapped[dict] = mapped_column(JSONVariant, default=dict)
    # The outcome of the *first* three-way match, written once in the same transaction that produced
    # it and never overwritten. Approval re-runs the match and a rematch route exists, so reading the
    # latest run lets the normal flow erase the very error class invoice accuracy exists to count.
    first_match_status: Mapped[str] = mapped_column(String(24), default="")
    payment_suggestion: Mapped[dict] = mapped_column(JSONVariant, default=dict)
    approved_by: Mapped[str | None] = mapped_column(String(36))
    approved_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    paid_amount: Mapped[Decimal] = mapped_column(money(), default=Decimal("0"))
    notes: Mapped[str] = mapped_column(Text, default="")


class SupplierLedgerEntry(Base, UUIDMixin, TimestampMixin):
    """Double-entry-lite ledger: an invoice debits the supplier (we owe), a payment credits it."""

    __tablename__ = "supplier_ledger_entry"
    __table_args__ = (
        Index(
            "uq_payment_reference", "tenant_id", "reference", unique=True,
            postgresql_where=text(PAYMENT_REFERENCE_PREDICATE),
            sqlite_where=text(PAYMENT_REFERENCE_PREDICATE),
        ),
    )
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    supplier_id: Mapped[str] = mapped_column(String(36), index=True)
    po_id: Mapped[str | None] = mapped_column(String(36), index=True)
    invoice_id: Mapped[str | None] = mapped_column(String(36), index=True)
    kind: Mapped[str] = mapped_column(String(24))  # invoice | payment | credit_note | adjustment
    entry_date: Mapped[datetime] = mapped_column(UTCDateTime, default=lambda: datetime.now(UTC))
    amount: Mapped[Decimal] = mapped_column(money(), default=Decimal("0"))  # +owed, -settled
    amount_base: Mapped[Decimal] = mapped_column(money(), default=Decimal("0"))
    currency: Mapped[str] = mapped_column(String(3), default="EGP")
    base_currency: Mapped[str] = mapped_column(String(3), default="EGP")
    fx_rate: Mapped[Decimal] = mapped_column(Numeric(24, 10), default=Decimal("1"))
    method: Mapped[str] = mapped_column(String(40), default="")
    reference: Mapped[str] = mapped_column(String(120), default="")
    note: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str | None] = mapped_column(String(36))


# =====================================================================  accounting
# The books are a controlled append-only ledger: a journal entry is drafted, then posted by a named
# human holding `accounting:post`. Nothing in the AI layer can write to these tables, and a posted
# entry can only be corrected by a linked reversal — never by an update.
class GLAccount(Base, UUIDMixin, AuditMixin, TenantMixin):
    """One line of the tenant's chart of accounts (code is the join key used by journal lines)."""

    __tablename__ = "gl_account"
    __table_args__ = (UniqueConstraint("tenant_id", "code", name="uq_gl_account_tenant_code"),)
    code: Mapped[str] = mapped_column(String(20), index=True)
    name: Mapped[str] = mapped_column(String(160))
    name_ar: Mapped[str] = mapped_column(String(160), default="")
    # asset | liability | equity | revenue | expense
    kind: Mapped[str] = mapped_column(String(16))
    normal_balance: Mapped[str] = mapped_column(String(6), default="debit")  # debit | credit
    parent_code: Mapped[str | None] = mapped_column(String(20))
    is_control: Mapped[bool] = mapped_column(Boolean, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    description: Mapped[str] = mapped_column(Text, default="")


class CostCenter(Base, UUIDMixin, AuditMixin, TenantMixin):
    """Analytical dimension #1. The unit number on a journal line is dimension #2."""

    __tablename__ = "cost_center"
    __table_args__ = (UniqueConstraint("tenant_id", "code", name="uq_cost_center_tenant_code"),)
    code: Mapped[str] = mapped_column(String(20), index=True)
    name: Mapped[str] = mapped_column(String(160))
    name_ar: Mapped[str] = mapped_column(String(160), default="")
    plant_id: Mapped[str | None] = mapped_column(String(36))
    manager_id: Mapped[str | None] = mapped_column(String(36))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    description: Mapped[str] = mapped_column(Text, default="")


class JournalEntry(Base, UUIDMixin, AuditMixin, TenantMixin):
    """A double-entry header. ``total_debit == total_credit`` is enforced before posting."""

    __tablename__ = "journal_entry"
    __table_args__ = (UniqueConstraint("tenant_id", "number", name="uq_journal_entry_number"),)
    number: Mapped[str] = mapped_column(String(40), index=True)  # JE-YYYY-NNNNN
    entry_date: Mapped[datetime] = mapped_column(UTCDateTime, default=lambda: datetime.now(UTC))
    currency: Mapped[str] = mapped_column(String(3), default="EGP")
    memo: Mapped[str] = mapped_column(String(400), default="")
    memo_ar: Mapped[str] = mapped_column(String(400), default="")
    # draft | posted | reversed
    status: Mapped[str] = mapped_column(String(12), default="draft", index=True)
    # receipt_accrual | invoice | payment | accrual_reversal | manual | reversal
    source_type: Mapped[str] = mapped_column(String(24), default="manual", index=True)
    source_id: Mapped[str | None] = mapped_column(String(36), index=True)
    po_id: Mapped[str | None] = mapped_column(String(36), index=True)
    invoice_id: Mapped[str | None] = mapped_column(String(36), index=True)
    receipt_id: Mapped[str | None] = mapped_column(String(36), index=True)
    supplier_id: Mapped[str | None] = mapped_column(String(36), index=True)
    match_snapshot: Mapped[dict] = mapped_column(JSONVariant, default=dict)
    total_debit: Mapped[Decimal] = mapped_column(money(), default=Decimal("0"))
    total_credit: Mapped[Decimal] = mapped_column(money(), default=Decimal("0"))
    posted_by: Mapped[str | None] = mapped_column(String(36))
    posted_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    reversal_of: Mapped[str | None] = mapped_column(String(36), index=True)
    reversed_by: Mapped[str | None] = mapped_column(String(36))
    reversal_reason: Mapped[str] = mapped_column(Text, default="")
    lines: Mapped[list] = mapped_column(JSONVariant, default=list)


class JournalLine(Base, UUIDMixin, TimestampMixin):
    """A ledger line, denormalised for reporting; ``journal_entry.lines`` keeps the audited copy.

    ``debit``/``credit`` are in the line's own ``currency``; ``debit_base``/``credit_base`` are the
    same amounts in the tenant's base currency, converted at ``fx_rate`` when the entry was posted.
    The rate is stored on the line so a later FX change cannot rewrite a posted entry, and every
    report sums the base columns rather than adding different currencies together.
    """

    __tablename__ = "journal_line"
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    entry_id: Mapped[str] = mapped_column(String(36), index=True)
    line_no: Mapped[int] = mapped_column(Integer, default=1)
    account_code: Mapped[str] = mapped_column(String(20), index=True)
    description: Mapped[str] = mapped_column(String(400), default="")
    currency: Mapped[str] = mapped_column(String(3), default="EGP")
    base_currency: Mapped[str] = mapped_column(String(3), default="EGP")
    fx_rate: Mapped[Decimal] = mapped_column(Numeric(24, 10), default=Decimal("1"))
    debit: Mapped[Decimal] = mapped_column(money(), default=Decimal("0"))
    credit: Mapped[Decimal] = mapped_column(money(), default=Decimal("0"))
    debit_base: Mapped[Decimal] = mapped_column(money(), default=Decimal("0"))
    credit_base: Mapped[Decimal] = mapped_column(money(), default=Decimal("0"))
    cost_center_code: Mapped[str | None] = mapped_column(String(20), index=True)
    unit_number: Mapped[str | None] = mapped_column(String(40), index=True)
    item_id: Mapped[str | None] = mapped_column(String(36), index=True)
    supplier_id: Mapped[str | None] = mapped_column(String(36), index=True)


class CostAllocation(Base, UUIDMixin, TimestampMixin, TenantMixin):
    """Analytical fact: which cost centre, unit and product a posted procurement cost landed on."""

    __tablename__ = "cost_allocation"
    journal_entry_id: Mapped[str] = mapped_column(String(36), index=True)
    po_id: Mapped[str | None] = mapped_column(String(36), index=True)
    invoice_id: Mapped[str | None] = mapped_column(String(36), index=True)
    receipt_id: Mapped[str | None] = mapped_column(String(36), index=True)
    line_no: Mapped[int] = mapped_column(Integer, default=1)
    description: Mapped[str] = mapped_column(String(400), default="")
    cost_center_code: Mapped[str] = mapped_column(String(20), index=True)
    unit_number: Mapped[str | None] = mapped_column(String(40), index=True)
    item_id: Mapped[str | None] = mapped_column(String(36), index=True)
    amount: Mapped[Decimal] = mapped_column(money(), default=Decimal("0"))
    amount_base: Mapped[Decimal] = mapped_column(money(), default=Decimal("0"))
    quantity: Mapped[Decimal] = mapped_column(qty(), default=Decimal("0"))
    currency: Mapped[str] = mapped_column(String(3), default="EGP")
    base_currency: Mapped[str] = mapped_column(String(3), default="EGP")
    fx_rate: Mapped[Decimal] = mapped_column(Numeric(24, 10), default=Decimal("1"))
    entry_date: Mapped[datetime] = mapped_column(UTCDateTime, default=lambda: datetime.now(UTC))


class AuditPackage(Base, UUIDMixin, AuditMixin, TenantMixin):
    """The auditor's bundle: GRN + PO + approvals + invoice + match + postings, hash-sealed."""

    __tablename__ = "audit_package"
    __table_args__ = (UniqueConstraint("tenant_id", "code", name="uq_audit_package_code"),)
    code: Mapped[str] = mapped_column(String(40), index=True)
    po_id: Mapped[str] = mapped_column(String(36), index=True)
    invoice_id: Mapped[str | None] = mapped_column(String(36), index=True)
    # assembled | reviewed | queried (the auditor asked a question, so the flow waits)
    status: Mapped[str] = mapped_column(String(16), default="assembled")
    components: Mapped[list] = mapped_column(JSONVariant, default=list)
    manifest_hash: Mapped[str] = mapped_column(String(64), default="")
    summary: Mapped[dict] = mapped_column(JSONVariant, default=dict)
    generated_by: Mapped[str | None] = mapped_column(String(36))
    generated_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    reviewer_id: Mapped[str | None] = mapped_column(String(36))
    reviewed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    decision: Mapped[str | None] = mapped_column(String(16))  # accepted | queried
    comment: Mapped[str] = mapped_column(Text, default="")


class P2PStageEvent(Base, UUIDMixin, TimestampMixin):
    """Append-only record of when a purchase-to-pay stage was first reached, and by whom."""

    __tablename__ = "p2p_stage_event"
    __table_args__ = (UniqueConstraint("tenant_id", "po_id", "stage", name="uq_p2p_stage_event"),)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    po_id: Mapped[str] = mapped_column(String(36), index=True)
    rfq_id: Mapped[str | None] = mapped_column(String(36), index=True)
    stage: Mapped[str] = mapped_column(String(32), index=True)
    reached_at: Mapped[datetime] = mapped_column(UTCDateTime, default=lambda: datetime.now(UTC))
    actor_id: Mapped[str | None] = mapped_column(String(36))
    source: Mapped[str] = mapped_column(String(40), default="")
    evidence: Mapped[dict] = mapped_column(JSONVariant, default=dict)


class ChannelEvent(Base, UUIDMixin, TimestampMixin):
    """Append-only cross-channel event log: sent / delivered / read / replied / opt-out / switch.

    The message row answers "what was said"; this row answers "what happened to it, on which
    channel, and who caused it". It is the searchable spine of the unified inbox.
    """

    __tablename__ = "channel_event"
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    rfq_id: Mapped[str | None] = mapped_column(String(36), index=True)
    supplier_id: Mapped[str | None] = mapped_column(String(36), index=True)
    thread_id: Mapped[str | None] = mapped_column(String(36), index=True)
    message_id: Mapped[str | None] = mapped_column(String(36), index=True)
    channel: Mapped[str] = mapped_column(String(20), default="")
    kind: Mapped[str] = mapped_column(String(32), index=True)
    actor_type: Mapped[str] = mapped_column(String(12), default="system")
    actor_id: Mapped[str | None] = mapped_column(String(36))
    detail: Mapped[dict] = mapped_column(JSONVariant, default=dict)


class VoiceCallTurn(Base, UUIDMixin, TimestampMixin):
    """One policy-checked turn of an AI call. Appended as the call runs, never rewritten."""

    __tablename__ = "voice_call_turn"
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    call_id: Mapped[str] = mapped_column(String(36), index=True)
    seq: Mapped[int] = mapped_column(Integer, default=1)
    speaker: Mapped[str] = mapped_column(String(12), default="ai")  # ai|supplier|system
    text: Mapped[str] = mapped_column(Text, default="")
    text_ar: Mapped[str] = mapped_column(Text, default="")
    topic: Mapped[str] = mapped_column(String(40), default="")  # disclosure|rfq|price|validity|...
    decision: Mapped[str] = mapped_column(String(20), default="allow")  # allow|block|disclose
    block_code: Mapped[str] = mapped_column(String(48), default="")
    reason: Mapped[str] = mapped_column(String(300), default="")


class AssistantSession(Base, UUIDMixin, TimestampMixin):
    """An internal voice-assistant conversation. Read-only by construction; every turn is audited."""

    __tablename__ = "assistant_session"
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    channel: Mapped[str] = mapped_column(String(16), default="text")  # text|voice
    locale: Mapped[str] = mapped_column(String(8), default="ar")
    status: Mapped[str] = mapped_column(String(16), default="open")
    permission_snapshot: Mapped[list] = mapped_column(JSONVariant, default=list)
    role_snapshot: Mapped[list] = mapped_column(JSONVariant, default=list)


class AssistantTurn(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "assistant_turn"
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    session_id: Mapped[str] = mapped_column(String(36), index=True)
    seq: Mapped[int] = mapped_column(Integer, default=1)
    role: Mapped[str] = mapped_column(String(12), default="user")  # user|assistant
    text: Mapped[str] = mapped_column(Text, default="")
    text_ar: Mapped[str] = mapped_column(Text, default="")
    intent: Mapped[str] = mapped_column(String(40), default="")
    answer: Mapped[dict] = mapped_column(JSONVariant, default=dict)
    citations: Mapped[list] = mapped_column(JSONVariant, default=list)
    blocked_code: Mapped[str] = mapped_column(String(48), default="")
    transcript_confidence: Mapped[float] = mapped_column(Numeric(5, 4), default=1)


# =====================================================================  agents & audit
class AgentRun(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "agent_run"
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    kind: Mapped[str] = mapped_column(String(40), index=True)
    status: Mapped[str] = mapped_column(String(24), default="running")
    ref_type: Mapped[str | None] = mapped_column(String(40))
    ref_id: Mapped[str | None] = mapped_column(String(36), index=True)
    model: Mapped[str] = mapped_column(String(80), default="fake")
    input_summary: Mapped[str] = mapped_column(Text, default="")
    output_summary: Mapped[str] = mapped_column(Text, default="")
    reasoning: Mapped[str] = mapped_column(Text, default="")
    policy_decision: Mapped[dict] = mapped_column(JSONVariant, default=dict)
    tokens_in: Mapped[int] = mapped_column(Integer, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6), default=Decimal("0"))
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    created_by: Mapped[str | None] = mapped_column(String(36))
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class AgentStep(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "agent_step"
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    run_id: Mapped[str] = mapped_column(String(36), index=True)
    step_no: Mapped[int] = mapped_column(Integer, default=1)
    node: Mapped[str] = mapped_column(String(60))
    status: Mapped[str] = mapped_column(String(20), default="ok")
    input: Mapped[dict] = mapped_column(JSONVariant, default=dict)
    output: Mapped[dict] = mapped_column(JSONVariant, default=dict)
    reasoning: Mapped[str] = mapped_column(Text, default="")
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)


class ToolCall(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "tool_call"
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    run_id: Mapped[str] = mapped_column(String(36), index=True)
    tool_name: Mapped[str] = mapped_column(String(60))
    args: Mapped[dict] = mapped_column(JSONVariant, default=dict)
    result: Mapped[dict] = mapped_column(JSONVariant, default=dict)
    status: Mapped[str] = mapped_column(String(20), default="ok")
    error: Mapped[str] = mapped_column(String(400), default="")
    idempotency_key: Mapped[str] = mapped_column(String(120), default="")
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)


class AuditLog(Base, UUIDMixin):
    """Append-only audit trail, hash-chained per tenant.

    `row_hash` is `sha256(prev_hash + canonical row payload)` and `prev_hash` is the previous row's
    `row_hash` in the same chain (the chain key is the tenant id; platform-level rows form their own
    chain). `app.services.audit.verify_chain` recomputes the chain, so an UPDATE or a DELETE in the middle
    of the trail is detectable. UPDATE/DELETE are also refused by trigger on PostgreSQL (migration
    0010), and the application role has no UPDATE/DELETE grant.
    """
    __tablename__ = "audit_log"
    # Verification walks the chain per tenant in (created_at, id) order; 0018 built this index.
    # The chain key is unique so a second writer cannot claim a predecessor that is already taken: two
    # rows with the same (tenant_id, prev_hash) fork the trail and no later verification can repair it.
    # NULLS NOT DISTINCT is load-bearing - platform rows carry tenant_id NULL, and the default NULL
    # handling would let every one of them share a predecessor without ever colliding. 0038 built it.
    __table_args__ = (
        Index("ix_audit_log_chain", "tenant_id", "created_at", "id"),
        UniqueConstraint(
            "tenant_id",
            "prev_hash",
            name="audit_log_chain_unique",
            postgresql_nulls_not_distinct=True,
        ),
    )
    tenant_id: Mapped[str | None] = mapped_column(String(36), index=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime)
    actor_type: Mapped[str] = mapped_column(String(16), default="user")
    actor_id: Mapped[str | None] = mapped_column(String(36))
    actor_label: Mapped[str] = mapped_column(String(160), default="")
    action: Mapped[str] = mapped_column(String(80), index=True)
    entity_type: Mapped[str] = mapped_column(String(60), default="")
    entity_id: Mapped[str | None] = mapped_column(String(36))
    before: Mapped[dict | None] = mapped_column(JSONVariant)
    after: Mapped[dict | None] = mapped_column(JSONVariant)
    ip: Mapped[str] = mapped_column(String(64), default="")
    request_id: Mapped[str] = mapped_column(String(64), default="")
    prev_hash: Mapped[str] = mapped_column(String(64), default="")
    row_hash: Mapped[str] = mapped_column(String(64), default="")


class Notification(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "notification"
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    user_id: Mapped[str | None] = mapped_column(String(36), index=True)
    kind: Mapped[str] = mapped_column(String(40), default="info")
    title: Mapped[str] = mapped_column(String(240))
    title_ar: Mapped[str] = mapped_column(String(240), default="")
    body: Mapped[str] = mapped_column(Text, default="")
    link: Mapped[str] = mapped_column(String(300), default="")
    severity: Mapped[str] = mapped_column(String(20), default="info")
    read_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    channel: Mapped[str] = mapped_column(String(20), default="in_app")


class Comment(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "comment"
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    rfq_id: Mapped[str | None] = mapped_column(String(36), index=True)
    pr_id: Mapped[str | None] = mapped_column(String(36), index=True)
    author_id: Mapped[str | None] = mapped_column(String(36))
    author_name: Mapped[str] = mapped_column(String(160), default="")
    body: Mapped[str] = mapped_column(Text)
    mentions: Mapped[list] = mapped_column(JSONVariant, default=list)


class SavedView(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "saved_view"
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    page: Mapped[str] = mapped_column(String(60))
    name: Mapped[str] = mapped_column(String(120))
    config: Mapped[dict] = mapped_column(JSONVariant, default=dict)
    is_shared: Mapped[bool] = mapped_column(Boolean, default=False)


# =====================================================================  billing & admin
class Plan(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "plan"
    code: Mapped[str] = mapped_column(String(40), unique=True)
    name: Mapped[str] = mapped_column(String(80))
    price_monthly: Mapped[Decimal] = mapped_column(money(), default=Decimal("0"))
    currency: Mapped[str] = mapped_column(String(3), default="USD")
    limits: Mapped[dict] = mapped_column(JSONVariant, default=dict)
    features: Mapped[list] = mapped_column(JSONVariant, default=list)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class Subscription(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "subscription"
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    plan_code: Mapped[str] = mapped_column(String(40), default="growth")
    status: Mapped[str] = mapped_column(String(24), default="active")
    seats: Mapped[int] = mapped_column(Integer, default=10)
    period_start: Mapped[datetime | None] = mapped_column(UTCDateTime)
    period_end: Mapped[datetime | None] = mapped_column(UTCDateTime)
    trial_ends_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    provider_ref: Mapped[str] = mapped_column(String(120), default="")


class UsageEvent(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "usage_event"
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    kind: Mapped[str] = mapped_column(String(40), index=True)  # rfq|message|llm_token|voice_minute
    quantity: Mapped[Decimal] = mapped_column(Numeric(18, 4), default=Decimal("1"))
    ref_type: Mapped[str | None] = mapped_column(String(40))
    ref_id: Mapped[str | None] = mapped_column(String(36))
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6), default=Decimal("0"))
    occurred_at: Mapped[datetime] = mapped_column(UTCDateTime)


class Invoice(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "invoice"
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    number: Mapped[str] = mapped_column(String(40))
    amount: Mapped[Decimal] = mapped_column(money(), default=Decimal("0"))
    currency: Mapped[str] = mapped_column(String(3), default="USD")
    status: Mapped[str] = mapped_column(String(20), default="open")
    issued_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    paid_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    lines: Mapped[list] = mapped_column(JSONVariant, default=list)


class LlmProviderConfig(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "llm_provider_config"
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    provider: Mapped[str] = mapped_column(String(40), default="fake")
    model: Mapped[str] = mapped_column(String(80), default="fake-1")
    base_url: Mapped[str] = mapped_column(String(300), default="")
    api_key_enc: Mapped[str] = mapped_column(Text, default="")
    key_id: Mapped[str] = mapped_column(String(40), default="")
    is_default: Mapped[bool] = mapped_column(Boolean, default=True)
    monthly_token_budget: Mapped[int] = mapped_column(Integer, default=5_000_000)
    tokens_used: Mapped[int] = mapped_column(Integer, default=0)
    is_self_hosted: Mapped[bool] = mapped_column(Boolean, default=False)


class IntegrationConfig(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "integration_config"
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    kind: Mapped[str] = mapped_column(String(40))  # smtp|graph|gmail|whatsapp|telephony|erp_sap|...
    name: Mapped[str] = mapped_column(String(120), default="")
    config: Mapped[dict] = mapped_column(JSONVariant, default=dict)
    secrets_enc: Mapped[str] = mapped_column(Text, default="")
    key_id: Mapped[str] = mapped_column(String(40), default="")
    status: Mapped[str] = mapped_column(String(24), default="configured")
    # Disabling is a reversible, safe action: the platform adapter takes over immediately.
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    last_error: Mapped[str] = mapped_column(Text, default="", server_default=text("''"))
    last_tested_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class TenantEtaProfile(Base, UUIDMixin, TimestampMixin):
    """The taxpayer facts an ETA submission needs, entered by the tenant's administrator.

    These are not guesses and not platform constants: the registration number, the activity code and
    the branch id belong to the taxpayer, and the ETA validates them against its own registers. The
    columns are separate (not one address line) because the ETA's address structure takes country,
    governate, regionCity, street and buildingNumber as distinct fields.

    Secrets (the ERP system's client secret, the eSeal certificate and its private key, and the key's
    password if it has one) live encrypted in ``secrets_enc`` with the tenant's data key, exactly as
    the integration store does; nothing secret is ever returned by the API.
    """

    __tablename__ = "tenant_eta_profile"
    __table_args__ = (UniqueConstraint("tenant_id", name="uq_tenant_eta_profile"),)

    tenant_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    #: preprod | prod — the two environments the ETA publishes.
    environment: Mapped[str] = mapped_column(String(16), default="preprod")
    taxpayer_registration_number: Mapped[str] = mapped_column(String(20), default="")
    taxpayer_name: Mapped[str] = mapped_column(String(240), default="")
    #: A code from the ETA's published activity table (`app/services/eta/activity_codes.py`).
    activity_code: Mapped[str] = mapped_column(String(10), default="")
    branch_id: Mapped[str] = mapped_column(String(20), default="")
    country: Mapped[str] = mapped_column(String(2), default="EG")
    governate: Mapped[str] = mapped_column(String(120), default="")
    region_city: Mapped[str] = mapped_column(String(120), default="")
    street: Mapped[str] = mapped_column(String(255), default="")
    building_number: Mapped[str] = mapped_column(String(40), default="")
    postal_code: Mapped[str] = mapped_column(String(20), default="")
    floor: Mapped[str] = mapped_column(String(20), default="")
    room: Mapped[str] = mapped_column(String(20), default="")
    landmark: Mapped[str] = mapped_column(String(255), default="")
    additional_information: Mapped[str] = mapped_column(String(255), default="")
    #: The Client ID the ETA issues to this ERP system when it is registered on the taxpayer profile.
    client_id: Mapped[str] = mapped_column(String(160), default="")
    #: JSON: client_secret, seal_certificate_pem, seal_private_key_pem, seal_key_password.
    secrets_enc: Mapped[str] = mapped_column(Text, default="")
    key_id: Mapped[str] = mapped_column(String(40), default="")
    #: Only for an intermediary (a service provider submitting on the taxpayer's behalf).
    on_behalf_of: Mapped[str] = mapped_column(String(20), default="")
    #: When the credentials last produced a token from the ETA identity service, and what went wrong
    #: if they did not. A save never claims the credentials work.
    verified_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_error: Mapped[str] = mapped_column(Text, default="")


class EtaSubmission(Base, UUIDMixin, TimestampMixin):
    """One prepared or filed ETA document for one supplier invoice, and what the ETA said about it.

    ``payload`` is the exact text that was signed and sent, kept as text rather than JSON: PostgreSQL's
    JSONB reorders object keys, and the ETA's signature is over the canonical order of those keys, so
    a round trip through JSONB would invalidate a stored signature.
    """

    __tablename__ = "eta_submission"
    __table_args__ = (
        UniqueConstraint("tenant_id", "invoice_id", name="uq_eta_submission_invoice"),
    )

    tenant_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    invoice_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    environment: Mapped[str] = mapped_column(String(16), default="preprod")
    #: supplier | tenant — who the document says issued it. Recorded, because it decides who may sign.
    issuer_role: Mapped[str] = mapped_column(String(16), default="supplier")
    internal_id: Mapped[str] = mapped_column(String(60), default="")
    #: draft | invalid | ready | submitted | valid | invalid_document | rejected | cancelled | error
    status: Mapped[str] = mapped_column(String(24), default="draft")
    payload: Mapped[str] = mapped_column(Text, default="")
    payload_sha256: Mapped[str] = mapped_column(String(64), default="")
    signature: Mapped[str] = mapped_column(Text, default="")
    validation: Mapped[dict] = mapped_column(JSONVariant, default=dict)
    submission_uuid: Mapped[str] = mapped_column(String(40), default="")
    document_uuid: Mapped[str] = mapped_column(String(40), default="")
    long_id: Mapped[str] = mapped_column(String(60), default="")
    eta_status: Mapped[str] = mapped_column(String(24), default="")
    last_error: Mapped[str] = mapped_column(Text, default="")
    #: Why a human declared this tenant the issuer of the document. Required, and audited, when the
    #: document's source is a supplier invoice.
    justification: Mapped[str] = mapped_column(Text, default="")
    submitted_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_checked_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    created_by: Mapped[str | None] = mapped_column(String(36))


class IdempotencyKey(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "idempotency_key"
    __table_args__ = (UniqueConstraint("tenant_id", "key", "endpoint", name="uq_idem"),)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    key: Mapped[str] = mapped_column(String(120))
    endpoint: Mapped[str] = mapped_column(String(160))
    request_hash: Mapped[str] = mapped_column(String(64), default="")
    status_code: Mapped[int] = mapped_column(Integer, default=200)
    response: Mapped[dict] = mapped_column(JSONVariant, default=dict)


class TenantEmailConfig(Base, UUIDMixin, TimestampMixin):
    """The tenant's own sender: its mailbox on its own domain, and how it authenticates.

    One row per tenant. The secret is stored encrypted with the tenant's data key (the same mechanism
    the rest of the product uses) and never in plain text; `auth_type` says whether it is a password
    (an app password) or an OAuth2 refresh token, because Microsoft 365 refuses basic SMTP auth.
    """

    __tablename__ = "tenant_email_config"
    tenant_id: Mapped[str] = mapped_column(String(36), unique=True, index=True)
    host: Mapped[str] = mapped_column(String(255), default="")
    port: Mapped[int] = mapped_column(Integer, default=587)
    use_tls: Mapped[bool] = mapped_column(Boolean, default=True)
    from_address: Mapped[str] = mapped_column(String(255), default="")
    from_name: Mapped[str] = mapped_column(String(160), default="")
    reply_to: Mapped[str] = mapped_column(String(255), default="")
    username: Mapped[str] = mapped_column(String(255), default="")
    auth_type: Mapped[str] = mapped_column(String(16), default="password")  # password | oauth2
    secret_ciphertext: Mapped[str] = mapped_column(Text, default="")
    secret_key_id: Mapped[str] = mapped_column(String(64), default="")
    oauth_tenant_id: Mapped[str] = mapped_column(String(120), default="")
    oauth_client_id: Mapped[str] = mapped_column(String(120), default="")
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    last_test_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_test_result: Mapped[str] = mapped_column(String(400), default="")


class OutboxEvent(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "outbox_event"
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    topic: Mapped[str] = mapped_column(String(80), index=True)
    payload: Mapped[dict] = mapped_column(JSONVariant, default=dict)
    status: Mapped[str] = mapped_column(String(20), default="pending")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    available_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    published_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_error: Mapped[str] = mapped_column(String(400), default="")


class RetentionPolicy(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "retention_policy"
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    entity: Mapped[str] = mapped_column(String(60))
    retain_days: Mapped[int] = mapped_column(Integer, default=2555)
    notes: Mapped[str] = mapped_column(String(255), default="")


class DataErasureRequest(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "data_erasure_request"
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    subject_email: Mapped[str] = mapped_column(String(255))
    subject_type: Mapped[str] = mapped_column(String(20), default="contact")
    status: Mapped[str] = mapped_column(String(24), default="pending")
    requested_at: Mapped[datetime] = mapped_column(UTCDateTime)
    due_at: Mapped[datetime] = mapped_column(UTCDateTime)
    completed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    notes: Mapped[str] = mapped_column(Text, default="")


class DiscoveryJob(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "discovery_job"
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    query: Mapped[str] = mapped_column(String(300))
    category_code: Mapped[str | None] = mapped_column(String(60))
    country: Mapped[str] = mapped_column(String(2), default="EG")
    provider: Mapped[str] = mapped_column(String(40), default="fake")
    status: Mapped[str] = mapped_column(String(24), default="running")
    max_results: Mapped[int] = mapped_column(Integer, default=24)
    found_count: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str] = mapped_column(String(400), default="")
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    requested_by: Mapped[str | None] = mapped_column(String(36))


class DiscoveryCandidate(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "discovery_candidate"
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    job_id: Mapped[str] = mapped_column(String(36), index=True)
    name: Mapped[str] = mapped_column(String(240))
    name_ar: Mapped[str] = mapped_column(String(240), default="")
    website: Mapped[str] = mapped_column(String(300), default="")
    domain: Mapped[str] = mapped_column(String(160), default="")
    country: Mapped[str] = mapped_column(String(2), default="EG")
    city: Mapped[str] = mapped_column(String(120), default="")
    contact_email: Mapped[str] = mapped_column(String(255), default="")
    contact_phone: Mapped[str] = mapped_column(String(64), default="")
    source_url: Mapped[str] = mapped_column(String(500), default="")
    confidence: Mapped[float] = mapped_column(Numeric(5, 4), default=0.5)
    cluster_key: Mapped[str] = mapped_column(String(160), default="")
    dedup_status: Mapped[str] = mapped_column(String(20), default="novel")
    status: Mapped[str] = mapped_column(String(20), default="pending")
    supplier_id: Mapped[str | None] = mapped_column(String(36))
    evidence: Mapped[dict] = mapped_column(JSONVariant, default=dict)


class SupplierPortalToken(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "supplier_portal_token"
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    supplier_id: Mapped[str] = mapped_column(String(36), index=True)
    token: Mapped[str] = mapped_column(String(120), unique=True)
    purpose: Mapped[str] = mapped_column(String(24), default="profile")
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime)
    used_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    submitted: Mapped[dict] = mapped_column(JSONVariant, default=dict)


class CountryCallPolicy(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "country_call_policy"
    country: Mapped[str] = mapped_column(String(2), unique=True)
    allowed_hours_start: Mapped[int] = mapped_column(Integer, default=9)
    allowed_hours_end: Mapped[int] = mapped_column(Integer, default=18)
    recording_consent_mode: Mapped[str] = mapped_column(String(20), default="explicit")
    disclosure_text_en: Mapped[str] = mapped_column(Text, default="")
    disclosure_text_ar: Mapped[str] = mapped_column(Text, default="")
    max_call_seconds: Mapped[int] = mapped_column(Integer, default=480)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


# convenience relationship-free registry for tests/introspection
ALL_MODELS = [
    Tenant, User, Role, RolePermission, UserRoleAssignment, RefreshSession, ApiKey, ApprovalLimit,
    Plant, TaxonomyNode, Category, Item, UnitConversion, Supplier, SupplierContact,
    SupplierCertification, SupplierFlag, SupplierRatingHistory, PurchaseRequisition, PRLine, RFQ,
    RFQLine, RFQSupplier, MessageTemplate, WebFormToken, ClarificationQuestion, MessageThread,
    ChannelMessage, Attachment, ExtractionResult, ExtractedField, VoiceCall, OptInRegistry, FxRate,
    LandedCostComponent, Offer, OfferLine, PriceHistory, BenchmarkPrice, NegotiationPolicy,
    NegotiationRound, NegotiationMessage, ApprovalChain, ApprovalStep, Approval, PurchaseOrder,
    GoodsReceipt, SupplierInvoice, SupplierLedgerEntry, AgentRun, AgentStep, ToolCall, AuditLog,
    Notification, Comment, SavedView, Plan, Subscription,
    UsageEvent, Invoice, LlmProviderConfig, IntegrationConfig, IdempotencyKey, OutboxEvent,
    RetentionPolicy, DataErasureRequest, DiscoveryJob, DiscoveryCandidate, SupplierPortalToken,
    CountryCallPolicy, ChannelEvent, VoiceCallTurn, AssistantSession, AssistantTurn,
]


# ---------------------------------------------------------------- composite performance indexes
# Declared here so `alembic check` (model drift) stays clean: migration 0011 creates the same
# indexes for keyset pagination and hot lookups (NFR-PERF-1).
_COMPOSITE_INDEXES = [
    ("ix_rfq_tenant_status_created", RFQ, ["tenant_id", "status", "created_at"]),
    ("ix_pr_tenant_status_created", PurchaseRequisition, ["tenant_id", "status", "created_at"]),
    ("ix_offer_rfq_tco", Offer, ["rfq_id", "tco_total"]),
    ("ix_offer_supplier_created", Offer, ["supplier_id", "created_at"]),
    ("ix_price_history_item_observed", PriceHistory, ["tenant_id", "item_key", "observed_at"]),
    ("ix_channel_message_rfq_created", ChannelMessage, ["rfq_id", "created_at"]),
    ("ix_audit_tenant_created", AuditLog, ["tenant_id", "created_at"]),
    ("ix_usage_tenant_kind_occurred", UsageEvent, ["tenant_id", "kind", "occurred_at"]),
    ("ix_notification_user_unread", Notification, ["user_id", "read_at"]),
    ("ix_goods_receipt_po_received", GoodsReceipt, ["po_id", "received_at"]),
    ("ix_supplier_invoice_po_status", SupplierInvoice, ["po_id", "status"]),
    ("ix_ledger_supplier_entry", SupplierLedgerEntry, ["tenant_id", "supplier_id", "entry_date"]),
    ("ix_channel_event_tenant_created", ChannelEvent, ["tenant_id", "created_at"]),
    ("ix_channel_message_thread_created", ChannelMessage, ["thread_id", "created_at"]),
]
for _name, _model, _columns in _COMPOSITE_INDEXES:
    Index(_name, *[_model.__table__.c[col] for col in _columns])
