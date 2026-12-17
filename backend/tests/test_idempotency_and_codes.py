"""Trial findings F3 and F4: duplicate document codes and a payment recorded twice.

F3: two RFQs created at the same moment got the same code, and an inbound reply naming that code then
raised MultipleResultsFound, losing the supplier's reply.
F4: posting the same payment reference twice recorded two payments.
"""
from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from conftest import unique
from sqlalchemy import func, select
from tenant_db import bound_session

from app.adapters.base import InboundMessage
from app.db.models.entities import RFQ, RFQSupplier, Supplier, SupplierInvoice, SupplierLedgerEntry, Tenant
from app.services.common import next_code
from app.services.extraction import match_inbound


async def _tenant(session) -> Tenant:
    return (await session.execute(select(Tenant).where(Tenant.slug == "nile"))).scalar_one()


async def test_next_code_never_repeats_an_existing_code():
    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        first = await next_code(session, RFQ, tenant.id, "RFQ")
        existing = (await session.execute(select(RFQ).where(RFQ.tenant_id == tenant.id).limit(1))).scalars().first()
        # Force the collision the trial produced: the row count points at a code that is already taken.
        year = datetime.now(UTC).year
        count = (await session.execute(select(func.count()).select_from(RFQ).where(RFQ.tenant_id == tenant.id))).scalar_one()
        taken = f"RFQ-{year}-{count + 1:05d}"
        # Cancelled on purpose: one requisition may hold only one *open* RFQ (uq_rfq_one_open_per_pr),
        # and this row exists to occupy a code, not to be live. The code index covers every status, so
        # the collision it creates is the same one the trial produced.
        fields = {c.name: getattr(existing, c.name) for c in RFQ.__table__.columns
                  if c.name not in {"id", "code", "status", "created_at", "updated_at"}}
        clone = RFQ(**fields, code=taken, status="cancelled")
        session.add(clone)
        await session.flush()
        second = await next_code(session, RFQ, tenant.id, "RFQ")
        assert second != taken, "a code that already exists must be skipped"
        assert first.startswith("RFQ-")
        await session.rollback()


async def test_an_inbound_reply_survives_a_duplicate_code_attempt(monkeypatch):
    """The unique code the installs now carry, and a reply that still finds its own RFQ.

    The original form of this test dropped ``uq_rfq_tenant_code`` to reproduce a pre-fix install with
    two RFQs sharing one code. That is not reproducible as the application role: the index belongs to
    the migration owner, so ``DROP INDEX`` is refused with "must be owner of index uq_rfq_tenant_code",
    and the test could only have passed on a connection that bypasses the policies. The pre-fix shape
    is covered by the migration history, so this asserts what a deployment actually enforces - the
    database refuses a second RFQ with the same code for one tenant - and that the inbound reply still
    resolves to the RFQ the supplier was invited to instead of raising MultipleResultsFound.
    """
    from sqlalchemy.exc import IntegrityError

    async with bound_session(slug="nile") as session:
        tenant = await _tenant(session)
        invite = (await session.execute(select(RFQSupplier).limit(1))).scalars().first()
        assert invite is not None, "the demo seed must invite a supplier to an RFQ"
        rfq = (await session.execute(select(RFQ).where(RFQ.id == invite.rfq_id))).scalar_one()
        rfq_id, supplier_id, rfq_code = rfq.id, invite.supplier_id, rfq.code

        twin = RFQ(**{column.name: getattr(rfq, column.name) for column in RFQ.__table__.columns
                      if column.name not in {"id", "created_at", "updated_at"}})
        # A savepoint, so the refusal costs only the duplicate: the outer transaction stays usable
        # and the reply below is matched on the same session.
        try:
            async with session.begin_nested():
                session.add(twin)
                await session.flush()
        except IntegrityError:
            pass
        else:
            raise AssertionError("a second RFQ with the same code for one tenant was accepted")

        rfq = (await session.execute(select(RFQ).where(RFQ.id == rfq_id))).scalar_one()
        supplier = (await session.execute(select(Supplier).where(Supplier.id == supplier_id))).scalar_one()

        async def fake_match_supplier(_session, _tenant, _sender):
            return supplier

        monkeypatch.setattr("app.services.extraction.match_supplier", fake_match_supplier)
        inbound = InboundMessage(external_id=unique("ext"), channel="email", sender="x@example.com",
                                 subject=f"Re: {rfq_code}", body="Our price is 100")
        found_rfq, found_supplier = await match_inbound(session, tenant, inbound)
        assert found_rfq is not None and found_rfq.id == rfq_id, "the RFQ this supplier was invited to must win"
        assert found_supplier.id == supplier_id
        await session.rollback()


async def _payable_invoice(client, finance, controller):
    from test_api_p2p_accounting_e2e import _new_po_id  # noqa: PLC0415

    po_id = await _new_po_id()
    po = (await client.get(f"/api/v1/purchase-orders/{po_id}", headers=finance["headers"])).json()
    line = po["lines"][0]
    made = await client.post(f"/api/v1/purchase-orders/{po_id}/invoices", headers=finance["headers"], json={
        "number": unique("INV"), "lines": [{"line_no": line["line_no"], "quantity": line["quantity"],
                                            "unit_price": line["unit_price"]}]})
    assert made.status_code == 201, made.text
    invoice_id = made.json()["invoice_id"]
    async with bound_session(slug="nile") as session:
        row = (await session.execute(select(SupplierInvoice).where(SupplierInvoice.id == invoice_id))).scalar_one()
        row.status = "approved"
        await session.commit()
        return invoice_id, Decimal(str(row.total))


async def test_the_same_payment_reference_is_recorded_once(client, finance, controller):
    invoice_id, total = await _payable_invoice(client, finance, controller)
    half = (total / 2).quantize(Decimal("0.01"))
    ref = unique("PAY")
    first = await client.post(f"/api/v1/invoices/{invoice_id}/payments", headers=finance["headers"],
                              json={"amount": str(half), "method": "bank", "reference": ref})
    assert first.status_code == 200, first.text
    again = await client.post(f"/api/v1/invoices/{invoice_id}/payments", headers=finance["headers"],
                              json={"amount": str(half), "method": "bank", "reference": ref})
    assert again.status_code == 200, again.text
    assert again.json()["idempotent_replay"] is True
    assert again.json()["ledger_entry_id"] == first.json()["ledger_entry_id"]
    assert again.json()["paid_amount"] == first.json()["paid_amount"]
    async with bound_session(slug="nile") as session:
        rows = (await session.execute(select(func.count()).select_from(SupplierLedgerEntry).where(
            SupplierLedgerEntry.invoice_id == invoice_id, SupplierLedgerEntry.kind == "payment"))).scalar_one()
        assert rows == 1, "a replay must not add a second payment"
        invoice = (await session.execute(select(SupplierInvoice).where(SupplierInvoice.id == invoice_id))).scalar_one()
        assert Decimal(str(invoice.paid_amount)) == half
        assert invoice.status == "partially_paid"


async def test_a_replay_after_the_invoice_is_fully_paid_still_returns_the_first_result(client, finance, controller):
    invoice_id, total = await _payable_invoice(client, finance, controller)
    ref = unique("PAY")
    body = {"amount": str(total), "method": "bank", "reference": ref}
    first = await client.post(f"/api/v1/invoices/{invoice_id}/payments", headers=finance["headers"], json=body)
    assert first.status_code == 200 and first.json()["status"] == "paid"
    again = await client.post(f"/api/v1/invoices/{invoice_id}/payments", headers=finance["headers"], json=body)
    assert again.status_code == 200, again.text
    assert again.json()["ledger_entry_id"] == first.json()["ledger_entry_id"]


async def test_a_reference_reused_for_a_different_amount_is_refused(client, finance, controller):
    invoice_id, total = await _payable_invoice(client, finance, controller)
    ref = unique("PAY")
    quarter = (total / 4).quantize(Decimal("0.01"))
    ok = await client.post(f"/api/v1/invoices/{invoice_id}/payments", headers=finance["headers"],
                           json={"amount": str(quarter), "method": "bank", "reference": ref})
    assert ok.status_code == 200
    other = await client.post(f"/api/v1/invoices/{invoice_id}/payments", headers=finance["headers"],
                              json={"amount": str(quarter * 2), "method": "bank", "reference": ref})
    assert other.status_code == 422
    assert other.json()["code"] == "payment_reference_reused"
