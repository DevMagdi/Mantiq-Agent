"""Every id-bearing read route must refuse another tenant's row.

The isolation tests so far pin individual endpoints. This one sweeps the surface: it seeds a
second tenant with a full demo dataset, takes one real id of every tenant-scoped model from it,
and calls every GET route that accepts such an id as a normal user of the first tenant. A 200 is a
leak: the caller just read a row that belongs to somebody else.

Only a 404 counts as a refusal, and the caller is the strongest principal in the first tenant, because
a 403 proves nothing: it means the caller was stopped before the row was looked up, so the sweep would
pass on a route whose tenant check never runs (demand a permission nobody holds and every route
answers 403 while the sweep stays green). A 422 is reported on its own for the same reason - the
request never reached the handler. A 5xx is a different bug: the row was found and the handler broke.
"""
from __future__ import annotations

from sqlalchemy import select
from tenant_db import bind

from app.db.models import entities as E
from app.db.session import SessionLocal
from app.main import app
from app.services import seed

# path parameter -> the model that parameter identifies
PARAM_MODEL = {
    "rfq_id": E.RFQ,
    "pr_id": E.PurchaseRequisition,
    "po_id": E.PurchaseOrder,
    "invoice_id": E.SupplierInvoice,
    "receipt_id": E.GoodsReceipt,
    "supplier_id": E.Supplier,
    "budget_id": E.Budget,
    "entry_id": E.JournalEntry,
    "thread_id": E.MessageThread,
    "call_id": E.VoiceCall,
    "package_id": E.AuditPackage,
    "extraction_id": E.ExtractionResult,
    "approval_id": E.Approval,
    "message_id": E.NegotiationMessage,
    "user_id": E.User,
    "key_id": E.ApiKey,
    "run_id": E.AgentRun,
    "notification_id": E.Notification,
    "override_id": E.BudgetOverride,
    "code": None,  # ambiguous (GL account vs cost centre): covered by its own tests
    "job_id": None,
    "session_id": None,
    "request_id": None,
    "line_id": None,
    "question_id": None,
    "field_id": None,
}

# Routes that are cross-tenant by design (platform operator only) or public by token.
EXEMPT_PREFIXES = ("/api/v1/platform", "/api/v1/public", "/api/v1/auth", "/api/v1/meta", "/api/v1/inbound")

# A route whose tenant check runs *after* a required query parameter: without the parameter FastAPI
# answers 422 and the handler is never entered, so the probe has to carry one.
PROBE_QUERY = {"/api/v1/rfqs/{rfq_id}/manual-script": {"supplier_id": "supplier_id"}}

# Bodies that get a write probe past its own validation. Without them the handler never runs, the
# tenant check never runs, and the 422 looks like a refusal.
WRITE_BODIES = {
    "/api/v1/rfqs/{rfq_id}/request-approval": {"offer_ids": ["sweep-probe"]},
    "/api/v1/approvals/{approval_id}/decide": {"decision": "approve"},
    "/api/v1/budgets/{budget_id}/overrides": {"ref_type": "requisition", "ref_id": "sweep-probe",
                                              "amount": "1", "reason": "sweep probe"},
    "/api/v1/inbox/threads/{thread_id}/reply": {"body": "sweep probe"},
    "/api/v1/invoices/{invoice_id}/payments": {"amount": "1", "method": "bank_transfer",
                                               "reference": "sweep-probe"},
}


async def _second_tenant_ids() -> dict[str, str]:
    # Unbound on purpose for the two tenant lookups below: the tenant table is the one an unbound
    # session may read, and this fixture has to name a tenant before it can bind to one.
    async with SessionLocal() as session:
        tenant = (await session.execute(select(E.Tenant).where(E.Tenant.slug == "isolation-co"))).scalar_one()
        first = (await session.execute(select(E.Tenant).where(E.Tenant.slug == "nile"))).scalar_one()
        # Everything below belongs to the second tenant, and a least-privilege connection cannot write
        # a tenant-scoped row with no tenant bound: the WITH CHECK clause refuses it. Binding here is
        # what lets this sweep run against the same role a deployment uses.
        await bind(session, tenant.id)
        if not (tenant.settings or {}).get("demo_seeded"):
            await seed.seed_demo(session, tenant)
            tenant.settings = {**(tenant.settings or {}), "demo_seeded": True}
            await session.commit()
        ids: dict[str, str] = {}
        for param, model in PARAM_MODEL.items():
            if model is None or not hasattr(model, "tenant_id"):
                continue
            row = (await session.execute(
                select(model).where(model.tenant_id == tenant.id).limit(1)
            )).scalars().first()
            if row is None:
                row = await _clone_into(session, model, tenant.id, source_tenant_id=first.id)
            if row is None:
                row = await _minimal_row(session, model, tenant.id)
            if row is not None:
                ids[param] = row.id
        await session.commit()
    return ids


async def _clone_into(session, model, tenant_id: str, source_tenant_id: str):
    """A row of `model` that belongs to the second tenant, cloned from the first tenant's.

    The sweep only needs an id that really belongs to the other tenant; the endpoint must refuse it
    before it reads any field, so the values do not matter. Cloning keeps the fixture honest (a real
    row, real foreign keys) without hand-building seven models' worth of required columns.
    """
    # Read the source under the first tenant's binding, then write under the second's: with the
    # policies in force a session sees one tenant at a time, and this sweep has to run as the role a
    # deployment uses, not as an owner that bypasses them.
    await bind(session, source_tenant_id)
    source = (await session.execute(select(model).limit(1))).scalars().first()
    await bind(session, tenant_id)
    if source is None:
        return None
    values = {}
    for column in model.__table__.columns:
        if column.name in {"id", "tenant_id", "created_at", "updated_at"}:
            continue
        value = getattr(source, column.name, None)
        if isinstance(value, str) and column.unique:
            value = f"{value}-b{source.id[:6]}"
        values[column.name] = value
    clone = model(tenant_id=tenant_id, **values)
    session.add(clone)
    try:
        await session.flush()
    except Exception:  # noqa: BLE001 - a model we cannot clone stays uncovered, and says so
        await session.rollback()
        return None
    return clone


def _routes() -> list[tuple[str, str]]:
    """The GET surface, read from the OpenAPI schema (the routers are mounted, not flattened)."""
    out = []
    for path, operations in app.openapi()["paths"].items():
        if "get" not in operations:
            continue
        if path.startswith(EXEMPT_PREFIXES):
            continue
        params = [seg[1:-1] for seg in path.split("/") if seg.startswith("{") and seg.endswith("}")]
        if len(params) == 1 and params[0] in PARAM_MODEL and PARAM_MODEL[params[0]] is not None:
            out.append((path, params[0]))
    return sorted(out)


async def test_no_read_route_returns_another_tenants_row(client, admin, second_tenant):
    ids = await _second_tenant_ids()
    assert ids, "the second tenant must have seeded rows for this sweep to prove anything"

    leaks, broken, refused_on_permission, unreached, skipped = [], [], [], [], []
    for path, param in _routes():
        if param not in ids:
            skipped.append((path, param))
            continue
        url = path.replace("{" + param + "}", ids[param])
        query = {name: ids[key] for name, key in PROBE_QUERY.get(path, {}).items()}
        resp = await client.get(url, headers=admin["headers"], params=query)
        if resp.status_code == 200:
            leaks.append((url, resp.text[:120]))
        elif resp.status_code >= 500:
            broken.append((url, resp.status_code, resp.text[:120]))
        elif resp.status_code == 403:
            refused_on_permission.append(url)
        elif resp.status_code != 404:
            unreached.append((url, resp.status_code, resp.text[:120]))

    assert not leaks, f"cross-tenant reads returned 200: {leaks}"
    assert not broken, f"routes broke on a foreign id instead of refusing it: {broken}"
    assert not refused_on_permission, (
        "these routes answered 403 for another tenant's id, and a permission refusal cannot stand in "
        "for an isolation proof: the caller was stopped before the row was looked up. Probe as a "
        f"principal that holds the permission: {refused_on_permission}"
    )
    assert not unreached, (
        "these routes answered neither 200, 403, 404 nor 5xx, so the request never reached the tenant "
        f"check (a 422 is a missing parameter or body field): {unreached}"
    )
    assert not skipped, (
        "these routes take an id the sweep could not build for the second tenant, so they are "
        f"unproven: {skipped}"
    )
    assert len(_routes()) >= 30, f"the sweep must cover the whole id-bearing read surface, saw {len(_routes())}"


# Write routes that take another tenant's row id. Each must refuse before it mutates anything.
WRITE_PROBES = [
    ("post", "/api/v1/invoices/{invoice_id}/approve", {"invoice_id": "invoice_id"}),
    ("post", "/api/v1/invoices/{invoice_id}/match", {"invoice_id": "invoice_id"}),
    ("post", "/api/v1/purchase-orders/{po_id}/send", {"po_id": "po_id"}),
    ("post", "/api/v1/purchase-orders/{po_id}/close", {"po_id": "po_id"}),
    ("post", "/api/v1/rfqs/{rfq_id}/dispatch", {"rfq_id": "rfq_id"}),
    ("post", "/api/v1/rfqs/{rfq_id}/close", {"rfq_id": "rfq_id"}),
    ("post", "/api/v1/rfqs/{rfq_id}/request-approval", {"rfq_id": "rfq_id"}),
    ("post", "/api/v1/receipts/{receipt_id}/confirm", {"receipt_id": "receipt_id"}),
    ("post", "/api/v1/invoices/{invoice_id}/payments", {"invoice_id": "invoice_id"}),
    ("post", "/api/v1/approvals/{approval_id}/decide", {"approval_id": "approval_id"}),
    ("post", "/api/v1/budgets/{budget_id}/overrides", {"budget_id": "budget_id"}),
    ("post", "/api/v1/inbox/threads/{thread_id}/reply", {"thread_id": "thread_id"}),
]


async def test_no_write_route_acts_on_another_tenants_row(client, admin, second_tenant):
    ids = await _second_tenant_ids()
    leaks, broken, refused_on_permission, unreached, ran = [], [], [], [], 0
    for method, template, params in WRITE_PROBES:
        if any(ids.get(key) is None for key in params.values()):
            continue
        url = template
        for placeholder, key in params.items():
            url = url.replace("{" + placeholder + "}", ids[key])
        resp = await getattr(client, method)(url, headers=admin["headers"],
                                             json=WRITE_BODIES.get(template, {}))
        ran += 1
        if resp.status_code < 400:
            leaks.append((url, resp.status_code, resp.text[:120]))
        elif resp.status_code >= 500:
            broken.append((url, resp.status_code, resp.text[:120]))
        elif resp.status_code == 403:
            refused_on_permission.append(url)
        elif resp.status_code != 404:
            unreached.append((url, resp.status_code, resp.text[:120]))
    assert ran >= 6, f"the write sweep must cover a real surface, ran {ran}"
    assert not leaks, f"cross-tenant writes were accepted: {leaks}"
    assert not broken, f"write routes broke on a foreign id instead of refusing it: {broken}"
    assert not refused_on_permission, (
        "these write routes answered 403, which is the permission gate and not the tenant check: "
        f"{refused_on_permission}"
    )
    assert not unreached, (
        f"these write routes never reached the handler, so nothing was proven: {unreached}"
    )


async def _minimal_row(session, model, tenant_id: str):
    """The smallest real row of `model` for the second tenant.

    The demo seed creates no budget, journal entry, extraction, voice call or agent run, and the
    clone needs a source row to copy. These five models only need a handful of columns, so the sweep
    builds them directly rather than leaving nine routes unproven.
    """
    from datetime import UTC, datetime, timedelta
    from uuid import uuid4

    stamp = uuid4().hex[:8]
    now = datetime.now(UTC)
    name = model.__name__
    if name == "Budget":
        row = model(tenant_id=tenant_id, code=f"SWEEP-{stamp}", name="Sweep budget", name_ar="ميزانية",
                    period_start=now - timedelta(days=1), period_end=now + timedelta(days=30),
                    amount="1000", currency="EGP")
    elif name == "JournalEntry":
        row = model(tenant_id=tenant_id, number=f"SWEEP-{stamp}", status="draft", memo="sweep")
    elif name in {"ExtractionResult", "VoiceCall", "AgentRun"}:
        rfq_id = await _any_id(session, E.RFQ, tenant_id)
        supplier_id = await _any_id(session, E.Supplier, tenant_id)
        if rfq_id is None or supplier_id is None:
            return None
        if name == "ExtractionResult":
            row = model(tenant_id=tenant_id, rfq_id=rfq_id, supplier_id=supplier_id, status="pending",
                        needs_review=False)
        elif name == "VoiceCall":
            row = model(tenant_id=tenant_id, rfq_id=rfq_id, supplier_id=supplier_id, status="completed",
                        provider="fake", started_at=now, ended_at=now)
        else:
            row = model(tenant_id=tenant_id, kind="negotiation", status="completed", ref_type="rfq",
                        ref_id=rfq_id, started_at=now, finished_at=now)
    else:
        return None
    session.add(row)
    try:
        await session.flush()
    except Exception:  # noqa: BLE001 - a model we cannot build stays uncovered, and says so
        await session.rollback()
        return None
    return row


async def _any_id(session, model, tenant_id: str):
    return (await session.execute(select(model.id).where(model.tenant_id == tenant_id).limit(1))).scalar_one_or_none()
