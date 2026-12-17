"""contract management and price agreements (schema only)

Revision ID: 0040_contracts
Revises: 0038_audit_chain_unique  (PROVISIONAL, see below)
Create Date: 2026-12-17 00:00:00

PROVISIONAL PARENT. This revision is 0040 because the seven pre-demo fixes take 0039 and land
first. The fixes branch had not landed when this file was written, so its revision id is not known
here and `down_revision` still names `0038_audit_chain_unique`. The two are siblings until that id
arrives, and then this file takes it: one line, the literal below. A placeholder id was not used
on purpose: alembic refuses to build a graph with a parent that does not exist, `conftest.py`
migrates at import, and the whole suite would error before it asserted anything, which is the failure
`tests/test_migrations_graph.py` exists to prevent. The migration graph test fails loudly on two
heads, so the re-parent cannot be forgotten quietly.

Additive. Nine new tables and six nullable columns on three existing ones, plus one normalised
key column on `price_history` that is backfilled. Nothing else is backfilled: a contract is a
document that did not exist in this database before, and a fabricated one would be a legal record
with no paper behind it.

What this revision changes about existing rows:

* ``purchase_order.rfq_id`` and ``approval.rfq_id`` stop being NOT NULL. A call-off against a
  contract produces an order and an approval, and neither has an RFQ: the competition happened when
  the agreement was awarded, once, months earlier. The alternative was to fabricate an internal RFQ
  with one offer for every call-off, which would put fake competitions on the RFQ board, in the
  comparison screen and in the savings report, and an auditor reading that trail would be reading a
  fiction. Existing rows are unaffected: they all have an RFQ.
* ``purchase_requisition`` gains ``contract_id`` and ``price_agreement_line_id`` so a need can be
  declared against an agreement, which is what turns the target price on a requisition line from a
  number a human typed into the agreed price.
* ``price_history.item_key_norm`` is added and backfilled. ``item_key`` is the first RFQ line's
  description truncated to 120 characters, compared by exact equality; a normalised contract key
  agrees with a raw history key only where normalisation changes nothing, so the two part company as
  soon as the description carries punctuation or a unit written against the number. Measured: a
  178-character comma-separated specification did not match before this change and does now; a
  125-character description and its prefix already agreed. The comparison returning empty reads as
  "no samples" rather than as an error, which is why the failure was invisible. The backfill truncates
  first and then normalises, the order the service must use, so both sides of the join compute from
  the same prefix. ``item_key`` is left exactly as it is: it is the observed string, and rewriting
  history is not this revision's job. ``item_key_capped`` records that the raw key exceeded the cap,
  because a truncated key is not an identifier and resolution must not treat it as one.

The invariant "an order and an approval come from an RFQ or from a call-off, never from neither" is
a CHECK constraint on both tables, added inside the ``batch_alter_table`` blocks this revision needs
anyway for the NOT NULL relaxation, so it costs nothing extra on SQLite and is a plain
``ALTER TABLE ... ADD CONSTRAINT`` on PostgreSQL.

Row level security: every table here gets the same forced policy migration 0010 established and 0019
and 0031 extended, through the loop 0031 uses. ``contract_ledger``, ``contract_amendment`` and
``contract_alert_log`` also have UPDATE and DELETE revoked from the application role: they are
append-only records, the same way ``journal_line`` and ``audit_log`` are. A ledger a buyer can edit
is not a ledger, and an amendment that can be rewritten is not an amendment.
"""
from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0040_contracts"
# A literal, not a named constant: `tests/test_migrations_graph.py` reads `down_revision` from the
# syntax tree without importing the module, which is what lets it report a broken graph before
# anything has been migrated.
down_revision: str | None = "0039_sanctions_not_configured"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

GUC = "NULLIF(current_setting('app.tenant_id', true), '')"
JSON = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")
MONEY = sa.Numeric(18, 4)
QTY = sa.Numeric(18, 6)
TS = sa.DateTime(timezone=True)

TABLES: tuple[str, ...] = (
    "contract",
    "contract_line",
    "price_agreement",
    "price_agreement_line",
    "contract_call_off",
    "contract_ledger",
    "contract_amendment",
    "contract_document",
    "contract_alert_log",
)

#: Append-only by design. The application role may insert and read, never change or remove.
APPEND_ONLY: tuple[str, ...] = ("contract_ledger", "contract_amendment", "contract_alert_log")

#: The key length the rest of the system uses for a price key (`services/extraction.py:646`).
ITEM_KEY_MAX = 120


def normalise_item_key(value: str | None) -> str:
    """The canonical form of an item key, shared by both sides of every price comparison.

    The raw string is truncated to 120 characters first, then casefolded, with every run of non-word
    characters collapsed to one space, digit runs split from letter runs, and trimmed.
    `app.services.contracts.normalise_item_key` must apply exactly this rule, in this order, and the
    build must add a test asserting the two agree, because a divergence makes every contract price
    look absent rather than wrong.
    """
    # Truncated first, then normalised, on both sides. `price_history.item_key` is cut to 120 raw
    # characters when it is written, so normalising a longer string here and a shorter one there
    # would compute the key from two different prefixes and the two would disagree: the silent
    # "no samples" result this column exists to prevent, arriving for exactly the long industrial
    # descriptions the feature is for.
    text = re.sub(r"[\W_]+", " ", (value or "")[:ITEM_KEY_MAX].casefold(), flags=re.UNICODE)
    # A digit run and a letter run are split apart, so "12mm" and "12 mm" are the same key and
    # "B420D" is the same as "b 420 d". Without this the two most common ways of writing the same
    # specification never match, which is the miss this whole column exists to avoid.
    text = re.sub(r"(?<=\d)(?=[^\d\s])|(?<=[^\d\s])(?=\d)", " ", text)
    return " ".join(text.split())[:ITEM_KEY_MAX]


def item_key_capped(value: str | None) -> bool:
    """Whether the raw key was longer than the cap, so its normalised form is a truncation.

    A capped key is not an exact identifier: two descriptions that agree for the first 120
    characters produce the same key and may be different items. Resolution sends a capped match to
    the buyer instead of treating it as an exact hit.
    """
    return len(value or "") > ITEM_KEY_MAX


def item_key_digest(value: str | None) -> str:
    """A short digest of the raw key, so two descriptions that share a truncated key can coexist.

    `uq_price_agreement_line_tier` includes it: without the digest, two hose assemblies identical to
    character 120 and different after it could not both exist on one rate card, and whichever did
    exist would be applied to the other as an exact match.
    """
    return hashlib.sha256((value or "").encode()).hexdigest()[:32]


def _audit_columns() -> list[sa.Column]:
    """`AuditMixin` + `TimestampMixin`, in the order 0022 writes them."""
    return [
        sa.Column("created_by", sa.String(36)),
        sa.Column("deleted_at", TS),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", TS, nullable=False),
        sa.Column("updated_at", TS, nullable=False),
    ]


def _stamp_columns() -> list[sa.Column]:
    return [sa.Column("created_at", TS, nullable=False), sa.Column("updated_at", TS, nullable=False)]


def upgrade() -> None:
    # ------------------------------------------------------------------ contracts
    op.create_table(
        "contract",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("code", sa.String(40), nullable=False),
        sa.Column("title", sa.String(240), nullable=False),
        sa.Column("title_ar", sa.String(240), nullable=False, server_default=""),
        sa.Column("kind", sa.String(20), nullable=False, server_default="framework"),
        sa.Column("status", sa.String(24), nullable=False, server_default="draft"),
        sa.Column("supplier_id", sa.String(36), nullable=False),
        sa.Column("counterparty_legal_name", sa.String(240), nullable=False, server_default=""),
        sa.Column("counterparty_registration", sa.String(80), nullable=False, server_default=""),
        sa.Column("buyer_entity", sa.String(240), nullable=False, server_default=""),
        sa.Column("plant_id", sa.String(36)),
        sa.Column("currency", sa.String(3), nullable=False, server_default="EGP"),
        sa.Column("value", MONEY, nullable=False, server_default="0"),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=False),
        sa.Column("notice_days", sa.Integer(), nullable=False, server_default="60"),
        sa.Column("renewal_mode", sa.String(16), nullable=False, server_default="manual"),
        sa.Column("price_variance_policy", sa.String(12), nullable=False, server_default="approve"),
        sa.Column("price_tolerance_pct", sa.Numeric(6, 4)),
        sa.Column("allow_call_off", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("call_off_requires_approval", sa.Boolean()),
        sa.Column("owner_id", sa.String(36)),
        sa.Column("terms", JSON, nullable=False),
        sa.Column("signed_at", TS),
        sa.Column("signature_reference", sa.String(160), nullable=False, server_default=""),
        sa.Column("document_hash", sa.String(64), nullable=False, server_default=""),
        sa.Column("activated_at", TS),
        sa.Column("activated_by", sa.String(36)),
        sa.Column("terminated_at", TS),
        sa.Column("terminated_by", sa.String(36)),
        sa.Column("termination_reason", sa.Text(), nullable=False, server_default=""),
        sa.Column("renewed_from_id", sa.String(36)),
        sa.Column("notes", sa.Text(), nullable=False, server_default=""),
        *_audit_columns(),
        sa.UniqueConstraint("tenant_id", "code", name="uq_contract_tenant_code"),
        sa.CheckConstraint("end_date > start_date", name="ck_contract_period"),
        sa.CheckConstraint("value >= 0", name="ck_contract_value"),
    )
    op.create_index("ix_contract_tenant_id", "contract", ["tenant_id"])
    op.create_index("ix_contract_code", "contract", ["code"])
    op.create_index("ix_contract_status", "contract", ["status"])
    op.create_index("ix_contract_renewed_from_id", "contract", ["renewed_from_id"])
    op.create_index("ix_contract_tenant_status_end", "contract", ["tenant_id", "status", "end_date"])
    op.create_index("ix_contract_supplier", "contract", ["tenant_id", "supplier_id", "end_date"])

    op.create_table(
        "contract_line",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("contract_id", sa.String(36), nullable=False),
        sa.Column("line_no", sa.Integer(), nullable=False),
        sa.Column("item_id", sa.String(36)),
        sa.Column("item_key", sa.String(200), nullable=False, server_default=""),
        sa.Column("item_key_norm", sa.String(200), nullable=False, server_default=""),
        sa.Column("item_key_capped", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("category_code", sa.String(60)),
        sa.Column("taxonomy_code", sa.String(20)),
        sa.Column("description", sa.String(400), nullable=False),
        sa.Column("description_ar", sa.String(400), nullable=False, server_default=""),
        sa.Column("uom", sa.String(16), nullable=False, server_default="pcs"),
        sa.Column("target_quantity", QTY),
        sa.Column("target_value", MONEY),
        sa.Column("over_release_pct", sa.Numeric(6, 4), nullable=False, server_default="0"),
        sa.Column("notes", sa.String(400), nullable=False, server_default=""),
        *_audit_columns(),
        sa.UniqueConstraint("contract_id", "line_no", name="uq_contract_line_no"),
        sa.CheckConstraint("over_release_pct >= 0", name="ck_contract_line_over_release"),
    )
    op.create_index("ix_contract_line_tenant_id", "contract_line", ["tenant_id"])
    op.create_index("ix_contract_line_contract_id", "contract_line", ["contract_id"])
    op.create_index("ix_contract_line_item_key", "contract_line", ["item_key"])
    op.create_index("ix_contract_line_item_key_norm", "contract_line", ["tenant_id", "item_key_norm"])

    # ------------------------------------------------------------------ price agreements
    op.create_table(
        "price_agreement",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("code", sa.String(40), nullable=False),
        sa.Column("contract_id", sa.String(36)),
        sa.Column("supplier_id", sa.String(36), nullable=False),
        sa.Column("title", sa.String(240), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False, server_default="EGP"),
        sa.Column("kind", sa.String(20), nullable=False, server_default="rate_card"),
        sa.Column("status", sa.String(20), nullable=False, server_default="draft"),
        sa.Column("valid_from", sa.Date(), nullable=False),
        sa.Column("valid_to", sa.Date()),
        sa.Column("index_reference", sa.String(120), nullable=False, server_default=""),
        sa.Column("index_base_value", sa.Numeric(24, 6)),
        sa.Column("notes", sa.Text(), nullable=False, server_default=""),
        *_audit_columns(),
        sa.UniqueConstraint("tenant_id", "code", name="uq_price_agreement_tenant_code"),
        sa.CheckConstraint("valid_to IS NULL OR valid_to > valid_from", name="ck_price_agreement_window"),
    )
    op.create_index("ix_price_agreement_tenant_id", "price_agreement", ["tenant_id"])
    op.create_index("ix_price_agreement_code", "price_agreement", ["code"])
    op.create_index("ix_price_agreement_contract_id", "price_agreement", ["contract_id"])
    op.create_index("ix_price_agreement_status", "price_agreement", ["status"])
    op.create_index("ix_price_agreement_supplier_status", "price_agreement",
                    ["tenant_id", "supplier_id", "status"])

    op.create_table(
        "price_agreement_line",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("price_agreement_id", sa.String(36), nullable=False),
        # The contract line this price belongs to, when it belongs to one. Without this link a
        # quantity ceiling has nothing to measure a release against.
        sa.Column("contract_line_id", sa.String(36)),
        sa.Column("line_no", sa.Integer(), nullable=False),
        sa.Column("item_id", sa.String(36)),
        sa.Column("item_key", sa.String(200), nullable=False, server_default=""),
        sa.Column("item_key_norm", sa.String(200), nullable=False, server_default=""),
        sa.Column("item_key_capped", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("item_key_digest", sa.String(32), nullable=False, server_default=""),
        sa.Column("category_code", sa.String(60)),
        sa.Column("description", sa.String(400), nullable=False, server_default=""),
        sa.Column("uom", sa.String(16), nullable=False, server_default="pcs"),
        sa.Column("unit_price", MONEY, nullable=False, server_default="0"),
        sa.Column("currency", sa.String(3), nullable=False, server_default="EGP"),
        sa.Column("discount_pct", sa.Numeric(6, 4)),
        sa.Column("min_qty", QTY, nullable=False, server_default="0"),
        sa.Column("max_qty", QTY),
        sa.Column("moq", QTY),
        sa.Column("lead_time_days", sa.Integer()),
        sa.Column("valid_from", sa.Date()),
        sa.Column("valid_to", sa.Date()),
        sa.Column("notes", sa.String(400), nullable=False, server_default=""),
        *_stamp_columns(),
        # The digest is in the key so two descriptions that share a truncated key can both exist;
        # without it the second is refused and the first is applied to it as an exact match.
        sa.UniqueConstraint("price_agreement_id", "item_key_norm", "item_key_digest", "min_qty",
                            name="uq_price_agreement_line_tier"),
        sa.CheckConstraint("unit_price >= 0", name="ck_price_agreement_line_price"),
        sa.CheckConstraint("max_qty IS NULL OR max_qty >= min_qty", name="ck_price_agreement_line_tier"),
    )
    op.create_index("ix_price_agreement_line_tenant_id", "price_agreement_line", ["tenant_id"])
    op.create_index("ix_price_agreement_line_price_agreement_id", "price_agreement_line",
                    ["price_agreement_id"])
    op.create_index("ix_price_agreement_line_contract_line_id", "price_agreement_line",
                    ["contract_line_id"])
    op.create_index("ix_price_agreement_line_item", "price_agreement_line",
                    ["tenant_id", "item_key_norm"])
    op.create_index("ix_price_agreement_line_category", "price_agreement_line",
                    ["tenant_id", "category_code"])

    # ------------------------------------------------------------------ call-offs
    op.create_table(
        "contract_call_off",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("code", sa.String(40), nullable=False),
        sa.Column("contract_id", sa.String(36), nullable=False),
        sa.Column("pr_id", sa.String(36)),
        sa.Column("requested_by", sa.String(36)),
        sa.Column("plant_id", sa.String(36)),
        sa.Column("cost_center_id", sa.String(36)),
        sa.Column("currency", sa.String(3), nullable=False, server_default="EGP"),
        sa.Column("amount", MONEY, nullable=False, server_default="0"),
        sa.Column("status", sa.String(24), nullable=False, server_default="draft"),
        sa.Column("needed_by", TS),
        sa.Column("delivery_location", sa.String(160), nullable=False, server_default=""),
        sa.Column("lines", JSON, nullable=False),
        sa.Column("approval_id", sa.String(36)),
        sa.Column("approved_by", sa.String(36)),
        sa.Column("approved_at", TS),
        sa.Column("po_id", sa.String(36)),
        #: The call-off this one replaces. A correction is a new call-off and a new order, and without
        #: this link the trail is a release, an unrelease and an unrelated document.
        sa.Column("supersedes_call_off_id", sa.String(36)),
        sa.Column("notes", sa.Text(), nullable=False, server_default=""),
        *_audit_columns(),
        sa.UniqueConstraint("tenant_id", "code", name="uq_contract_call_off_tenant_code"),
        sa.CheckConstraint("amount >= 0", name="ck_contract_call_off_amount"),
    )
    op.create_index("ix_contract_call_off_tenant_id", "contract_call_off", ["tenant_id"])
    op.create_index("ix_contract_call_off_code", "contract_call_off", ["code"])
    op.create_index("ix_contract_call_off_contract_id", "contract_call_off", ["contract_id"])
    op.create_index("ix_contract_call_off_pr_id", "contract_call_off", ["pr_id"])
    op.create_index("ix_contract_call_off_cost_center_id", "contract_call_off", ["cost_center_id"])
    op.create_index("ix_contract_call_off_status", "contract_call_off", ["status"])
    op.create_index("ix_contract_call_off_po_id", "contract_call_off", ["po_id"])
    op.create_index("ix_contract_call_off_contract_status", "contract_call_off",
                    ["contract_id", "status"])
    op.create_index("ix_contract_call_off_supersedes_call_off_id", "contract_call_off",
                    ["supersedes_call_off_id"])

    # ------------------------------------------------------------------ ledger, amendments, paper
    op.create_table(
        "contract_ledger",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("contract_id", sa.String(36), nullable=False),
        sa.Column("contract_line_id", sa.String(36)),
        # `release` draws on the ceiling, `unrelease` gives back what a cancelled order held. The
        # ceiling itself is `contract.value`, changed only by an amendment: a third "adjust" kind
        # would either double count against a header that already holds the current value, or need a
        # negative row, which a ledger of positive movements cannot carry.
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("amount", MONEY, nullable=False),
        sa.Column("currency", sa.String(3), nullable=False, server_default="EGP"),
        sa.Column("rate_to_base", sa.Numeric(24, 10), nullable=False, server_default="1"),
        sa.Column("amount_base", MONEY, nullable=False, server_default="0"),
        sa.Column("quantity", QTY),
        sa.Column("ref_type", sa.String(24), nullable=False, server_default=""),
        sa.Column("ref_id", sa.String(36), nullable=False, server_default=""),
        sa.Column("actor_type", sa.String(16), nullable=False, server_default="system"),
        sa.Column("actor_id", sa.String(36)),
        sa.Column("reason", sa.String(400), nullable=False, server_default=""),
        sa.Column("created_at", TS, nullable=False),
        # One movement of each kind per referenced document. This is the database backstop for the
        # service-level `_existing(kind, ref_type, ref_id)` guard `services/budget.py` uses: a retried
        # issue must not release the same ceiling twice, and a retry is a normal Tuesday.
        sa.UniqueConstraint("tenant_id", "contract_id", "kind", "ref_type", "ref_id",
                            name="uq_contract_ledger_movement"),
        sa.CheckConstraint("amount > 0", name="ck_contract_ledger_amount"),
        # A quantity movement against no line would count against no ceiling at all. The line is
        # still nullable for a value-only release; what this refuses is a quantity with nowhere to go.
        sa.CheckConstraint("quantity IS NULL OR contract_line_id IS NOT NULL",
                           name="ck_contract_ledger_quantity_line"),
    )
    op.create_index("ix_contract_ledger_tenant_id", "contract_ledger", ["tenant_id"])
    op.create_index("ix_contract_ledger_contract_id", "contract_ledger", ["contract_id"])
    op.create_index("ix_contract_ledger_contract_line_id", "contract_ledger", ["contract_line_id"])
    op.create_index("ix_contract_ledger_ref_id", "contract_ledger", ["ref_id"])
    op.create_index("ix_contract_ledger_contract_created", "contract_ledger",
                    ["contract_id", "created_at"])
    op.create_index("ix_contract_ledger_ref", "contract_ledger", ["ref_type", "ref_id"])

    op.create_table(
        "contract_amendment",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("contract_id", sa.String(36), nullable=False),
        sa.Column("amendment_no", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("effective_from", sa.Date(), nullable=False),
        sa.Column("reason", sa.String(400), nullable=False, server_default=""),
        sa.Column("before", JSON, nullable=False),
        sa.Column("after", JSON, nullable=False),
        sa.Column("document_id", sa.String(36)),
        # An amendment that raises the ceiling, extends the period or widens the scope commits
        # exposure, so it carries the approval that authorised it. The person who raised it cannot
        # approve it; see ADR decision 7.
        sa.Column("approval_id", sa.String(36)),
        sa.Column("status", sa.String(16), nullable=False, server_default="draft"),
        sa.Column("approved_by", sa.String(36)),
        sa.Column("approved_at", TS),
        sa.Column("created_by", sa.String(36)),
        sa.Column("created_at", TS, nullable=False),
        sa.UniqueConstraint("contract_id", "amendment_no", name="uq_contract_amendment_no"),
    )
    op.create_index("ix_contract_amendment_tenant_id", "contract_amendment", ["tenant_id"])
    op.create_index("ix_contract_amendment_contract_id", "contract_amendment", ["contract_id"])
    op.create_index("ix_contract_amendment_approval_id", "contract_amendment", ["approval_id"])

    op.create_table(
        "contract_document",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("contract_id", sa.String(36), nullable=False),
        sa.Column("kind", sa.String(24), nullable=False, server_default="signed_contract"),
        sa.Column("filename", sa.String(255), nullable=False, server_default=""),
        sa.Column("mime", sa.String(120), nullable=False, server_default=""),
        sa.Column("size_bytes", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("storage_key", sa.String(300), nullable=False, server_default=""),
        sa.Column("sha256", sa.String(64), nullable=False, server_default=""),
        sa.Column("uploaded_by", sa.String(36)),
        *_stamp_columns(),
    )
    op.create_index("ix_contract_document_tenant_id", "contract_document", ["tenant_id"])
    op.create_index("ix_contract_document_contract_id", "contract_document", ["contract_id"])
    op.create_index("ix_contract_document_sha256", "contract_document", ["sha256"])

    op.create_table(
        "contract_alert_log",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("contract_id", sa.String(36), nullable=False),
        # Part of the key: five lines crossing 80 percent are five alerts, not one alert and four
        # silent collisions.
        sa.Column("contract_line_id", sa.String(36)),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("threshold", sa.String(24), nullable=False, server_default=""),
        sa.Column("sent_at", TS, nullable=False),
        sa.Column("notified_user_id", sa.String(36)),
        sa.Column("detail", JSON, nullable=False),
        # NULLS NOT DISTINCT is load-bearing: contract-level alerts carry no line, and the default
        # NULL handling would let every one of them share a key without ever colliding.
        sa.UniqueConstraint("tenant_id", "contract_id", "contract_line_id", "kind", "threshold",
                            name="uq_contract_alert", postgresql_nulls_not_distinct=True),
    )
    op.create_index("ix_contract_alert_log_tenant_id", "contract_alert_log", ["tenant_id"])
    op.create_index("ix_contract_alert_log_contract_id", "contract_alert_log", ["contract_id"])
    op.create_index("ix_contract_alert_log_contract_line_id", "contract_alert_log", ["contract_line_id"])

    # ------------------------------------------------------------------ references on existing documents
    op.add_column("purchase_requisition", sa.Column("contract_id", sa.String(36)))
    op.add_column("purchase_requisition", sa.Column("price_agreement_line_id", sa.String(36)))
    op.create_index("ix_purchase_requisition_contract_id", "purchase_requisition", ["contract_id"])
    op.create_index("ix_purchase_requisition_price_agreement_line_id", "purchase_requisition",
                    ["price_agreement_line_id"])

    op.add_column("purchase_order", sa.Column("contract_id", sa.String(36)))
    op.add_column("purchase_order", sa.Column("call_off_id", sa.String(36)))
    op.create_index("ix_purchase_order_contract_id", "purchase_order", ["contract_id"])
    op.create_index("ix_purchase_order_call_off_id", "purchase_order", ["call_off_id"])
    # One order per call-off. Without this a second issue overwrites `contract_call_off.po_id` and
    # the first order is left pointing at a release that no longer names it.
    op.create_index("uq_purchase_order_call_off", "purchase_order", ["tenant_id", "call_off_id"],
                    unique=True, postgresql_where=sa.text("call_off_id IS NOT NULL"),
                    sqlite_where=sa.text("call_off_id IS NOT NULL"))

    op.add_column("approval", sa.Column("contract_id", sa.String(36)))
    op.add_column("approval", sa.Column("call_off_id", sa.String(36)))
    op.add_column("approval", sa.Column("amendment_id", sa.String(36)))
    op.create_index("ix_approval_contract_id", "approval", ["contract_id"])
    op.create_index("ix_approval_call_off_id", "approval", ["call_off_id"])
    op.create_index("ix_approval_amendment_id", "approval", ["amendment_id"])

    # The normalised price key, and the backfill that makes existing observations comparable.
    op.add_column("price_history", sa.Column("item_key_norm", sa.String(200)))
    op.add_column("price_history", sa.Column("item_key_capped", sa.Boolean(),
                                             nullable=False, server_default=sa.false()))
    op.create_index("ix_price_history_item_key_norm", "price_history", ["tenant_id", "item_key_norm"])
    history = sa.table(
        "price_history",
        sa.column("id", sa.String),
        sa.column("item_key", sa.String),
        sa.column("item_key_norm", sa.String),
        sa.column("item_key_capped", sa.Boolean),
    )
    bind = op.get_bind()
    rows = bind.execute(sa.select(history.c.id, history.c.item_key)
                        .where(history.c.item_key_norm.is_(None))).mappings().all()
    for row in rows:
        bind.execute(sa.update(history).where(history.c.id == row["id"])
                     .values(item_key_norm=normalise_item_key(row["item_key"]),
                             item_key_capped=item_key_capped(row["item_key"])))
    print(f"price history: {len(rows)} row(s) given a normalised item key")

    # Batch on SQLite, plain ALTER on PostgreSQL. Nothing is rewritten: every existing row has an
    # RFQ, so dropping NOT NULL cannot orphan one. The CHECK costs nothing here because the batch
    # already recreates the table on SQLite.
    with op.batch_alter_table("purchase_order") as batch:
        batch.alter_column("rfq_id", existing_type=sa.String(36), nullable=True)
        batch.create_check_constraint(
            "ck_purchase_order_source", "rfq_id IS NOT NULL OR call_off_id IS NOT NULL")
    with op.batch_alter_table("approval") as batch:
        batch.alter_column("rfq_id", existing_type=sa.String(36), nullable=True)
        batch.create_check_constraint(
            "ck_approval_source", "rfq_id IS NOT NULL OR call_off_id IS NOT NULL "
                                  "OR amendment_id IS NOT NULL")

    # ------------------------------------------------------------------ row level security
    if bind.dialect.name != "postgresql":
        return  # row-level security is PostgreSQL-only; dev and the default test run are SQLite

    for table in TABLES:
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO procureai_app")
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation_{table} ON {table}")
        op.execute(
            f"CREATE POLICY tenant_isolation_{table} ON {table} "
            f"USING (tenant_id = {GUC}) WITH CHECK (tenant_id = {GUC})"
        )
    for table in APPEND_ONLY:
        op.execute(f"REVOKE UPDATE, DELETE ON {table} FROM procureai_app")


def downgrade() -> None:
    bind = op.get_bind()
    # Refuse rather than delete evidence: a call-off is the only record that an order was placed
    # under an agreement, and dropping the columns would leave those orders with no source at all.
    call_offs = bind.execute(sa.text(
        "SELECT count(*) FROM purchase_order WHERE call_off_id IS NOT NULL")).scalar_one()
    if call_offs:
        raise RuntimeError(
            f"{call_offs} purchase order(s) were raised from a contract call-off. Dropping this "
            "revision would delete the only record of what they were bought under. Reverse or "
            "archive those orders first."
        )

    with op.batch_alter_table("approval") as batch:
        batch.drop_constraint("ck_approval_source", type_="check")
        batch.alter_column("rfq_id", existing_type=sa.String(36), nullable=False)
    with op.batch_alter_table("purchase_order") as batch:
        batch.drop_constraint("ck_purchase_order_source", type_="check")
        batch.alter_column("rfq_id", existing_type=sa.String(36), nullable=False)

    op.drop_index("ix_price_history_item_key_norm", table_name="price_history")
    op.drop_column("price_history", "item_key_capped")
    op.drop_column("price_history", "item_key_norm")

    op.drop_index("ix_approval_amendment_id", table_name="approval")
    op.drop_index("ix_approval_call_off_id", table_name="approval")
    op.drop_index("ix_approval_contract_id", table_name="approval")
    op.drop_column("approval", "amendment_id")
    op.drop_column("approval", "call_off_id")
    op.drop_column("approval", "contract_id")

    op.drop_index("uq_purchase_order_call_off", table_name="purchase_order")
    op.drop_index("ix_purchase_order_call_off_id", table_name="purchase_order")
    op.drop_index("ix_purchase_order_contract_id", table_name="purchase_order")
    op.drop_column("purchase_order", "call_off_id")
    op.drop_column("purchase_order", "contract_id")

    op.drop_index("ix_purchase_requisition_price_agreement_line_id", table_name="purchase_requisition")
    op.drop_index("ix_purchase_requisition_contract_id", table_name="purchase_requisition")
    op.drop_column("purchase_requisition", "price_agreement_line_id")
    op.drop_column("purchase_requisition", "contract_id")

    for table in ("contract_alert_log", "contract_document", "contract_amendment", "contract_ledger",
                  "contract_call_off", "price_agreement_line", "price_agreement", "contract_line",
                  "contract"):
        op.drop_table(table)
