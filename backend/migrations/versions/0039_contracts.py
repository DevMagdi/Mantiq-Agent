"""contract management and price agreements (schema only)

Revision ID: 0039_contracts
Revises: 0038_audit_chain_unique
Create Date: 2026-12-17 00:00:00

Additive. Nine new tables and six nullable columns on three existing ones; nothing is backfilled,
because a contract is a document that did not exist in this database before, and a fabricated one
would be a legal record with no paper behind it.

What this revision changes about existing rows:

* ``purchase_order.rfq_id`` and ``approval.rfq_id`` stop being NOT NULL. A call-off against a
  contract produces an order and, in the exception paths, an approval, and neither has an RFQ: the
  competition happened when the agreement was awarded, once, months earlier. The alternative was to
  fabricate an internal RFQ with one offer for every call-off, which would put fake competitions on
  the RFQ board, in the comparison screen and in the savings report, and an auditor reading that
  trail would be reading a fiction. Existing rows are unaffected: they all have an RFQ.
* ``purchase_requisition`` gains ``contract_id`` and ``price_agreement_line_id`` so a need can be
  declared against an agreement, which is what turns the target price on a requisition line from a
  number a human typed into the agreed price.

The invariant "an order and an approval come from an RFQ or a call-off, never from neither" is
enforced in ``app.services.contracts`` rather than as a CHECK constraint. Adding a CHECK to an
existing table means recreating it in batch mode on SQLite, which is the dev and test backend, and
the schema has no CHECK constraint on an existing table today. The new tables below do carry theirs,
because ``create_table`` writes them at no cost.

Row level security: every table here gets the same forced policy migration 0010 established and 0019
and 0031 extended, through the loop 0031 uses. ``contract_ledger``, ``contract_amendment`` and
``contract_alert_log`` also have UPDATE and DELETE revoked from the application role: they are
append-only records, the same way ``journal_line`` and ``audit_log`` are. A ledger a buyer can edit
is not a ledger, and an amendment that can be rewritten is not an amendment.
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0039_contracts"
down_revision: str | None = "0038_audit_chain_unique"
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
        sa.Column("line_no", sa.Integer(), nullable=False),
        sa.Column("item_id", sa.String(36)),
        sa.Column("item_key", sa.String(200), nullable=False, server_default=""),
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
        sa.UniqueConstraint("price_agreement_id", "item_key", "min_qty",
                            name="uq_price_agreement_line_tier"),
        sa.CheckConstraint("unit_price >= 0", name="ck_price_agreement_line_price"),
        sa.CheckConstraint("max_qty IS NULL OR max_qty >= min_qty", name="ck_price_agreement_line_tier"),
    )
    op.create_index("ix_price_agreement_line_tenant_id", "price_agreement_line", ["tenant_id"])
    op.create_index("ix_price_agreement_line_price_agreement_id", "price_agreement_line",
                    ["price_agreement_id"])
    op.create_index("ix_price_agreement_line_item", "price_agreement_line", ["tenant_id", "item_key"])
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

    # ------------------------------------------------------------------ ledger, amendments, paper
    op.create_table(
        "contract_ledger",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("contract_id", sa.String(36), nullable=False),
        sa.Column("contract_line_id", sa.String(36)),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("amount", MONEY, nullable=False, server_default="0"),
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
        sa.Column("approved_by", sa.String(36)),
        sa.Column("approved_at", TS),
        sa.Column("created_by", sa.String(36)),
        sa.Column("created_at", TS, nullable=False),
        sa.UniqueConstraint("contract_id", "amendment_no", name="uq_contract_amendment_no"),
    )
    op.create_index("ix_contract_amendment_tenant_id", "contract_amendment", ["tenant_id"])
    op.create_index("ix_contract_amendment_contract_id", "contract_amendment", ["contract_id"])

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
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("threshold", sa.String(24), nullable=False, server_default=""),
        sa.Column("sent_at", TS, nullable=False),
        sa.Column("notified_user_id", sa.String(36)),
        sa.Column("detail", JSON, nullable=False),
        sa.UniqueConstraint("tenant_id", "contract_id", "kind", "threshold", name="uq_contract_alert"),
    )
    op.create_index("ix_contract_alert_log_tenant_id", "contract_alert_log", ["tenant_id"])
    op.create_index("ix_contract_alert_log_contract_id", "contract_alert_log", ["contract_id"])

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

    op.add_column("approval", sa.Column("contract_id", sa.String(36)))
    op.add_column("approval", sa.Column("call_off_id", sa.String(36)))
    op.create_index("ix_approval_contract_id", "approval", ["contract_id"])
    op.create_index("ix_approval_call_off_id", "approval", ["call_off_id"])

    # Batch on SQLite, plain ALTER on PostgreSQL. Nothing is rewritten: every existing row has an
    # RFQ, so dropping NOT NULL cannot orphan one.
    with op.batch_alter_table("purchase_order") as batch:
        batch.alter_column("rfq_id", existing_type=sa.String(36), nullable=True)
    with op.batch_alter_table("approval") as batch:
        batch.alter_column("rfq_id", existing_type=sa.String(36), nullable=True)

    # ------------------------------------------------------------------ row level security
    bind = op.get_bind()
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
        batch.alter_column("rfq_id", existing_type=sa.String(36), nullable=False)
    with op.batch_alter_table("purchase_order") as batch:
        batch.alter_column("rfq_id", existing_type=sa.String(36), nullable=False)

    op.drop_index("ix_approval_call_off_id", table_name="approval")
    op.drop_index("ix_approval_contract_id", table_name="approval")
    op.drop_column("approval", "call_off_id")
    op.drop_column("approval", "contract_id")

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
