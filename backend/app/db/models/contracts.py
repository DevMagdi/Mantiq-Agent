"""Contract management and price agreements (design phase, migration 0040).

Two objects, deliberately not one:

* ``Contract`` is an agreement between the tenant and one supplier with a period, a ceiling and
  terms. What procurement calls a framework agreement or a blanket order lives here.
* ``PriceAgreement`` is what something costs from a supplier over a window of time. It may hang off
  a contract, or stand alone as a supplier rate card with no contract behind it at all.

They are separate because they are renewed, approved and audited on different rhythms. A rate card
outlives the contract that introduced it, and a services contract carries no item prices.

Nothing in this module is reachable by the agent tool layer: an agreement is signed by a human and a
price is committed by a human. ``app.services.policy_engine`` already refuses ``sign_contract`` as an
intent, and the tables here are the ones a signature produces, not a place an agent writes.

The tables follow the conventions the rest of the schema already uses: string ids, ``tenant_id`` on
every row with a forced RLS policy (migration 0040), no database-level foreign keys (integrity is
enforced in the service layer, as it is everywhere else in this codebase), a per-tenant unique
document code allocated by ``services.common.next_code``, and money as ``Numeric(18, 4)``.
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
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
    utcnow,
)

#: Contract kinds. `framework` is a period-and-ceiling agreement released by call-offs; `blanket` is
#: the same thing with a schedule of deliveries agreed up front; `one_off` is a single engagement with
#: a period (a construction package, an installation); `service` is a retainer with no item prices.
CONTRACT_KINDS = ("framework", "blanket", "one_off", "service")

#: `signed` is not a status. The product does not sign, so a contract becomes `active` when a named
#: human records the activation and the signed document's hash, and never before.
CONTRACT_STATUSES = ("draft", "in_review", "active", "expiring", "terminated", "expired", "superseded")

#: What a purchase order does when its price disagrees with the agreed price beyond tolerance.
PRICE_VARIANCE_POLICIES = ("block", "warn", "approve")

PRICE_AGREEMENT_KINDS = ("rate_card", "fixed_price", "index_linked", "discount")
PRICE_AGREEMENT_STATUSES = ("draft", "active", "expired", "terminated", "superseded")

CALL_OFF_STATUSES = ("draft", "pending_approval", "approved", "ordered", "rejected", "cancelled")

#: `release` draws on the ceiling, `unrelease` gives back what a cancelled order held. There is no
#: `adjust`: the ceiling itself is `contract.value`, changed only by an amendment, so a third kind
#: would either double count against a header that already holds the current value or need a negative
#: row, which a ledger of positive movements cannot carry.
CONTRACT_LEDGER_KINDS = ("release", "unrelease")


def money() -> Numeric:
    return Numeric(18, 4)


def qty() -> Numeric:
    return Numeric(18, 6)


class Contract(Base, UUIDMixin, AuditMixin, TenantMixin):
    """The agreement: parties, period, ceiling, terms, and the evidence that it was signed."""

    __tablename__ = "contract"
    __table_args__ = (
        UniqueConstraint("tenant_id", "code", name="uq_contract_tenant_code"),
        CheckConstraint("end_date > start_date", name="ck_contract_period"),
        CheckConstraint("value >= 0", name="ck_contract_value"),
        Index("ix_contract_tenant_status_end", "tenant_id", "status", "end_date"),
        Index("ix_contract_supplier", "tenant_id", "supplier_id", "end_date"),
    )
    code: Mapped[str] = mapped_column(String(40), index=True)  # CTR-YYYY-NNNNN
    title: Mapped[str] = mapped_column(String(240))
    title_ar: Mapped[str] = mapped_column(String(240), default="")
    kind: Mapped[str] = mapped_column(String(20), default="framework")
    status: Mapped[str] = mapped_column(String(24), default="draft", index=True)
    #: No single-column index: `ix_contract_supplier` (tenant, supplier, end_date) answers the
    #: supplier question, and a second index on the same leading column would only cost writes.
    supplier_id: Mapped[str] = mapped_column(String(36))
    # The counterparty as it was named on the paper. A supplier record is master data and can be
    # renamed or merged; a signed contract cannot. These three columns are the frozen name.
    counterparty_legal_name: Mapped[str] = mapped_column(String(240), default="")
    counterparty_registration: Mapped[str] = mapped_column(String(80), default="")
    buyer_entity: Mapped[str] = mapped_column(String(240), default="")
    plant_id: Mapped[str | None] = mapped_column(String(36))
    currency: Mapped[str] = mapped_column(String(3), default="EGP")
    #: The contracted ceiling, net of tax, in `currency`. Zero is legal: a service contract with no
    #: ceiling is a terms document, and its call-offs are bounded by nothing but approval.
    value: Mapped[Decimal] = mapped_column(money(), default=Decimal("0"))
    #: A contract runs to a calendar day. Storing a timestamp would move the boundary for a tenant
    #: east of UTC: 2027-03-31T00:00Z is already 1 April in Cairo, and a call-off placed on the last
    #: afternoon of the contract would be refused a day early.
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date] = mapped_column(Date)
    notice_days: Mapped[int] = mapped_column(Integer, default=60)
    renewal_mode: Mapped[str] = mapped_column(String(16), default="manual")  # manual|auto_renew|none
    price_variance_policy: Mapped[str] = mapped_column(String(12), default="approve")
    #: Null falls back to `tenant.settings["contract_price_tolerance_pct"]` (default 0.5), the same
    #: shape as the invoice tolerance in `services/invoicing.py`.
    price_tolerance_pct: Mapped[Decimal | None] = mapped_column(Numeric(6, 4))
    allow_call_off: Mapped[bool] = mapped_column(Boolean, default=True)
    #: Null falls back to `tenant.settings["contract_calloff_requires_approval"]`, whose default is
    #: on: a release goes through the delegation of authority like any other commitment.
    call_off_requires_approval: Mapped[bool | None] = mapped_column(Boolean)
    owner_id: Mapped[str | None] = mapped_column(String(36))
    terms: Mapped[dict] = mapped_column(JSONVariant, default=dict)
    signed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    signature_reference: Mapped[str] = mapped_column(String(160), default="")
    #: sha256 of the signed document in `contract_document`. Activation is refused without it: a
    #: contract row with no paper behind it is a spreadsheet row, and the audit chain has to cover
    #: the identity of the document, not only the row.
    document_hash: Mapped[str] = mapped_column(String(64), default="")
    activated_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    activated_by: Mapped[str | None] = mapped_column(String(36))
    terminated_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    terminated_by: Mapped[str | None] = mapped_column(String(36))
    termination_reason: Mapped[str] = mapped_column(Text, default="")
    #: A renewal is a new contract that points back at the one it replaced. The old row is never
    #: re-dated: an expired contract that silently grew a new end date destroys the history the
    #: spend report and the audit package read.
    renewed_from_id: Mapped[str | None] = mapped_column(String(36), index=True)
    notes: Mapped[str] = mapped_column(Text, default="")


class ContractLine(Base, UUIDMixin, AuditMixin, TenantMixin):
    """What the agreement committed to buy. Quantity ceilings are optional, value ceilings are not."""

    __tablename__ = "contract_line"
    __table_args__ = (
        UniqueConstraint("contract_id", "line_no", name="uq_contract_line_no"),
        CheckConstraint("over_release_pct >= 0", name="ck_contract_line_over_release"),
        Index("ix_contract_line_item_key_norm", "tenant_id", "item_key_norm"),
    )
    contract_id: Mapped[str] = mapped_column(String(36), index=True)
    line_no: Mapped[int] = mapped_column(Integer)
    item_id: Mapped[str | None] = mapped_column(String(36))
    #: The same key shape `price_history` uses, so a contracted price and an observed price can be
    #: compared without an item master that this product does not yet have a screen for.
    #: `benchmark_price` still carries the raw key compared by exact equality and is not part of this
    #: comparison: it is a benchmark series, not a contract price.
    item_key: Mapped[str] = mapped_column(String(200), default="", index=True)
    #: The canonical form (`services/numbers.normalise_item_key`: truncate to 120, Arabic-Indic digits
    #: to ASCII, casefold, collapse non-word runs, split digit runs from letter runs), and the only key
    #: a price comparison joins on.
    #: `item_key` is the string as it was written; this is the string as it is matched.
    item_key_norm: Mapped[str] = mapped_column(String(200), default="")
    #: True when the raw key was longer than the 120-character cap, so `item_key_norm` is a
    #: truncation. A capped key is not an exact identifier and resolution never treats it as one.
    item_key_capped: Mapped[bool] = mapped_column(Boolean, default=False)
    category_code: Mapped[str | None] = mapped_column(String(60))
    taxonomy_code: Mapped[str | None] = mapped_column(String(20))
    description: Mapped[str] = mapped_column(String(400))
    description_ar: Mapped[str] = mapped_column(String(400), default="")
    uom: Mapped[str] = mapped_column(String(16), default="pcs")
    target_quantity: Mapped[Decimal | None] = mapped_column(qty())
    target_value: Mapped[Decimal | None] = mapped_column(money())
    #: How far past `target_quantity` a call-off may go before it is refused. Zero by default: an
    #: agreement is a ceiling, and a buyer who needs more raises an amendment, which is a decision.
    over_release_pct: Mapped[Decimal] = mapped_column(Numeric(6, 4), default=Decimal("0"))
    notes: Mapped[str] = mapped_column(String(400), default="")


class PriceAgreement(Base, UUIDMixin, AuditMixin, TenantMixin):
    """What a supplier charges over a window. Stands alone, or under a contract."""

    __tablename__ = "price_agreement"
    __table_args__ = (
        UniqueConstraint("tenant_id", "code", name="uq_price_agreement_tenant_code"),
        CheckConstraint("valid_to IS NULL OR valid_to > valid_from", name="ck_price_agreement_window"),
        Index("ix_price_agreement_supplier_status", "tenant_id", "supplier_id", "status"),
    )
    code: Mapped[str] = mapped_column(String(40), index=True)  # PA-YYYY-NNNNN
    #: Null means a standalone rate card. Not a link table: one nullable column is one resolution
    #: path, and a join table would let the same fact be expressed two ways.
    contract_id: Mapped[str | None] = mapped_column(String(36), index=True)
    #: Indexed through `ix_price_agreement_supplier_status`, which always carries the tenant.
    supplier_id: Mapped[str] = mapped_column(String(36))
    title: Mapped[str] = mapped_column(String(240))
    currency: Mapped[str] = mapped_column(String(3), default="EGP")
    kind: Mapped[str] = mapped_column(String(20), default="rate_card")
    status: Mapped[str] = mapped_column(String(20), default="draft", index=True)
    valid_from: Mapped[date] = mapped_column(Date)
    valid_to: Mapped[date | None] = mapped_column(Date)
    #: `index_linked` records the reference and the base value it was struck at. Repricing on an
    #: index move is not built: the row says what the price was and what it was tied to, and a human
    #: raises the next agreement. See the ADR, open question 3.
    index_reference: Mapped[str] = mapped_column(String(120), default="")
    index_base_value: Mapped[Decimal | None] = mapped_column(Numeric(24, 6))
    notes: Mapped[str] = mapped_column(Text, default="")


class PriceAgreementLine(Base, UUIDMixin, TimestampMixin):
    """One agreed unit price, optionally tiered by quantity, for one item or one category."""

    __tablename__ = "price_agreement_line"
    __table_args__ = (
        # `min_qty` is NOT NULL and defaults to 0 so this constraint is real: with a nullable tier
        # start, PostgreSQL treats every NULL as distinct and two prices for the same item at the
        # same tier would both insert.
        UniqueConstraint("price_agreement_id", "item_key_norm", "raw_key_digest", "min_qty",
                         name="uq_price_agreement_line_tier"),
        CheckConstraint("unit_price >= 0", name="ck_price_agreement_line_price"),
        CheckConstraint("max_qty IS NULL OR max_qty >= min_qty", name="ck_price_agreement_line_tier"),
        Index("ix_price_agreement_line_item", "tenant_id", "item_key_norm"),
        Index("ix_price_agreement_line_category", "tenant_id", "category_code"),
    )
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    price_agreement_id: Mapped[str] = mapped_column(String(36), index=True)
    #: The contract line this price belongs to, when it belongs to one. Without this link a quantity
    #: ceiling has nothing to measure a release against. Nullable and **not** enforced: the service
    #: sets it when a line is created under a contract, and a standalone rate card leaves it null. The
    #: call-off's JSON lines carry `contract_line_id` as well, so the two have to be kept in step by
    #: `services/contracts`, which is a service guarantee and is listed as one.
    contract_line_id: Mapped[str | None] = mapped_column(String(36), index=True)
    line_no: Mapped[int] = mapped_column(Integer)
    item_id: Mapped[str | None] = mapped_column(String(36))
    item_key: Mapped[str] = mapped_column(String(200), default="")
    item_key_norm: Mapped[str] = mapped_column(String(200), default="")
    #: True when the raw key was longer than the 120-character cap. Resolution reads this flag *and*
    #: computes the cap on the incoming description, because a requisition line stores neither.
    item_key_capped: Mapped[bool] = mapped_column(Boolean, default=False)
    #: A digest of the **raw** key, part of the tier key, and **empty unless the key is capped**. Two
    #: truncated descriptions can then both exist on one rate card, while "Rebar 12mm B420D" and
    #: "rebar, 12 mm b420d" still collide on the normalised key and are refused as duplicates. Of the
    #: raw key, not the norm: two capped descriptions normalise to the same key, so a digest of the
    #: norm would be equal for both and the constraint would refuse the second line again.
    raw_key_digest: Mapped[str] = mapped_column(String(32), default="")
    category_code: Mapped[str | None] = mapped_column(String(60))
    description: Mapped[str] = mapped_column(String(400), default="")
    uom: Mapped[str] = mapped_column(String(16), default="pcs")
    unit_price: Mapped[Decimal] = mapped_column(money(), default=Decimal("0"))
    currency: Mapped[str] = mapped_column(String(3), default="EGP")
    discount_pct: Mapped[Decimal | None] = mapped_column(Numeric(6, 4))
    min_qty: Mapped[Decimal] = mapped_column(qty(), default=Decimal("0"))
    max_qty: Mapped[Decimal | None] = mapped_column(qty())
    moq: Mapped[Decimal | None] = mapped_column(qty())
    lead_time_days: Mapped[int | None] = mapped_column(Integer)
    #: A line-level window overrides the agreement's, so a single price can lapse mid-term.
    valid_from: Mapped[date | None] = mapped_column(Date)
    valid_to: Mapped[date | None] = mapped_column(Date)
    notes: Mapped[str] = mapped_column(String(400), default="")


class ContractCallOff(Base, UUIDMixin, AuditMixin, TenantMixin):
    """A release against a contract: the document a buyer raises instead of an RFQ."""

    __tablename__ = "contract_call_off"
    __table_args__ = (
        UniqueConstraint("tenant_id", "code", name="uq_contract_call_off_tenant_code"),
        CheckConstraint("amount >= 0", name="ck_contract_call_off_amount"),
        Index("ix_contract_call_off_contract_status", "contract_id", "status"),
    )
    code: Mapped[str] = mapped_column(String(40), index=True)  # CO-YYYY-NNNNN
    contract_id: Mapped[str] = mapped_column(String(36), index=True)
    #: A call-off usually exists because somebody needed something, so it keeps the requisition it
    #: answers. Nullable: a blanket order is released against a schedule, not a request.
    pr_id: Mapped[str | None] = mapped_column(String(36), index=True)
    requested_by: Mapped[str | None] = mapped_column(String(36))
    plant_id: Mapped[str | None] = mapped_column(String(36))
    cost_center_id: Mapped[str | None] = mapped_column(String(36), index=True)
    currency: Mapped[str] = mapped_column(String(3), default="EGP")
    amount: Mapped[Decimal] = mapped_column(money(), default=Decimal("0"))
    status: Mapped[str] = mapped_column(String(24), default="draft", index=True)
    needed_by: Mapped[datetime | None] = mapped_column(UTCDateTime)
    delivery_location: Mapped[str] = mapped_column(String(160), default="")
    #: Same shape as `purchase_order.lines`: the priced lines as issued, with the agreement line and
    #: the agreed price snapshotted on each one so a later amendment cannot rewrite what was bought.
    lines: Mapped[list] = mapped_column(JSONVariant, default=list)
    approval_id: Mapped[str | None] = mapped_column(String(36))
    approved_by: Mapped[str | None] = mapped_column(String(36))
    approved_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    po_id: Mapped[str | None] = mapped_column(String(36), index=True)
    #: The call-off this one replaces. A correction is a new call-off and a new order, and without
    #: this link the trail is a release, an unrelease and an unrelated document.
    supersedes_call_off_id: Mapped[str | None] = mapped_column(String(36), index=True)
    notes: Mapped[str] = mapped_column(Text, default="")


class ContractLedger(Base, UUIDMixin, TenantMixin):
    """Append-only movement against a contract ceiling. No update path, no delete path, ever.

    Remaining value is never stored on the contract: it is the sum of this table, so the number on a
    screen and the rows that justify it cannot drift, exactly as `budget_ledger_entry` does it.
    """

    __tablename__ = "contract_ledger"
    __table_args__ = (
        # One movement of each kind per referenced document: the database backstop for the
        # service-level guard `services/budget.py` uses, so a retried issue cannot release twice.
        UniqueConstraint("tenant_id", "contract_id", "kind", "ref_type", "ref_id",
                         name="uq_contract_ledger_movement"),
        CheckConstraint("amount > 0", name="ck_contract_ledger_amount"),
        # A quantity movement against no line counts against no ceiling at all. The line stays
        # nullable for a value-only release; this refuses a quantity with nowhere to go.
        CheckConstraint("quantity IS NULL OR contract_line_id IS NOT NULL",
                        name="ck_contract_ledger_quantity_line"),
        Index("ix_contract_ledger_contract_created", "contract_id", "created_at"),
        Index("ix_contract_ledger_ref", "ref_type", "ref_id"),
    )
    contract_id: Mapped[str] = mapped_column(String(36), index=True)
    contract_line_id: Mapped[str | None] = mapped_column(String(36), index=True)
    kind: Mapped[str] = mapped_column(String(16))
    #: No default. `CHECK (amount > 0)` is the rule, so a default of zero would turn a construction
    #: error into an IntegrityError at flush, where the traceback points at the session rather than
    #: at the caller that forgot to pass an amount.
    amount: Mapped[Decimal] = mapped_column(money())
    currency: Mapped[str] = mapped_column(String(3), default="EGP")
    #: The rate actually used, so a later FX move cannot rewrite what a release cost on the day.
    rate_to_base: Mapped[Decimal] = mapped_column(Numeric(24, 10), default=Decimal("1"))
    amount_base: Mapped[Decimal] = mapped_column(money(), default=Decimal("0"))
    quantity: Mapped[Decimal | None] = mapped_column(qty())
    ref_type: Mapped[str] = mapped_column(String(24), default="")  # purchase_order|call_off|amendment
    ref_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    actor_type: Mapped[str] = mapped_column(String(16), default="system")  # user|system
    actor_id: Mapped[str | None] = mapped_column(String(36))
    reason: Mapped[str] = mapped_column(String(400), default="")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class ContractAmendment(Base, UUIDMixin, TenantMixin):
    """A signed change to a live contract, recorded as a new row rather than an edit."""

    __tablename__ = "contract_amendment"
    __table_args__ = (UniqueConstraint("contract_id", "amendment_no", name="uq_contract_amendment_no"),)
    contract_id: Mapped[str] = mapped_column(String(36), index=True)
    amendment_no: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(16))  # value|period|terms|scope|termination
    effective_from: Mapped[date] = mapped_column(Date)
    reason: Mapped[str] = mapped_column(String(400), default="")
    before: Mapped[dict] = mapped_column(JSONVariant, default=dict)
    after: Mapped[dict] = mapped_column(JSONVariant, default=dict)
    document_id: Mapped[str | None] = mapped_column(String(36))
    #: An amendment that raises the ceiling, extends the period or widens the scope commits exposure,
    #: so it carries the approval that authorised it. The person who raised it cannot approve it.
    approval_id: Mapped[str | None] = mapped_column(String(36), index=True)
    status: Mapped[str] = mapped_column(String(16), default="draft")
    approved_by: Mapped[str | None] = mapped_column(String(36))
    approved_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    created_by: Mapped[str | None] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class ContractDocument(Base, UUIDMixin, TimestampMixin, TenantMixin):
    """The paper: the signed contract, its amendments, annexes and the termination notice."""

    __tablename__ = "contract_document"
    contract_id: Mapped[str] = mapped_column(String(36), index=True)
    kind: Mapped[str] = mapped_column(String(24), default="signed_contract")
    filename: Mapped[str] = mapped_column(String(255), default="")
    mime: Mapped[str] = mapped_column(String(120), default="")
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    storage_key: Mapped[str] = mapped_column(String(300), default="")
    #: Hashed on upload and copied into `contract.document_hash` at activation, so the hash the audit
    #: row carries is the hash of the file a human signed.
    sha256: Mapped[str] = mapped_column(String(64), default="", index=True)
    uploaded_by: Mapped[str | None] = mapped_column(String(36))


class ContractAlertLog(Base, UUIDMixin, TenantMixin):
    """One row per alert actually raised, so a re-run of the daily job cannot spam the same person.

    The unique constraint is the idempotency key. Without it, a worker that restarts twice in an
    afternoon sends three copies of "the contract expires in 60 days" and the buyer stops reading
    them, which is how a renewal gets missed.
    """

    __tablename__ = "contract_alert_log"
    __table_args__ = (
        # NULLS NOT DISTINCT: contract-level alerts carry no line, and the default NULL handling
        # would let every one of them share a key without ever colliding.
        UniqueConstraint("tenant_id", "contract_id", "contract_line_id", "kind", "threshold",
                         name="uq_contract_alert", postgresql_nulls_not_distinct=True),
    )
    contract_id: Mapped[str] = mapped_column(String(36), index=True)
    #: Part of the key: five lines crossing 80 percent are five alerts, not one and four collisions.
    contract_line_id: Mapped[str | None] = mapped_column(String(36), index=True)
    kind: Mapped[str] = mapped_column(String(32))
    threshold: Mapped[str] = mapped_column(String(24), default="")
    sent_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    notified_user_id: Mapped[str | None] = mapped_column(String(36))
    detail: Mapped[dict] = mapped_column(JSONVariant, default=dict)


CONTRACT_MODELS = [
    Contract,
    ContractLine,
    PriceAgreement,
    PriceAgreementLine,
    ContractCallOff,
    ContractLedger,
    ContractAmendment,
    ContractDocument,
    ContractAlertLog,
]
