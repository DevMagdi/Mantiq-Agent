# Build progress — honest status

Updated: 2026-11-06 (phase 6 — production hardening: vendor gate, browser suite green, shared rate
limiter, WebSocket back-pressure, OTel). This file exists so nobody has to guess what works. Each row
says what is implemented, what is proven by a test, and what genuinely does not exist yet.

Verification commands behind this snapshot. Everything below was executed for this phase; real output
is pasted in `docs/PR_PHASE5.md`.

```bash
cd backend && pytest tests                              # prints its own pass/skip counts
cd backend && ruff check app tests                      # must end: All checks passed
python scripts/e2e_journeys.py                          # 15 named journeys (two replicas + real Redis +
                                                        # Twilio-shaped + Anthropic-shaped servers)
cd frontend && npm run typecheck && npm run lint && npm run test && npm run build   # vitest prints its own count
cd frontend && npm run e2e                              # Playwright prints its own count (Chromium)
cd frontend && npm run e2e:local                        # the same specs, CDN-less (this sandbox)
```

No pass counts are written in this file on purpose. The previous snapshot claimed a backend total of
813 and a clean ruff run while the suite was already past 980 and ruff reported three errors, and
nothing could catch that because a number in a status file is not checked by anything. The commands above
print the numbers themselves; `tests/test_progress_doc_has_no_test_counts.py` keeps it that way.

The PostgreSQL-only proofs (RLS isolation, concurrency invariants, the migration chain) run on every
push in the CI job `postgres` (real PostgreSQL 16), as do the concurrency invariants against the live
API; the 50-user load run was measured in phase 4 and has not been re-measured since — the numbers
below are labelled with the phase they were measured in. This phase adds CI job `e2e`: migrate →
bootstrap → seed → serve against real PostgreSQL + Redis → Chromium suite. Locally it was executed
CDN-less (`npm run e2e:local`): every spec passes.

## Implemented and tested

| Area | What works | Proof |
| --- | --- | --- |
| Intake | text / Excel / email / WhatsApp / voice-note ingestion, clarification loop, submission | `tests/test_api_intake.py`, `tests/test_api_rfq_lifecycle.py` |
| Taxonomy | UNSPSC classifier with confidence, human-confirmed normalisation | `tests/test_taxonomy.py` (14) |
| Suppliers | master data with Egyptian tax registration and commercial register (with its office), contacts (encrypted), certifications, ratings, discovery + approval gate; seeded firms invented and labelled `demo_data` | `tests/test_adapters.py`, `tests/test_services_award_discovery.py`, `tests/test_seed_open_rfq_offers.py` |
| RFQ | create, dispatch (email/WhatsApp/web form/voice), reminders, auto-expiry, kanban stages, close; offers parsed from replies or recorded by hand from a phone call or e-mail | `tests/test_api_rfq_surface.py`, `tests/test_api_manual_offer.py`, `tests/test_workers.py` |
| Public portal | tokenised quote form and supplier self-service page, no login, masked contacts | `tests/test_services_privacy_portal.py`, `tests/test_public_portal.py` |
| Extraction | per-field provenance, confidence, disagreement detection, injection flagging, verification | `tests/test_services_extraction.py`, `tests/test_extraction_harness.py` |
| Comparison | landed cost, duty, FX, TCO, weighted ranking, matrix, recommendation with number guard | `tests/test_services_award_discovery.py` |
| Negotiation | versioned policy, drafting, guardrail decisions, send-time revalidation, timeline | `tests/test_services_negotiation.py`, `tests/test_negotiation_guardrails.py` |
| Approvals | banded chain, sequential steps, reject / revision / delegate / escalate / split award | `tests/test_services_approval_auth.py`, `tests/test_services_governance.py` |
| Purchase orders | numbering, lines, PDF, Excel, ERP export | `tests/test_api_rfq_surface.py` |
| Goods receipts | warehouse receipt with per-line received/accepted/rejected, carrier, delivery note, over-receipt guard | `tests/test_services_receiving.py` (17), `tests/test_api_post_po.py` |
| Delivery sign-off | requester confirmation (quantity/quality/spec/documents), reject with mandatory comment, PO cannot close before it | `tests/test_services_receiving.py`, `tests/test_api_post_po.py` |
| Three-way match | PO ↔ confirmed receipt ↔ invoice, partial receipts and partial invoicing, 8 issue codes, 0.5% per-line price tolerance | `tests/test_services_invoicing.py` (20), `tests/test_api_post_po.py` |
| Invoice approval | human approval only; a mismatch requires a written override reason that is audited | `tests/test_services_invoicing.py`, `tests/test_api_post_po.py` |
| Payment suggestion | deterministic method/terms/priority with reason codes, always `requires_human_approval` and `execution: outside_platform` | `tests/test_services_invoicing.py` |
| Supplier ledger | invoice/payment entries, outstanding and overdue balances per supplier, no overpayment | `tests/test_services_invoicing.py`, `tests/test_api_post_po.py` |
| Analytics | KPIs, spend by category/supplier, savings by buyer, forecast, Excel export | `tests/test_services_analytics.py` |
| Voice | disclosure-first calls, consent-gated recording, country hours, metering, manual script | `tests/test_services_voice.py` |
| Agents | orchestration graph with human interrupts, 12 audited tools, forbidden verbs refused | `tests/test_agents_graph.py` |
| Security | Argon2id, TOTP MFA, rotating refresh sessions, lockout, RBAC matrix, PII decryption fails closed on a master-key mismatch | `tests/test_services_approval_auth.py`, `tests/test_api_identity.py`, `tests/test_crypto_resilience.py` |
| Privacy | export bundle, erasure request workflow, redaction that keeps commercial records | `tests/test_services_privacy_portal.py` |
| Distributed tracing | Off by default; `OTEL_ENABLED=true` auto-instrumentates FastAPI + SQLAlchemy and exports OTLP/HTTP spans (`OTEL_EXPORTER_OTLP_ENDPOINT`), service `procureai-api`; never breaks boot when the collector is down | `app/core/observability.py`, `tests/test_observability.py` |
| Budget enforcement | Per-tenant mode (`off` / `enforce` / not decided), resolved with its source and effect; one gate every committing route goes through (submit, RFQ creation, the order that hardens the award); refusals carry the envelope, the amounts, the shortfall and the remedies; `off` is reported as `records_only`, never as a silent pass | `tests/test_api_budget.py`, `tests/test_services_budget.py`, `tests/test_budget_lifecycle.py`, `frontend/src/pages/budgets.test.tsx` |
| API keys | `X-API-Key` authentication on `/api/v1/machine/*` (whoami, purchase orders, budgets), closed read-only scope catalogue, SECURITY DEFINER tenant lookup for the pre-tenant resolution, revocation checked on every request | `tests/test_api_api_keys.py`, `tests/test_api_admin.py` |
| Billing | usage metering, invoice generation, usage export | `tests/test_services_award_discovery.py` |
| Admin | users, roles, limits, plants, taxonomy, templates, integrations, API keys, retention, audit | `tests/test_api_admin.py` (26) |
| Integrations (tenant-managed) | **Settings → Integrations** configures `llm` (Anthropic / OpenAI-compatible), `whatsapp` (Meta Cloud API / Twilio), `sms`, `telephony` (Twilio), `email` (real SMTP) and `search` (SerpAPI / Brave) per tenant: per-provider fields, write-only secrets encrypted at rest and masked as `••••last4`, a computed status (`live` / `sandbox` / `not_configured` / `error` / `disabled`), one real vendor call per **Test connection**, `Enable`/`Disable`, and an audit row per change. A complete *and* enabled row outranks the environment for that tenant; disabling hands traffic back to the platform adapter | `tests/test_api_integrations.py` (15, vendor-shaped Twilio/Meta/SerpAPI/SMTP servers), `frontend/src/components/integrations.test.tsx` (8), `scripts/e2e_journeys.py` journeys `integrations` + `integration safety` |
| Workers | five scheduled Celery jobs + beat schedule, run eagerly in tests | `tests/test_workers.py` |
| CLI | migrate, bootstrap, seed-demo, create-tenant, create-user, reset-password, purge, fx-refresh, doctor | `tests/test_cli.py` |
| Frontend | 22 pages across 22 routes, AR-RTL + EN, single navy/gold theme (no light mode, no toggle), collapsible grouped sidebar with a gold active spine, dense tables that scroll inside their card, segmented view/status controls, every page wired to real endpoints, 76 component/interaction/token tests | `frontend/src/**/*.test.ts*`, `npm run build` |
| RBAC gating in the UI | Every route wrapped in `RequirePermission`, settings tabs filtered by permission, dashboard/approvals/activity queries disabled without the read permission, `RestrictedPanel` instead of a 403, supplier balances withheld without `ledger:read` | `frontend/src/components/guard.test.tsx`, `frontend/src/pages/purchaseOrders.test.tsx`, `tests/test_frontend_permissions.py` (UI map ⊆ backend matrix) |
| Design system enforcement | The palette, the single theme and every WCAG AA text pair are asserted against `tokens.css`, so a light-theme media query or a low-contrast tweak fails the build | `frontend/src/styles/tokens.test.ts` (5) |
| Live updates | `/ws` accepted **before** token validation so clients get real close codes (4401/4403), tenant-scoped hub with bounded per-socket queues (a socket 64 frames behind is dropped with code 1013; drops counted on `/metrics`), `type`-keyed frames, JSON or bare `ping` answered with `pong`, 25 s client heartbeat with capped backoff and tab-visibility reconnect | `tests/test_api_ws.py`, `scripts/load_test.py` (44/44 sockets connected under load) |
| PostgreSQL verification | Migration chain `0001→0016` applied from scratch, `alembic check` (no drift), bootstrap + demo seed, 67 RLS policies, append-only refusals, `pg_trgm` indexes and pgvector columns all exercised on a real PostgreSQL 16.2 | `scripts/verify_rls.py` (29/29 PASS locally and in CI), CI job `postgres` |
| Load (phase-4 measurement) | 50 concurrent role-based sessions (reads, requisitions, goods receipts and 44 live WebSockets): 39.5 req/s, p50 15 ms, p95 188 ms, p99 662 ms, 0 errors, 108/108 writes accepted; found and fixed a PII-decryption 500, a hot-loop in the harness and two hot-read N+1s | `scripts/load_test.py`, `docs/LOAD_TEST.md` |
| Concurrency control | The read-modify-write aggregates are locked (`SELECT … FOR UPDATE`) before the check they protect: receipt quantity, invoice payment, journal posting, approval decision. Proven from the outside by firing the same request 5–8× at once | `scripts/concurrency_check.py` (PASS with locks, 400-of-100 received / 6 postings / 5 payments without them), `tests/test_services_receiving.py` (cumulative over-receipt), CI job `postgres` |
| Hot read paths | `analytics.spend_breakdown` and the supplier list batch their lookups instead of querying per row (spend 55 → 5 ms, supplier list 45 → 13 ms) and the dashboard reads the price history once | `tests/test_services_analytics.py`, `tests/test_api_intake.py`, endpoint timings in `docs/LOAD_TEST.md` |
| Post-award screens | PO list with lifecycle filters, PO detail with stepper + receipts + invoice/match tables, receipt/confirm/invoice/approve/payment drawers, supplier balance card | `frontend/src/pages/PurchaseOrdersPage.tsx`, `PurchaseOrderDetailPage.tsx`, `frontend/src/pages/pages.test.tsx` |
| P2P status machine | The eleven stages (requested → in procurement → RFQ sent → offers received → under approval → PO issued → pending receipt → received → confirmed → ready for audit → posted to accounts) derived from the documents, with an append-only transition history and a bilingual rail | `app/services/p2p.py`, `tests/test_services_p2p.py` (17), `tests/test_api_p2p_accounting_e2e.py` |
| Requisition routing | The requesting department creates the need; `POST /requests/{id}/assign` routes it to a named buyer and moves it to `in_procurement` | `app/api/v1/intake.py`, `tests/test_api_p2p_accounting_e2e.py` |
| Auditor document package | Assembled automatically when the requester confirms the delivery: GRN, awarded offer, PO, full approval record, invoice, match result and postings, each SHA-256 hashed and sealed into a manifest that is re-verified on every read | `app/services/audit_package.py`, `tests/test_services_p2p.py`, `tests/test_api_accounting.py` |
| Accounting core | Chart of accounts, cost centres, double-entry journal entries (draft → posted → reversed), manual entries with two-person control, trial balance | `app/services/accounting.py`, `tests/test_services_accounting.py` (24), `tests/test_api_accounting.py` (15) |
| Automatic postings | GR/IR accrual at PO cost on confirmation, invoice posting with GR/IR clearing or direct inventory, VAT input, price variance, AP accrual, payment settlement | `draft_receipt_accrual`, `draft_invoice_posting`, `draft_payment_posting`, `tests/test_services_accounting.py` (exact amounts) |
| Posting controls | `match_not_clean` / `invoice_not_approved` / `audit_review_required` gates, segregation of duties on manual entries, immutable postings, reversal with a mandatory reason | `tests/test_api_p2p_accounting_e2e.py`, `tests/test_api_accounting.py` |
| Cost & analytical accounting | Every inventory/expense debit carries a cost centre, an optional unit number and an item; a `cost_allocation` fact is written on posting; reports by cost centre, item, unit, supplier and order | `accounting.cost_report`, `tests/test_services_accounting.py`, `tests/test_api_accounting.py` |
| Supplier sub-ledger | Invoices, payments and their journal support per supplier with a live payable balance | `accounting.supplier_account`, `GET /accounting/supplier-account/{id}` |
| Accounting screens | Journal list + entry drawer (post/reverse with reason), chart of accounts & cost centres, trial balance / cost analysis / supplier balances, PO accounting panel and audit-package review — all bilingual with permission gating | `frontend/src/pages/JournalPage.tsx`, `AccountingReportsPage.tsx`, `AccountingSetupPage.tsx`, `components/{P2PRail,PostingsCard,AuditPackageCard}.tsx`, `frontend/src/pages/accounting.test.tsx` (6) |
| Phase-2 RBAC | `controller` (draft/post/reverse + cost master data) and `auditor` (read-only money + package review), neither able to approve a purchase; UI matrix mirrored and asserted | `app/core/rbac.py`, `tests/test_frontend_permissions.py` |
| Provider policy (fail-fast) | In staging/production, startup requires valid LLM/email/WhatsApp configuration for enabled features and now validates search selection and credentials even when discovery is optional: fake, empty, unknown and keyless real search selections refuse. Search/OCR/STT fixtures require separate local/test opt-ins; selected Whisper and Stripe providers refuse missing credentials; the broad `ALLOW_FAKE_PROVIDERS` override is logged but cannot bypass these stricter paths. Other optional fakes are reported to the operator. | `app/core/providers.py`, `app/adapters/registry.py`, `app/adapters/search.py`, `tests/test_providers_strict.py`, `tests/test_search_provider_guard.py` |
| Twilio transport (WhatsApp + SMS + voice) | Real Programmable Messaging/Voice clients: basic auth, form-encoded bodies, `whatsapp:` addressing, `ContentSid`/`ContentVariables` templates, `MediaUrl` documents (an inline upload is refused explicitly instead of being dropped), bounded retries on 429/5xx only, 4xx returned with Twilio's code, voice calls carry the disclosure TwiML first and report `failed` when Twilio rejects them | `app/adapters/twilio.py`, `app/adapters/telephony_ocr_stt.py`, `tests/test_adapters_twilio.py` (15, against a real local HTTP server) |
| Twilio webhooks | Inbound WhatsApp/SMS accept form-encoded callbacks, verify `X-Twilio-Signature` (HMAC-SHA1 over the public URL + sorted params) and refuse unsigned requests with 401; a status callback is mapped to a delivery receipt; SMS is a first-class dispatch channel next to email/WhatsApp | `app/api/v1/rfq.py` (`/inbound/{channel}`), `app/services/messaging.py`, `tests/test_adapters_twilio.py`, `tests/test_api_channels.py` |
| LLM providers | Anthropic Messages API and any OpenAI-compatible `/v1/chat/completions` (OpenAI, vLLM, Ollama, LM Studio): exact env-driven model, forced tool call or `json_object` for structured tasks, retries on 429/5xx/transport only, 4xx fails fast, token metering per tenant | `app/services/llm/providers.py`, `tests/test_llm_real_path.py` (11, incl. the real pipeline over HTTP) |
| Live events across replicas | One Redis pub/sub channel with a per-process origin id: publish delivers locally first, then to Redis; the listener forwards other replicas' envelopes to its own sockets and skips its own, so no client sees a duplicate. A publish that cannot reach Redis still reaches local sockets and is logged as an incident; `WS_FANOUT_ENABLED=true` in a strict environment refuses to boot without a reachable Redis | `app/services/events.py`, `app/api/ws.py`, `tests/test_ws_fanout.py` (6, against a real `redis-server`), `scripts/e2e_journeys.py` |
| End-to-end journeys (headless) | The journey script runs against **two** API processes sharing one Redis, a Twilio-shaped server and an Anthropic-shaped server: sign in/refresh/sign out, requisition → RFQ → dispatch, outbound WhatsApp accepted by Twilio, signed inbound webhook (and 401 without a signature), the resulting `offer.extracted` frame arriving on **both** replicas, a supplier reply extracted by the real LLM provider, capabilities and a feature flag refusing a send, a tenant's real Anthropic + Twilio credentials saved on the Integrations screen flipping both adapters `sandbox` → `live`, and disabling one proving no vendor call happens until it is re-enabled | `scripts/e2e_journeys.py`, CI job `backend` |
| Template authoring | The template library now creates new versions (code, channel, locale, subject, body, variables) through `POST /templates`, permission-gated in the UI, with the previous version deactivated by the backend | `frontend/src/pages/TemplatesPage.tsx`, `frontend/src/pages/channels.test.tsx` |
| Environment reference | Every variable the process reads, what it changes, and what fails without it | `docs/ENVIRONMENT.md`, `deploy/.env.example` |
| Channel selection | Per-supplier preferred + secondary channel, per-RFQ override (with a reason), a resolver that ranks WhatsApp → voice → email → web form and reports *why* each candidate was rejected, mixed-channel RFQs | `app/services/channels.py`, `tests/test_services_channels.py` (12), `tests/test_api_channels.py` (18), `frontend/src/components/{RfqChannelPanel,SupplierChannelsPanel}.tsx` |
| WhatsApp (first-class) | Text, approved templates, documents and interactive structured quote requests; inbound text/audio/document ingestion with STT and OCR → the normal extraction + verification path; delivery/read receipts that never move backwards; per-channel consent with STOP/START in Arabic and English honoured before any parsing; searchable history per supplier and per RFQ | `app/adapters/whatsapp.py`, `app/services/whatsapp_channel.py`, `tests/test_services_whatsapp.py` (11) |
| Voice (human + AI) | Outbound calls linked to RFQ + supplier, disclosure first, recording only on explicit consent, country calling windows, full transcript and per-turn audit | `app/services/voice.py`, `app/services/voice_agent.py`, `tests/test_services_voice.py`, `tests/test_services_voice_agent.py` (9) |
| AI voice agent | Deterministic policy-first agent: classifies every supplier utterance, answers only from approved RFQ data (price validity, delivery, payment terms, read-only specs), blocks competitor disclosure / commitments / award intent / spec changes / payment execution with a fixed refusal and a `block_code`, then feeds the transcript into the same human verification queue | `voice_agent.run_ai_call`, `tests/test_services_voice_agent.py` (9), `frontend/src/pages/VoiceCallsPage.tsx` |
| Internal assistant | Read-only assistant for requester/buyer/manager/warehouse/finance: PR drafting (the only write, and it lands unsubmitted), P2P document status, offer/recommendation summaries, outstanding balances, supplier communication history — every intent declares the permission it needs, ownership is checked after permission, approve/award/sign/post phrases are refused, every turn is stored and audited | `app/services/assistant.py`, `tests/test_services_assistant.py` (11), `frontend/src/pages/AssistantPage.tsx` |
| Unified inbox | One thread per (RFQ, supplier) showing every channel, the resolved reply channel, communication status, messages + events, search, and a reply that always lands on the right channel (`switched_from` when it differs) | `app/services/inbox.py`, `tests/test_services_inbox.py` (7), `frontend/src/pages/InboxPage.tsx` |
| Templates & reminders | 20 bilingual rows per tenant (WhatsApp, email, voice scripts) with `kind`, description, extracted variables and an editable library; reminders and missing-information follow-ups resolve the supplier's channel and language instead of hardcoding email | `app/services/catalog_data.py`, `app/services/messaging.py`, `tests/test_services_reminders_templates.py` (8), `frontend/src/pages/TemplatesPage.tsx` |
| Feature flags | Deployment switch **and** per-tenant flag, resolved in one place, unknown keys rejected, every gated endpoint failing closed with `BLOCK_FEATURE_OFF`; admin tab to toggle them with bilingual labels | `app/services/features.py`, `tests/test_api_channels.py::test_every_gated_endpoint_fails_closed_when_its_flag_is_off`, `frontend/src/pages/SettingsPage.tsx` |
| Phase-3 RBAC | `channel:read/write`, `inbox:read/reply`, `voice:call`, `assistant:use` added to the matrix and mirrored in the UI; the assistant's own intent→permission map is asserted against it | `app/core/rbac.py`, `tests/test_frontend_permissions.py`, `frontend/src/lib/permissions.ts` |

| Phase-4 acceptance cycle | One test walks the whole chain for real: request (text) → clarifications → routed to procurement → RFQ on WhatsApp + email + voice with a simulated inbound WhatsApp reply, email reply and AI voice transcript → extraction + human verification → comparison + negotiation → banded approval chain → PO issued → **partial** receipt → requester confirmation → sealed auditor package → 3-way match → journal entries drafted and posted → supplier ledger moves → costs on the product, cost centre and unit → payment suggestion with **no payment executed**. A second test walks the failure paths (unverified offer, mismatch without an override reason) and a third sweeps every persona's permissions | `tests/test_api_phase4_full_cycle.py` (5 tests) |
| Audit completeness | Step 16 of the acceptance cycle asserts one audit row per transition of the cycle: `intake.text`, `pr.submitted`, `rfq.created`, `rfq.dispatched`, `extraction.verified`, `negotiation.policy_set`, `approval.requested`, `approval.approve`, `po.issued`, `goods_receipt.created`, `goods_receipt.confirmed`, `invoice.created`, `invoice.approved`, `payment.recorded`, `journal_entry.posted`, `audit_package.assembled`, `audit_package.accepted` | `tests/test_api_phase4_full_cycle.py`, `app/services/po.py` (`po.issued` was missing and was added in this phase) |

## Partial — real code, but one leg needs infrastructure that is not in this sandbox

| Item | What is missing | Consequence |
| --- | --- | --- |
| pgvector similarity ranking | `EMBEDDING_PROVIDER=openai_compatible` computes vectors over `/v1/embeddings` and writes `embedding_vec` when the length is 1536. Otherwise cosine runs on the JSON column. `off` (default) does not call out and does not invent a vector | `app/services/embeddings.py`, `tests/test_embeddings.py`. A live key is still required for a real model |
| Real adapters | SMTP, Meta WhatsApp Cloud API, SerpAPI/Brave, Odoo, Stripe, tesseract/Whisper | Interfaces and clients are implemented and unit-tested against local servers; no live vendor account was available in this sandbox, so no call reached the vendor's own service |
| Live vendor credentials | A Twilio account SID/token with a WhatsApp sender, and an Anthropic/OpenAI key | Everything except the vendor's own endpoint is proven locally; a live smoke test needs the credentials and outbound egress listed in `docs/ENVIRONMENT.md` |
| Twilio at scale | WhatsApp template approval, media hosting for documents | Documents require a public `MediaUrl` (the adapter refuses rather than dropping them); templates need Meta approval of the Content template |
| Object storage | S3 upload path, exercised against the VersityGW gateway in the compose stack | `LocalStorage` is the working default in dev; the S3 client is behind credentials |
| Browser E2E | 28 Playwright specs pass (CI job `e2e`, and `npm run e2e:local` when the Playwright CDN is blocked) | `frontend/e2e`, `docs/E2E.md` |
| WebSocket back-pressure | Bounded queue of 64 frames; a slow socket is dropped with `1013` and counted on `/metrics` | `tests/test_ws_hub.py` |
| Real payment execution | Bank/PSP integration | Deliberately absent: the product records payments made outside it. `payment_suggestion.execution` is literally `outside_platform`, and there is no adapter seam to enable by accident |
| WhatsApp production transport | A real Meta Cloud API / BSP account (phone number id, permanent token, approved template names) | `WhatsAppProvider` is implemented against the documented Cloud API shapes; CI runs the deterministic fake, so retries, receipts and rich messages are proven but not against Meta's live service |
| Voice media (STT/TTS duplex) | A telephony provider with media streams | The AI agent plays a scripted transcript through the `TelephonyProvider` seam and stores every turn; there is no live audio bridge, so "the AI speaks" is a scripted, audited turn, not a live synthesis |
| Assistant natural language | Nothing — by design the intent classifier is keyword/rule based (`assistant.classify`), the answers are assembled from approved data, and no LLM is in the loop | A wider variety of phrasings falls back to `help`; the upside is that the RBAC and forbidden-action guarantees cannot be prompt-injected away |
| AI voice free-form dialogue | Deliberately absent | Same reason as above: `voice_agent.classify_question` is deterministic, so a supplier cannot talk the agent past the guardrail. The approved answer set is `approved-data-v1` |

## Known limitations (measured, not yet designed away)

**A partial quote can win the comparison.** Rank and TCO are computed over the lines a supplier did
quote; line coverage is not part of either. So a supplier who prices one line of a two-line RFQ can
take the best-value badge with a small total: on the seeded RFQ-2026-00003 the bearings house quotes
only the bearing line and ranks first at about 59,190 EGP against two steel houses that priced both
lines at about 13.9 and 14.1 million. The comparison is honest about the cells (the line nobody quoted
is empty, not filled in), but "best value" currently means "cheapest offer", not "cheapest offer that
covers the request". This is a design question - award per line, a coverage weight, or refusing to
rank a partial quote above a complete one - and it is deliberately not changed here; the ranking
logic is untouched and this note is the record.

**The recommendation does not exclude a rejected offer.** `comparison.recommend` filters the ranking
for low-confidence offers; `Offer.status` can also be `rejected`, and nothing in the product writes
that status today - the comparison and the award path only read it as an exclusion. So the gap is
latent rather than reachable: if a reject action ever lands, `recommend` must exclude rejected offers
alongside the low-confidence ones, or the panel would name an offer somebody has already thrown out.
Recorded here so whoever adds that action sees it in the same place as the limitation above.

## Not implemented (deliberate, documented, no fake screens)

OIDC sign-in is implemented (`app/services/oidc.py`) and stays off until `SSO_ENABLED` plus a real issuer. SAML is not implemented.

| Item | Why it is absent | Where the extension point is |
| --- | --- | --- |
| SAML 2.0 | No SAML identity provider in scope; OIDC covers the enterprise login | `app/services/oidc.py` is the OIDC path; a SAML assertion consumer would sit next to it |
| Fully automated key rotation CLI | Needs a running secret manager | `app/services/crypto.py` records `key_id` so DEKs can be re-wrapped; procedure in `docs/SECURITY.md` |
| Mobile app | Not in scope | The API is versioned and CORS-configured for a future client |
| ETA e-invoicing: a real submission | The mapping, validation, canonicalization, CAdES-BES signing, submission client and status are implemented (`docs/ETA.md`). What is absent is the client's own authority: their registration on the ETA profile, the Client ID and secret issued to their ERP system, and their eSeal certificate and key. PreProd is not an anonymous sandbox. Nothing in this repository was ever submitted to the ETA | `app/services/eta/`, `app/adapters/eta.py`, `POST /invoices/{id}/eta/submit`; the settings screen supplies the profile |
| API key authentication | Keys are minted, hashed and revocable, but no request path accepts one: `api_key.hashed_key` is written and never read, so the Settings screen marks keys as reserved and says authentication is not enabled yet | The extension point is an auth dependency that accepts `Authorization: Bearer pk_...`, refuses revoked or unknown keys, and maps the stored scopes onto the RBAC matrix. Two product questions must be answered first, and neither is decided here: **does a key inherit the creator's permissions or only its own scopes**, and **may a scoped key write, or only read**. Until both are settled, minting a key that authenticates would be inventing a permission model |

## Infrastructure verified in CI

All three images build (`docker build` in the container job), `helm lint` and `helm template` pass,
`pip install -e ".[dev]"` works from an empty virtualenv, and the whole test suite runs on
GitHub-hosted runners. A dedicated CI job migrates a real PostgreSQL 16 (`pgvector/pgvector:pg16`)
from scratch, runs `alembic check`, proves RLS isolation and (new in this phase) runs the concurrency
proof `scripts/concurrency_check.py` against the live API.
The compose file itself was only YAML-validated locally — no Docker daemon ran it — until the
`Stack E2E` workflow (`.github/workflows/stack-e2e.yml`) started deploying it: that job brings the
whole stack up on a runner (Postgres, Redis, the object store, migrations, API, worker, beat, nginx
and the OTel collector), proves the API runs as the least-privilege role with RLS in force, and runs
every browser spec against the nginx container. Running it for the first time is what found the
broken migration working directory, the object-store image that no longer exists, and the collector
that crash-looped on an unset endpoint.

## Known rough edges

1. Privacy export and erasure have one implementation, `app/services/privacy.py`. The CLI (`procureai purge`) and the retention worker both call `privacy.purge_expired`, which redacts through `execute_erasure`. The older copy in `billing_helpers.py` is gone.
2. `app/services/llm/providers.py` is exercised over a real socket but not against a vendor's live endpoint; `procureai live-smoke` is the gate and needs `LLM_API_KEY`.
3. The WebSocket hub applies back-pressure: every socket drains a bounded per-connection queue (64 frames) and a socket that falls behind is disconnected with code 1013. Drops are counted as `procureai_ws_slow_disconnects_total`.
4. Arabic PO PDFs embed Noto Naskh Arabic, shape through HarfBuzz, and were rasterised (PyMuPDF) after the column layout was rebuilt. The manual cross-check in `docs/RUNBOOK.md` still applies before a pilot mails one.
5. Analytics, the purchase-order screens and the accounting screens are lazy routes, so they are not in the first chunk. The charts vendor chunk is still loaded with the analytics page.
6. `channels.resolve` reads supplier consent one channel at a time; a bulk RFQ dispatch reuses the memoised snapshot, so a supplier who opts out *while* a batch is running is honoured on the next batch, not mid-batch.
7. The assistant and the AI voice agent are deliberately deterministic. Adding an LLM later must not move the policy check out of code.
8. `scripts/load_test.py --base-urls` pins each virtual user to one replica (round-robin, with that replica's WebSocket). A 50-user × N-replica timing run has not been executed in this environment; the assignment itself is tested.
9. Concurrent goods receipts against one purchase order serialise on that order's row lock by design. Documented in `docs/LOAD_TEST.md`.
10. Load-test numbers move between runs on a shared machine. The error count and the invariants are the hard signals, not the percentile.
