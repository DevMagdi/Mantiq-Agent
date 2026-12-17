"""the tenant's ETA taxpayer profile

Revision ID: 0043_eta_profile
Revises: 0041_supplier_performance (provisional; see below)
Create Date: 2026-12-17 00:00:00

Revision number: 0042 is taken by the seeded-RFQ branch (`0042_supplier_registry_identity`), so this
revision is 0043. The `down_revision` below names 0041 because 0042 does not exist on this branch;
at landing it re-parents onto `0042_supplier_registry_identity`, exactly as 0041 landed on 0040. The
supplier columns this revision adds (`governate`, `building_number`, `postal_code`) do not overlap
that branch's (`commercial_registry_no`, `office`).

The ETA submission needs facts the schema did not hold: the taxpayer registration number, the
activity code, the branch id and a structured address. They are not platform constants and not
defaults — a plausible-looking tax registration number on a filed invoice is worse than a refusal —
so they live per tenant, entered by that tenant's administrator, with the client secret and the eSeal
key material encrypted by the same envelope as the integration store.

Row level security is added in the same migration, following 0010/0019/0031: a tenant table with a
`tenant_id` and no forced policy is a table an application filter bug can read across tenants.
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0043_eta_profile"
#: Provisional: re-parent onto "0042_supplier_registry_identity" when that branch lands.
down_revision: str | None = "0041_supplier_performance"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

GUC = "NULLIF(current_setting('app.tenant_id', true), '')"


def upgrade() -> None:
    op.create_table(
        "tenant_eta_profile",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("environment", sa.String(16), nullable=False),
        sa.Column("taxpayer_registration_number", sa.String(20), nullable=False),
        sa.Column("taxpayer_name", sa.String(240), nullable=False),
        sa.Column("activity_code", sa.String(10), nullable=False),
        sa.Column("branch_id", sa.String(20), nullable=False),
        sa.Column("country", sa.String(2), nullable=False),
        sa.Column("governate", sa.String(120), nullable=False),
        sa.Column("region_city", sa.String(120), nullable=False),
        sa.Column("street", sa.String(255), nullable=False),
        sa.Column("building_number", sa.String(40), nullable=False),
        sa.Column("postal_code", sa.String(20), nullable=False),
        sa.Column("floor", sa.String(20), nullable=False),
        sa.Column("room", sa.String(20), nullable=False),
        sa.Column("landmark", sa.String(255), nullable=False),
        sa.Column("additional_information", sa.String(255), nullable=False),
        sa.Column("client_id", sa.String(160), nullable=False),
        sa.Column("secrets_enc", sa.Text(), nullable=False),
        sa.Column("key_id", sa.String(40), nullable=False),
        sa.Column("on_behalf_of", sa.String(20), nullable=False),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=False),
        sa.UniqueConstraint("tenant_id", name="uq_tenant_eta_profile"),
    )
    op.create_index("ix_tenant_eta_profile_tenant_id", "tenant_eta_profile", ["tenant_id"])

    op.add_column("supplier", sa.Column("governate", sa.String(120), nullable=False,
                                        server_default=""))
    op.add_column("supplier", sa.Column("building_number", sa.String(40), nullable=False,
                                        server_default=""))
    op.add_column("supplier", sa.Column("postal_code", sa.String(20), nullable=False,
                                        server_default=""))

    op.create_table(
        "eta_submission",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("invoice_id", sa.String(36), nullable=False),
        sa.Column("environment", sa.String(16), nullable=False),
        sa.Column("issuer_role", sa.String(16), nullable=False),
        sa.Column("internal_id", sa.String(60), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("payload", sa.Text(), nullable=False),
        sa.Column("payload_sha256", sa.String(64), nullable=False),
        sa.Column("signature", sa.Text(), nullable=False),
        sa.Column("validation", sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"), nullable=False),
        sa.Column("submission_uuid", sa.String(40), nullable=False),
        sa.Column("document_uuid", sa.String(40), nullable=False),
        sa.Column("long_id", sa.String(60), nullable=False),
        sa.Column("eta_status", sa.String(24), nullable=False),
        sa.Column("last_error", sa.Text(), nullable=False),
        sa.Column("justification", sa.Text(), nullable=False),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.String(36), nullable=True),
        sa.UniqueConstraint("tenant_id", "invoice_id", name="uq_eta_submission_invoice"),
    )
    op.create_index("ix_eta_submission_tenant_id", "eta_submission", ["tenant_id"])
    op.create_index("ix_eta_submission_invoice_id", "eta_submission", ["invoice_id"])

    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    for table in ("tenant_eta_profile", "eta_submission"):
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO procureai_app")
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation_{table} ON {table} "
            f"USING (tenant_id = {GUC}) WITH CHECK (tenant_id = {GUC})"
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        for table in ("tenant_eta_profile", "eta_submission"):
            op.execute(f"DROP POLICY IF EXISTS tenant_isolation_{table} ON {table}")
    op.drop_column("supplier", "postal_code")
    op.drop_column("supplier", "building_number")
    op.drop_column("supplier", "governate")
    op.drop_index("ix_eta_submission_invoice_id", table_name="eta_submission")
    op.drop_index("ix_eta_submission_tenant_id", table_name="eta_submission")
    op.drop_table("eta_submission")
    op.drop_index("ix_tenant_eta_profile_tenant_id", table_name="tenant_eta_profile")
    op.drop_table("tenant_eta_profile")
