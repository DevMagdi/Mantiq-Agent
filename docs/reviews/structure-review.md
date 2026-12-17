# The repository as structure — layering, duplication, boundaries

Scope: `backend/app` (30,855 lines over 267 modules), `backend/tests` (20,955 lines over 118 files),
`frontend/src` (12,420 lines of pages and components), the migration chain, and the docs that describe
them. This pass read the thing as a shape rather than hunting defects: what depends on what, what is
written twice, what is dead, what is one function doing four jobs, and where a rule lives in twelve
places instead of one.

Method: the import graph was built from the AST of every module (not grep), the layer edges and the
strongly-connected components were computed, function bodies were compared after identifier
normalisation, and every claim below names the file and the function. Four findings were fixed, each
with a test that holds it; the rest are proposed with the shape of the change and its risk. Nothing
large was refactored on a green tree.

Counts are from this tree (`main` at `87a4c98`).

---

## Fixed here

### 1. The service layer imported the API layer (cost: a worker pulls FastAPI's router in)

`app/services/common.py:12` and `app/services/extraction.py:742` did `from app.api.ws import publish`.
That wrapper was three lines over `services.events.bus.publish_soon`, so the dependency bought
nothing and cost the architecture its stated direction: `docs/ARCHITECTURE.md` says services carry no
HTTP concerns, and two of them could not be imported without the WebSocket router. Any worker process
that imported `services.common` (the outbox consumer, a celery task, a CLI command) loaded
`app.api` with it.

`publish()` now lives beside the bus in `app/services/events.py`; `app/api/ws.py` keeps its hub and
its `broadcast` and nothing else. `tests/test_structure_layering.py` holds it three ways: an AST scan
that no module under `app/services` imports `app.api`, a subprocess import proving a service import
does not load the api package, and one publish path. Three of its six tests fail on the tree before
the fix (verified by reverting the three files).

### 2. The tenant-scoped fetch rule was written twelve times (cost: the thirteenth copy can leak)

The same three lines — select by `id` AND `tenant_id`, or raise `NotFound` — appeared in twelve route
modules: `PurchaseOrder` three times (`accounting.py:_tenant_po`, `orders.py:_tenant_po`,
`documents.py:_po`), `SupplierInvoice` twice, `Supplier` twice, `RFQ` twice, plus `JournalEntry`,
`Budget`, `PurchaseRequisition` and `GoodsReceipt`. Two halves of that rule are load-bearing: the
tenant half is what stops a foreign id returning another tenant's row, and the 404 (never 403) is what
keeps the answer from being an existence oracle. Twelve copies meant a thirteenth route could drop the
tenant half and still find a row.

`app/api/deps.py:tenant_row` is the rule once; each module keeps its named one-line wrapper so call
sites and messages are untouched. `tests/test_api_tenant_row.py` covers the helper on its own (own
tenant, foreign tenant, missing row, six malformed ids that must be 404 and not 500), asserts a
foreign row and a missing row refuse identically, and walks the routes: a second tenant's admin
reading the first tenant's PO gets 404, two simultaneous reads both get 404, and a role revoked
between two requests gets 403.

### 3. A dead duplicate of the LLM provider factory (cost: a silent fake in production)

`app/agents/llm/providers.py:env_configured_provider` had no caller and duplicated
`agents/llm/__init__.py:default_provider` with one difference that matters: it returned `None` where
the strict copy raises `ProviderNotConfigured`. Deleted. The other unreferenced function,
`app/core/security.py:constant_time_equals`, is left in place — it is a two-line primitive that an
hmac comparison will want — but it is dead today; delete it or use it.

### 4. The architecture doc's counts had drifted

`docs/ARCHITECTURE.md` said "one Alembic chain (0001→0012)" and "15 pages over 17 routes". The chain
is `0001→0030` with a single head, there are 25 page files and 27 routes, and the model file declares
86 tables. Corrected.

---

## Proposed, ranked by what it costs to leave

### P2 — one exception carries its code in an attribute, the other in its prose

`app/services/budget.py:42 BudgetError` has no `code`, so `app/api/v1/budget.py:62 _service_error`
recovers it by substring-matching the message (`"already covers that scope"` → `budget_overlap`).
Compare `app/services/accounting.py:AccountingError`, which carries `.code`, and
`app/api/v1/accounting.py:36 _accounting_error`, which simply reads it. Cost: rewording a service
message silently changes the code the UI translates, and any new `BudgetError` falls through to the
generic `budget_rule` — the Arabic map then shows "something went wrong" for a refusal that has a
precise action behind it. Shape: add `code: str` to `BudgetError`, set it at the 16 raise sites
(keeping every message), have `_service_error` return `exc.code`. Risk: low-medium; the frontend
`REASON_CODES` map and the existing refusal tests are the guard, and the diff is mechanical but wide.

### P2 — `agents` and `services` import each other

`app/agents/*` imports services 32 times and `app/services/*` imports `app/agents` 19 times. No module
pair forms a cycle (the SCC check is empty), but the package arrow points both ways, which is why the
deterministic policy engine — the gate the whole design rests on — sits inside the package that the
services it guards import back. Cost: neither layer can be reasoned about or tested alone, and the
"the LLM proposes, the policy engine disposes" boundary is a folder boundary that does not exist.
Shape: move `agents/policy_engine.py` and `agents/guardrails.py` to `app/services/` (or a new
`app/domain/`), leaving `agents/` as orchestration only. Risk: medium — 19 import sites, no behaviour
change, but a wide diff that wants its own branch and the full suite as the proof.

### P2 — `app/core` depends on the ORM models

`app/core/audit.py:29` imports `AuditLog`, `app/core/crypto.py:18` imports `Tenant`, and
`app/db/session.py` imports `app/core/config`, so the two packages are entangled in both directions
at package level. Cost: the crypto and audit primitives cannot be unit-tested without the model graph,
and "core is infrastructure with no domain knowledge" is not true. Shape: `audit()` taking the row
class as a parameter, or moving both functions to `app/services/`. Risk: medium — the audit log is
hash-chained and its tests (`test_audit_chain.py`) are the guard.

### P3 — god functions (all named, none touched)

| Function | Size | Why it is expensive |
| --- | --- | --- |
| `app/agents/policy_engine.py:149 evaluate_outgoing` | 107 lines, 47 branches | every money rule in one function; a new rule is a new branch in a body nobody holds whole |
| `app/services/extraction.py:334 extract_offer` | 228 lines, 43 branches | plus `_build_offer` at 100 lines beside it: the reply-to-offer path has no seam to test a stage at |
| `app/services/intake.py:127 parse_spreadsheet` | 111 lines, 43 branches | column mapping, type coercion and validation interleaved |
| `app/adapters/registry.py:63 build` | 40 branches | a 200-line if-ladder over provider names; each branch is independently testable but is not |
| `app/services/messaging.py:173 send_message` | 157 lines, 31 branches | channel choice, template render, policy check, send and record in one body |
| `app/api/v1/rfq.py:657 inbound` | 114 lines, 26 branches | a webhook handler doing routing, extraction, notification and commit |

Shape: per-provider builder functions in `registry.build` (pure, no behaviour change — start here);
per-rule functions in `policy_engine` returning `Decision` fragments, composed by `evaluate_outgoing`;
`extract_offer` split at the boundaries `_build_offer` already implies. Risk: low for the registry,
medium-high for the policy engine — do that one with the money tests open, not at the end of a day.

### P3 — `app/api/v1/rfq.py` is a god module

1,097 lines, 38 routes, 26 commits — 1.6× the next largest module (`admin.py`, 905 lines). Cost: every
RFQ change touches one file and conflicts with any parallel work on it; the commit boundary is spread
over 38 handlers. Shape: split by concern — `rfq.py` (CRUD, board, detail), `rfq_dispatch.py`
(send/preview/remind/voice), `rfq_extraction.py` (inbound, field verification, comparison) — sharing
`tenant_row` and one router prefix. Risk: low behaviourally (routes register by path); the check is
that the OpenAPI path set is identical before and after.

### P3 — the outbox commits inside the service — CORRECTED: the proposal below was wrong

`app/services/outbox_dispatch.py:209` commits once per event inside the pass, and
`app/services/bootstrap.py:359` commits once at the end of a bootstrap run. Every other service leaves
the commit to its caller (134 of the 148 `commit()` calls are in `app/api`, 12 in
`cli.py`/`main.py`/the worker, and these two in services).

The original proposal here was to move the outbox commit to the worker. That was wrong, and the code
says why: the send has already left the process when the row is marked published, so a commit that
happens once per pass would re-send the whole batch after a crash between the send and the commit.
At-most-once for a delivered batch is worth more than a uniform commit boundary. The property is now
pinned by `tests/test_outbox_commit_boundary.py` (a pass that dies mid-way: the delivered event is
durable, the one in flight is still pending), which fails if the per-event commit is replaced by a
flush. `bootstrap` commits once at the end of its own job and is not called inside a request.

### P4 — two bilingual catalogues with the same shape

`app/services/messages.py` (key → `{ar, en}` single lines) and `app/services/notifications.py`
(key → `{ar, en}` title+body tuples) are the same idea with two renderers. Cost: a new message needs a
decision about which file, and a missing translation has two places to hide. Shape: one catalogue with
`single()` and `titled()` renderers. Risk: low.

### P4 — test organisation

Healthy overall: 118 files, a 0.68 test-to-code ratio, real service-level tests for the money paths
(`test_services_accounting.py`, `test_services_invoicing.py`, `test_services_p2p.py`,
`test_services_receiving.py`), and almost no mock assertions anywhere (two files mention
`assert_called`) — which is why the suite survives refactors. What is thin:

* `app/adapters/registry.py` — the 40-branch builder has no direct test; it is exercised only through
  whichever provider each API test happens to configure.
* `app/services/embeddings.py`, `app/services/features.py`, `app/core/logging.py` — reached only
  transitively.
* The budget domain is spread over four files, and two of them walk the same override-through-one-
  document path (`test_api_budget.py:test_an_override_lets_one_document_exceed_the_cap_and_records_who_and_why`
  and `test_api_budget_routes.py:test_a_grant_lets_one_document_through_and_is_listed_back`). A change
  to override semantics has two places to update and one can be missed; keep one, point the other at
  the service-level proof.

### P4 — frontend structure

`src/lib/types.ts` (1,449 lines) hand-mirrors the Pydantic payloads, and `PurchaseOrderDetailPage.tsx`
(1,303) and `RfqDetailPage.tsx` (980) are god components. `src/lib/permissions.ts` duplicates the RBAC
strings, but `backend/tests/test_frontend_permissions.py` asserts the subset, so drift fails the suite
— that one is held. Shape: generate `types.ts` from the FastAPI OpenAPI schema (a script plus a CI
diff), split the two detail pages by panel. Risk: low for the types, medium for the pages.

---

## Checked and found honest

* **Migration chain.** Linear `0001→0030`, one head (`alembic heads` agrees), `test_migrations_match_models.py`
  compares schema to models, and 0030 exists because `alembic check` found real drift. Three of the
  thirty (0014 drop, 0025 add-then-declare, 0030 parity) correct earlier migrations rather than add
  features — the price of writing schema ahead of the models, not dishonesty.
* **Config and secrets.** `app/core/config.py` is the only reader of the environment (the live-smoke
  script and the CLI read their own knobs); secrets default to empty; `APP_ENV=prod|staging` refuses
  the published demo password and refuses fake providers; `CloudWhatsAppProvider.verify_webhook`
  fails closed on an empty app secret. No secret is logged and no secret has a usable default.
* **Error handling.** One envelope (`core/errors.py` problem+json), and only `main.py`,
  `core/errors.py` and `core/rate_limit.py` touch FastAPI outside `app/api`. Two bare
  `except Exception: pass` exist and both are justified in place (SQLite has no row locks; an SMTP
  `quit()` failure after a send must not mask the send).
* **Circular imports.** None. The AST SCC pass over all 267 modules is empty.
* **Dead modules.** None: every module under `app/` is reachable from an entry point or a test.
