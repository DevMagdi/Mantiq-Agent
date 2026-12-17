# `backend/app/api/v1/**` — code review as a senior technical lead

Scope: the ten route modules (5,507 lines, 305 direct query sites). Every module was read end to end
rather than sampled; `app/services`, `app/workers`, `app/models` and `migrations` were read only to
check what a route may rely on, and were not edited.

Method: each fix is its own commit with a test that fails without it (verified by stashing the fix and
re-running). Full suite after the changes: **1,266 passed, 1 skipped**, three consecutive runs, identical
counts (61.34s / 61.67s / 61.90s), plus one confirmation run after rebasing onto `origin/main`
(1,266 passed, 1 skipped, 63.17s).

---

## P0 — money and authority

### 1. The approval chain and the approver's limit are chosen by a number the client sends

`POST /rfqs/{id}/request-approval` (`rfq.py:start_approval`) takes `amount` from the request body and
passes it straight into `approval.request_approval`, which uses it to select the chain
(`resolve_chain(... amount ...)`) and stores it on every `Approval` row. `approval.decide` then compares
`approval.amount` with the approver's limit before allowing the decision.

So a caller with `rfq:update` + `comparison:read` can request approval for `amount: "1"` on a 2,000,000
EGP award: the chain collapses to the cheapest step, and the limit gate compares 1 against the limit.
The number that authorises the spend is the one the requester typed.

Not fixed here because the correct basis is a domain decision, not a route detail: the screen sends the
selected offer's `tco_total`, while `Offer.total_base` is what the award path records.

Recommendation (cheapest correct option): in `request_approval`, derive the amount from the named
`offer_ids` server-side and refuse a payload amount that disagrees beyond a cent, then have the route
stop accepting `amount` at all. Cost: one function in `app/services/approval.py` plus a test; the UI keeps
sending `amount` until it is dropped, and the route rejects a mismatch.

### 2. A per-RFQ reminder route runs a tenant-wide sweep

`POST /rfqs/{rfq_id}/reminders` (`rfq.py:reminders`) checks that the RFQ exists and belongs to the tenant,
then calls `send_reminders(ctx.session, ctx.tenant)` — which iterates **every** RFQ of the tenant, messages
suppliers, and auto-closes expired ones. The `rfq_id` in the path does nothing except authorise the call.

Fix: `send_reminders(session, tenant, *, rfq_id: str | None = None)` and filter the query; the route passes
its id. Two lines in the service (not my slice), one in the route.

---

## P1 — fixed, each with a test that fails without it

| Fix | Where | What was wrong |
| --- | --- | --- |
| One pagination rule | new `pagination.py`; `rfq.list_rfqs`, `intake.list_prs`, `intake.suppliers`, `orders.list_pos`, `admin.audit_log`, `admin.agent_runs` | `page=0` → negative `OFFSET` (a 500 from PostgreSQL for a mistyped page); `page_size=100000` → whole-table `LIMIT`; the PO list clamped the limit but computed the offset from the raw size |
| One upload limit | new `uploads.py`; `intake.excel_preview/voice/scan/import_suppliers`, `channels.send_whatsapp_document` | voice intake, supplier import and the WhatsApp document route read the body with **no** limit; excel preview read first and compared after |
| Public form upload refused | `admin.public_form_upload` | read the file, stored nothing, and recorded a quote with every line at price **1** — an invented offer in the verification queue |
| Invoice money validated | `orders.InvoiceIn/InvoiceLineIn` | `parse_decimal(...) or Decimal("0")` turned `"n/a"` into 0: a line of zero quantity at zero price, recorded and matched as a real invoice |
| Reserved tenant settings | `admin.patch_settings` | `GET` hid `wrapped_dek`; `PATCH` merged it — a `settings:update` user could replace the key that encrypts every tenant secret |
| Notification read scope | `admin.mark_read` | tenant-wide filter: any user could mark a colleague's notification read |
| Refresh CSRF | `identity.refresh` | `if csrf_cookie and ...` skipped validation for a caller that simply omitted the cookie, and still rotated the refresh token |
| Email test send off the loop | `admin_email.test_email_config` | blocking `smtplib` (20s timeout) called directly in an async route, stalling the worker |
| Refused call is a refusal | `channels.place_call` | route declared `201`, returned `201` with `ok:false` whenever the voice service refused |
| Transcription language | `channels.assistant_transcribe` | accepted `locale`, transcribed with a hard-coded `"ar"` |
| Override revoke scope | `budget.revoke_budget_override` | path budget was decoration: any override id could be revoked through any budget's URL |
| Tenant in the ledger derivation | `budget._sums`, `budget.get_budget` | filtered by `budget_id` alone; relied on RLS, which SQLite and `TENANT_RLS_ENABLED=false` do not provide |
| Missing parent is a 404 | `rfq.verify_extraction`, `rfq.request_missing` | `scalar_one()` on an orphaned extraction → 500 after the extraction was already marked verified; the verification notification committed separately from the verification |
| Unreadable simulated price | `rfq.simulate_reply` | `Decimal("abc")` → 500; a negative price entered the pipeline |
| Negative weight | `rfq.set_weights` | `{"price": 2.0, "lead_time": -1.0}` sums to 1.0 and scored slower delivery as better |
| Identity payloads | `identity.UserIn`, `identity.LimitIn` | empty `roles` → `IndexError` 500; `Decimal("abc")` → 500; a negative approval ceiling stored |
| Capabilities honesty | `admin.capabilities` | `voice_calling: ... != "fake" or True` — always true, so the operator's list claimed live calls on the fake adapter |

---

## P2 — reported, not fixed (design decisions with a cost)

1. **Supplier capability tokens in an RFQ read.** `GET /rfqs/{id}` returns `token` for every invitation.
   That token is the signed web-form capability: any `rfq:read` holder (including the requester role) can
   submit a quote as the supplier. Fix: drop the field (the frontend does not read it) or return a
   short-lived re-issued link to `rfq:send` only.
2. **PII export behind a read permission.** `GET /data-export?subject_email=...` needs only `settings:read`,
   which every role holds, so a warehouse user can export any subject's bundle. Fix: `settings:update` or
   a dedicated `privacy:export`.
3. **`GET /taxonomy` loads the whole table** and filters in Python (normalisation-aware, which is why the
   fix is not a one-line `ilike`). Fix: SQL prefilter on `name`/`name_ar`/`keywords` plus a page bound, with
   the normalised pass over the matched subset only.
4. **`PATCH /rfqs/{id}` can move the state machine and enable autonomous negotiation.** `stage` accepts any
   value (a `cancelled` RFQ can be set back to `sent`), and `mode: "auto"` is accepted with `rfq:update`
   alone — `negotiation:auto` is only enforced on `PUT /policy`. Fix: allow-list transitions and check
   `negotiation:auto` in the patch.
5. **`can_decide` in the approval inbox lies for admins.** It returns true for any `admin` role, while
   `approval.decide` refuses an administrator bypass on purpose. Fix: ask the service for eligibility.
6. **`GET /purchase-orders/{id}/lifecycle` writes** (`record=True` + commit) on a read route.
7. **A client-supplied invoice total** that contradicts the lines is stored; the match flags it afterwards.
   Fix belongs in `invoicing.create_invoice` (recompute and refuse a mismatch).
8. **Sends that skip the invitation check**: `post_message`, `simulate_reply`, `negotiate`, `send_whatsapp`
   accept any tenant supplier, not necessarily one invited to the RFQ.
9. **N+1 in three list routes**: `list_extractions` (one supplier query per row, up to 100),
   `approvals` (one RFQ plus one chain query per row), `platform_tenants` (two queries per tenant).
10. **Duplication**: five copies of "fetch this row for my tenant or 404" and three variants of the list
    response shape. A `tenant_scoped(model)` helper and a `page_response()` helper would remove the drift
    the pagination bug came from.
11. **`create_user` without a password** stores a random unknown one and sends no invite: the account exists
    and nobody can sign in. Either send an invite or make the password required.

---

## By module

- **`rfq.py` (1,058 lines, ~90 query sites).** The densest module and where the P0s live. Business logic in
  handlers: the budget release on close, the offer/recommendation flow, and the whole inbound webhook
  (`inbound`, 110 lines) which resolves a tenant from a caller-supplied header and opens its own session
  with no tenant bound (so under RLS it fails closed and silently). Fixed: 404s, price validation, weights,
  pagination. Reported: client-supplied approval amount, tenant-wide reminders, invitation token in the
  detail response, `request-approval` amount.
- **`admin.py` (876 lines).** A grab-bag: analytics, audit, notifications, settings, integrations, billing,
  retention, platform, public. Fixed: pagination, reserved settings keys, notification scope, capabilities
  tautology, public upload. Reported: PII export permission, `next()` on integration snapshot (now
  unreachable because `save` validates the kind), `patch_settings` `setattr` over a fixed model (safe today,
  fragile).
- **`intake.py` (683 lines).** Cleanest of the large modules: tenant filters everywhere, explicit audits.
  Fixed: pagination, upload limits. Reported: taxonomy full-table load, the classifier run per line inside
  `get_pr`, missing audit lines on `/intake/scan` and `/intake/email` (both create a requisition silently).
- **`budget.py` (654 lines).** The best-defended module: page caps, `with_for_update`, refusal codes,
  `_sums` tested against the service derivation. Fixed: the two tenant-filter gaps and the override revoke
  scope. Reported: `_budget_view` runs `_scope` per row (two extra queries per envelope in a list).
- **`orders.py` (475 lines).** Fixed: pagination (including the offset bug), invoice money validation.
  Reported: `HTTPException(502, detail={...})` breaks the RFC 9457 contract every other route follows;
  `_timeline` sorts tz-aware and `datetime.min` together.
- **`channels.py` (522 lines).** Fixed: refused call status, transcription locale, upload limit. Reported:
  `switch_channel` looks the invitation up without the tenant filter; `get_supplier_channels` runs four
  sequential availability probes.
- **`accounting.py` (591 lines).** Uniform error mapping and audit. Reported: `build_package` requires
  `audit_package:read` **and** `audit_package:review`, so procurement cannot assemble a package the auditor
  is meant to review; `patch_cost_center` does not wrap the service call (harmless today only because
  `update_cost_center` cannot raise).
- **`identity.py` (424 lines).** Fixed: CSRF, payload validation. Reported: `update_me`/`update_user` use
  `setattr` over the payload dict (safe only while the models stay closed); `me` builds the inbound address
  by string-splitting the public URL.
- **`documents.py` (94 lines).** No findings beyond the `Content-Disposition` filename coming straight from
  `invoice.number` (a quote or newline in a number is a broken header).
- **`admin_email.py` (130 lines).** Fixed: the blocking send. The secret handling is correct: write-only,
  masked, never echoed.

## What a reviewer should look at next

`rfq.inbound` (tenant from a header, no tenant bound on the session, no signature for the email branch) is
the largest remaining risk in this slice and is closer to a design change than a route fix.
