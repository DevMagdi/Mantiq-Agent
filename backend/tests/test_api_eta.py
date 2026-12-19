"""The ETA HTTP surface: the taxpayer profile, preparation, submission and status.

The tests walk the real app: an administrator saves the taxpayer profile, a buyer prepares the
document from a purchase order and its invoice, and a finance approver files it. The ETA itself is a
stub that speaks the collection's wire format — nothing here claims a real submission happened.
"""
from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest_asyncio
from conftest import unique
from sqlalchemy import delete, select
from tenant_db import bound_session
from tests_eta_seal import seal_pems

from app.adapters.eta import EtaClient
from app.db.models.entities import (
    RFQ,
    EtaSubmission,
    PurchaseOrder,
    Supplier,
    SupplierInvoice,
    Tenant,
    TenantEtaProfile,
)
from app.services.eta import profile as profile_service

TAX_ID = "113317713"


@pytest_asyncio.fixture(autouse=True)
async def _clean_up_eta_rows():
    """Remove this module's orders, invoices and suppliers after each test.

    The demo tenant is shared with every other test in the suite, and the analytics breakdown ranks
    suppliers by value: leaving a few million pounds of ETA test orders behind pushes another test's
    supplier out of the top rows and fails a check that has nothing to do with ETA.
    """
    yield
    async with bound_session(slug="nile") as session:
        supplier_ids = list((await session.execute(
            select(Supplier.id).where(Supplier.name.like("ETA Supplier%")))).scalars())
        if not supplier_ids:
            return
        invoice_ids = list((await session.execute(
            select(SupplierInvoice.id).where(SupplierInvoice.supplier_id.in_(supplier_ids)))).scalars())
        if invoice_ids:
            await session.execute(delete(EtaSubmission).where(EtaSubmission.invoice_id.in_(invoice_ids)))
            await session.execute(delete(SupplierInvoice).where(SupplierInvoice.id.in_(invoice_ids)))
        await session.execute(delete(PurchaseOrder).where(PurchaseOrder.supplier_id.in_(supplier_ids)))
        await session.execute(delete(Supplier).where(Supplier.id.in_(supplier_ids)))
        await session.commit()


TENANT_PREPARE = {"issuer_role": "tenant", "vat_rate": "14",
                  "justification": "Nile Industries is the seller of record on this resale invoice."}


async def _clear_profile() -> None:
    async with bound_session(slug="nile") as session:
        await session.execute(delete(TenantEtaProfile))
        await session.execute(delete(EtaSubmission))
        await session.commit()


async def _profile_payload(**overrides) -> dict:
    certificate, key = seal_pems(TAX_ID)
    payload = {
        "environment": "preprod", "taxpayer_registration_number": TAX_ID,
        "taxpayer_name": "Nile Industries", "activity_code": "4620", "branch_id": "1",
        "country": "EG", "governate": "Cairo", "region_city": "Nasr City",
        "street": "1 Industrial Rd", "building_number": "12", "postal_code": "11765",
        "client_id": "client-1", "client_secret": "secret-1",
        "seal_certificate_pem": certificate, "seal_private_key_pem": key,
    }
    payload.update(overrides)
    return payload


async def _seed_invoice() -> str:
    """A purchase order and its supplier, with the fields an ETA receiver needs filled in."""
    async with bound_session(slug="nile") as session:
        tenant = (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()
        supplier = Supplier(
            tenant_id=tenant.id, name=unique("ETA Supplier"), legal_name="ETA Supplier LLC",
            country="EG", city="Cairo", governate="Cairo", address="5 Nile St",
            building_number="5", postal_code="11511", vat_id="10201020102", status="approved",
        )
        session.add(supplier)
        await session.flush()
        rfq = (await session.execute(
            select(RFQ).where(RFQ.tenant_id == tenant.id).order_by(RFQ.created_at)
        )).scalars().first()
        lines = [
            {"description": "Rebar 12mm B420D", "quantity": "100", "uom": "t",
             "unit_price": "20500", "line_total": "2050000"},
            {"description": "Stretch film 500mm", "quantity": "40", "uom": "roll",
             "unit_price": "455", "line_total": "18200"},
        ]
        po = PurchaseOrder(tenant_id=tenant.id, code=unique("PO-ETA"), rfq_id=rfq.id,
                           supplier_id=supplier.id,
                           amount=Decimal("2068200"), currency="EGP", status="issued",
                           issued_at=datetime.now(UTC), lines=lines)
        session.add(po)
        await session.commit()
        return po.id


async def _invoice(client, manager, po_id: str) -> str:
    created = await client.post(f"/api/v1/purchase-orders/{po_id}/invoices", headers=manager["headers"],
                                json={"number": unique("INV-ETA"), "currency": "EGP",
                                      "tax_amount": "289548",
                                      "lines": [
                                          {"line_no": 1, "description": "Rebar 12mm B420D",
                                           "uom": "t", "quantity": "100", "unit_price": "20500"},
                                          {"line_no": 2, "description": "Stretch film 500mm",
                                           "uom": "roll", "quantity": "40", "unit_price": "455"},
                                      ]})
    assert created.status_code == 201, created.text
    return created.json()["invoice_id"]


async def _saved_profile(client, admin) -> None:
    saved = await client.put("/api/v1/eta/profile", headers=admin["headers"],
                             json=await _profile_payload())
    assert saved.status_code == 200, saved.text


def _item_codes() -> dict:
    return {"1": {"item_type": "EGS", "item_code": "EG-113317713-1"},
            "2": {"item_type": "GS1", "item_code": "10003752"}}


async def test_profile_is_readable_but_only_writable_with_settings_update(client, buyer, manager):
    # Every role carries `settings:read`; the taxpayer profile is not a secret, only the credentials
    # in it are, and those never leave the server. Writing it needs `settings:update`.
    readable = await client.get("/api/v1/eta/profile", headers=buyer["headers"])
    assert readable.status_code == 200
    assert "seal_private_key_pem" not in readable.json()
    refused = await client.put("/api/v1/eta/profile", headers=buyer["headers"],
                               json=await _profile_payload())
    assert refused.status_code == 403


async def test_profile_refuses_an_activity_code_outside_the_published_table(client, admin):
    await _clear_profile()
    response = await client.put("/api/v1/eta/profile", headers=admin["headers"],
                                json=await _profile_payload(activity_code="9999"))
    assert response.status_code == 422
    codes = {issue["code"] for issue in response.json()["issues"]}
    assert "ETA_ACTIVITY_CODE" in codes


async def test_profile_refuses_a_seal_issued_to_another_taxpayer(client, admin):
    await _clear_profile()
    certificate, key = seal_pems("999999999")
    response = await client.put("/api/v1/eta/profile", headers=admin["headers"],
                                json=await _profile_payload(seal_certificate_pem=certificate,
                                                            seal_private_key_pem=key))
    assert response.status_code == 422
    codes = {issue["code"] for issue in response.json()["issues"]}
    assert "ETA_SEAL_TAX_ID" in codes


async def test_profile_round_trip_never_returns_the_secret_or_the_key(client, admin):
    await _clear_profile()
    await _saved_profile(client, admin)
    response = await client.get("/api/v1/eta/profile", headers=admin["headers"])
    assert response.status_code == 200
    body = response.json()
    assert body["taxpayer_registration_number"] == TAX_ID
    assert body["activity_code"] == "4620"
    assert body["has_client_secret"] is True and body["client_secret_masked"].endswith("t-1")
    assert "client_secret" not in body or body.get("client_secret") in ("", None)
    assert "seal_private_key_pem" not in body
    assert body["certificate"]["tax_id"] == TAX_ID
    assert body["missing"] == []


async def test_prepare_without_a_profile_names_the_missing_fields(client, admin, manager):
    await _clear_profile()
    po_id = await _seed_invoice()
    invoice_id = await _invoice(client, manager, po_id)
    response = await client.post(f"/api/v1/invoices/{invoice_id}/eta/prepare",
                                 headers=admin["headers"],
                                 json={**TENANT_PREPARE, "item_codes": _item_codes()})
    assert response.status_code == 422
    missing = response.json()["missing"]
    assert "taxpayer_registration_number" in missing
    assert "seal_certificate_pem" in missing


async def test_prepare_builds_validates_and_signs_a_tenant_invoice(client, admin, manager):
    await _clear_profile()
    await _saved_profile(client, admin)
    po_id = await _seed_invoice()
    invoice_id = await _invoice(client, manager, po_id)
    response = await client.post(f"/api/v1/invoices/{invoice_id}/eta/prepare",
                                 headers=admin["headers"],
                                 json={**TENANT_PREPARE, "item_codes": _item_codes()})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["valid"] is True, body["issues"]
    document = body["document"]
    assert document["documentType"] == "I"
    assert document["internalID"]
    assert document["issuer"]["id"] == TAX_ID
    assert document["issuer"]["address"]["branchID"] == "1"
    assert document["receiver"]["id"] == "10201020102"
    assert document["signatures"][0]["signatureType"] == "I"
    assert body["state"]["status"] == "ready"
    assert body["state"]["signed"] is True


async def test_supplier_role_documents_cannot_be_submitted_by_the_buyer(client, admin, manager):
    await _clear_profile()
    await _saved_profile(client, admin)
    po_id = await _seed_invoice()
    invoice_id = await _invoice(client, manager, po_id)
    prepared = await client.post(f"/api/v1/invoices/{invoice_id}/eta/prepare",
                                 headers=manager["headers"],
                                 json={"issuer_role": "supplier", "vat_rate": "14", "item_codes": _item_codes()})
    assert prepared.status_code == 200, prepared.text
    assert prepared.json()["valid"] is False, "the supplier's own fields cannot be invented here"
    submitted = await client.post(f"/api/v1/invoices/{invoice_id}/eta/submit",
                                  headers=manager["headers"])
    assert submitted.status_code == 403
    assert "supplier" in submitted.json()["detail"]


async def test_submit_files_the_signed_document_and_stores_the_eta_answer(client, admin, manager,
                                                                         monkeypatch):
    await _clear_profile()
    await _saved_profile(client, admin)
    po_id = await _seed_invoice()
    invoice_id = await _invoice(client, manager, po_id)
    prepared = await client.post(f"/api/v1/invoices/{invoice_id}/eta/prepare",
                                 headers=admin["headers"],
                                 json={**TENANT_PREPARE, "item_codes": _item_codes()})
    assert prepared.status_code == 200 and prepared.json()["valid"] is True

    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/connect/token":
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
        seen["path"] = request.url.path
        seen["body"] = request.content.decode()
        return httpx.Response(202, json={
            "submissionUUID": "SUB-ETA-1",
            "acceptedDocuments": [{"uuid": "DOC-ETA-1", "longId": "LONG-1",
                                   "internalId": prepared.json()["document"]["internalID"]}],
            "rejectedDocuments": []})

    async def fake_client(profile):
        return EtaClient(api_base_url=profile.api_base_url,
                         identity_base_url=profile.identity_base_url,
                         client_id=profile.client_id, client_secret=profile.client_secret,
                         transport=httpx.MockTransport(handler))

    monkeypatch.setattr(profile_service, "client_for", fake_client)

    submitted = await client.post(f"/api/v1/invoices/{invoice_id}/eta/submit",
                                  headers=manager["headers"])
    assert submitted.status_code == 200, submitted.text
    body = submitted.json()
    assert body["status"] == "submitted"
    assert body["submission_uuid"] == "SUB-ETA-1"
    assert body["document_uuid"] == "DOC-ETA-1"
    assert seen["path"] == "/api/v1/documentsubmissions"
    assert '"signatureType":"I"' in seen["body"]
    assert seen["body"].startswith('{"documents":[')

    state = await client.get(f"/api/v1/invoices/{invoice_id}/eta", headers=manager["headers"])
    assert state.status_code == 200
    assert state.json()["status"] == "submitted"
    assert state.json()["payload_sha256"] == body["payload_sha256"]


async def test_filing_as_the_issuer_needs_its_own_permission(client, admin, manager):
    await _clear_profile()
    await _saved_profile(client, admin)
    po_id = await _seed_invoice()
    invoice_id = await _invoice(client, manager, po_id)
    # A procurement manager holds invoice:create and invoice:approve; that is not enough to declare
    # the tenant the seller of the supplier's own invoice lines.
    refused = await client.post(f"/api/v1/invoices/{invoice_id}/eta/prepare",
                                headers=manager["headers"],
                                json={**TENANT_PREPARE, "item_codes": _item_codes()})
    assert refused.status_code == 403
    assert "eta:file_as_issuer" in refused.json()["detail"]


async def test_filing_as_the_issuer_needs_a_recorded_justification(client, admin, manager):
    await _clear_profile()
    await _saved_profile(client, admin)
    po_id = await _seed_invoice()
    invoice_id = await _invoice(client, manager, po_id)
    refused = await client.post(f"/api/v1/invoices/{invoice_id}/eta/prepare",
                                headers=admin["headers"],
                                json={"issuer_role": "tenant", "vat_rate": "14",
                                      "justification": "short", "item_codes": _item_codes()})
    assert refused.status_code == 422
    assert "justification" in refused.json()["detail"]


async def test_a_recorded_tax_that_does_not_match_the_rate_is_refused(client, admin, manager):
    await _clear_profile()
    await _saved_profile(client, admin)
    po_id = await _seed_invoice()
    invoice_id = await _invoice(client, manager, po_id)
    refused = await client.post(f"/api/v1/invoices/{invoice_id}/eta/prepare",
                                headers=admin["headers"],
                                json={**TENANT_PREPARE, "vat_rate": "5", "item_codes": _item_codes()})
    assert refused.status_code == 422
    assert "reconcile" in refused.json()["detail"]


async def test_submit_before_prepare_is_refused(client, admin, manager):
    await _clear_profile()
    await _saved_profile(client, admin)
    po_id = await _seed_invoice()
    invoice_id = await _invoice(client, manager, po_id)
    response = await client.post(f"/api/v1/invoices/{invoice_id}/eta/submit",
                                 headers=manager["headers"])
    assert response.status_code == 409
    assert "prepare" in response.json()["detail"].lower()


async def test_activity_code_search_reads_the_published_table(client, manager):
    response = await client.get("/api/v1/eta/activity-codes?q=4620", headers=manager["headers"])
    assert response.status_code == 200
    body = response.json()
    assert body["items"][0]["code"] == "4620"
    assert body["total"] > 400
