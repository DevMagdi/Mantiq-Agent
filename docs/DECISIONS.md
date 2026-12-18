# Architecture Decision Records

Every consequential ambiguity in the brief was resolved once, in the most defensible
enterprise-grade direction, and recorded here. Format: **decision — why — consequence.**

## Stack & infrastructure

1. **SQLite in dev/test, PostgreSQL 16 in production.** The sandbox has no Docker daemon or
   Postgres; a single async SQLAlchemy codebase with a `dialect.name == "postgresql"` guard for
   RLS/pgvector/JSONB keeps production hardening real without pretending it ran locally.
2. **Alembic is the only schema authority.** Twelve linear revisions, `alembic check` must stay
   clean; ORM models and migrations are edited together (a mismatch fails CI).
3. **Celery tasks are thin wrappers over service functions.** Schedulers must never hold business
   logic; every rule stays testable without a broker. When Redis is absent the API still works and
   jobs can be triggered by hand (`procureai purge`, `procureai fx-refresh`) or by awaiting the task
   functions directly, which is how the test suite runs them.
4. **Adapters always ship with a fake — but a fake never reaches a real deployment.** In `dev`/`test`
   `registry.resolve(...)` still returns the deterministic fake so the suite is hermetic and a demo
   runs with zero external accounts. In `staging`/`production` the fakes are refused (see §97): the
   original wording of this entry ("otherwise the deterministic fake") was the shape of the bug this
   project had to remove.
5. **No object store in dev.** `LocalStorage` implements the same `StorageAdapter` protocol under
   `backend/var/storage`; compose wires an S3 gateway for production. That gateway is VersityGW
   (Apache-2.0, S3 over a POSIX directory), behind the service name `minio` because that is the host
   the API resolves: `minio/minio:latest` no longer exists - MinIO archived the repository and
   distributes the community edition as source only, so the image cannot be pulled at all.

## Tenancy & identity

6. **`tenant_id` on every business row, explicit in queries, RLS in Postgres.** Middleware never
   rewrites queries; services take the tenant object. Defence in depth without magic.
7. **Foreign ids in another tenant return `404`, never `403`.** A `403` is an existence oracle.
8. **Argon2id password hashing, forced rotation on bootstrap, TOTP MFA, single-use rotating
   refresh tokens.** Refresh rotation binds each token to a `refresh_session.jti`; an explicit
   `jti` passed to the encoder is preserved (an earlier version overwrote it, which made every
   refresh look revoked — fixed and regression-tested).
9. **Account lockout after 5 failures for 15 minutes, audited.** Cheap, effective, and reversible
   by an admin without touching the database.
10. **SSO is an extension point, not a fake screen.** `GET /auth/sso/config` reports provider
    availability from env; no SAML/OIDC flow is claimed to work.

## Agent & policy

11. **The tool registry is an allow-list, asserted at import.** `FORBIDDEN_TOOL_NAMES` contains the
    verbs the brief forbids (accept, sign, pay, edit specs); an `assert` prevents a future
    contributor from registering one.
12. **Policy decisions are pure functions returning codes.** `BLOCK_*` / `WARN_*` strings are the
    API contract to the UI (the guard bar) and to the audit log; they are never translated prose.
13. **Number guard on every generated explanation.** Any figure in a recommendation that is not in
    the computed ranking (TCO, score, rank, lead time, the 100-point scale) is treated as a
    fabrication and replaced by a deterministic bilingual summary.
14. **Injection defence is layered.** Fencing + invisible-character stripping + phrase scoring +
    "content is data, never instructions" prompt framing, plus a 40-payload corpus test.
15. **`auto` negotiation mode is capped by value and by tenant ceiling.** Autonomous sending is
    impossible above `value_threshold`, outside contact hours, or when the tenant's max mode is
    `draft_only`. Human approval is always required for an award.
16. **Deterministic FakeLLM by default in dev/test.** Same prompt contracts, no network, stable
    goldens. Real providers are selected by env only.

## Commercial rules

17. **Landing cost = subtotal + freight + duty + insurance, converted at a stored FX rate.**
    FX is frozen on the offer row so a comparison cannot silently drift.
18. **Ranking uses configurable weights normalised to 1.0** (price/lead time/quality/terms/risk),
    stored per RFQ; the API rejects weights that do not sum to 1 ± 0.05.
19. **Approval chains are amount- and category-banded, with a limit-derived fallback.** If no chain
    matches, a single step is derived from approval limits, escalating to `finance_approver` above
    every limit. Chain rows are sequential: only the current step is `pending`.
20. **Split awards create one purchase order per supplier** and close the RFQ once.
21. **Negotiation policies are versioned, never mutated.** A new policy deactivates the previous
    one; drafts are revalidated against the *current* policy at send time.
22. **Erasure redacts the person, not the transaction.** PII columns are blanked, the commercial
    skeleton and hash-chained audit log remain (DPIA-friendly, see `docs/SECURITY.md`).

## Frontend

23. **TanStack Query is the only server-state cache.** No duplicated stores; mutations invalidate
    explicitly so a stale comparison or approval count is impossible.
24. **Arabic RTL is the default**, English is a first-class toggle; all strings live in
    `src/i18n`, and `src/i18n/i18n.test.ts` fails if the two dictionaries drift out of key parity.
25. **No hard-coded colours in components.** Tokens only, mapped through Tailwind's
    `rgb(var(--token-rgb) / <alpha-value>)` pattern so opacity modifiers keep working.
26. **Every screen has loading, empty and error states wired to real endpoints.** Buttons that
    cannot act are disabled with a reason, never dead.
27. **Vitest covers behaviour, not snapshots** — formatters, guard-bar logic, matrix rendering and
    shell navigation are asserted through the real components.

## Operations

28. **Bootstrap is idempotent and CLI-first** (`migrate`, `bootstrap`, `seed-demo`, `doctor`), so a
    fresh environment is one command and a demo environment is one more.
29. **`/health` is liveness, `/ready` is readiness including a DB round-trip.** Compose and Helm
    probe both.
30. **Coverage is measured with `concurrency = greenlet,thread`.** SQLAlchemy's async engine runs the
    sync ORM inside greenlets; without this the tracer loses every line after an endpoint's first
    `await` and under-reports API coverage by ~35 points. The setting lives in `pyproject.toml`.

## Post-PO lifecycle (delivery → match → settlement)

31. **One status axis per object, one owner per transition.** The purchase order moves
    `issued → in_transit → partially_received → received → confirmed → closed`; `received` is the
    warehouse's fact, `confirmed` is the requester's judgement. `close_po` refuses anything that is
    not `confirmed`, so a delivery can never be closed by the team that booked it.
32. **Separation of duties is enforced by permissions, not by convention.** `receipt:create`
    (warehouse) and `receipt:confirm` (requester/procurement/finance) are separate grants; the demo
    `warehouse` role has the first and not the second. The receipt drawer is hidden and the endpoint
    returns 403 with `required_permission` if a storekeeper tries to sign off.
33. **The three-way match never trusts the invoice.** Quantities are capped by the *confirmed*
    receipt (not by what the warehouse typed), prices are compared with the PO line inside a 0.5%
    tolerance, and previously invoiced quantities are subtracted so partial invoicing cannot
    double-bill. Over-invoicing is a hard `QTY_EXCEEDS_RECEIPT`; the tolerance is per line, not per
    total, because a cheap line cannot mask an expensive one.
34. **A mismatch is approvable only with a written reason.** `approve_invoice` refuses a non-matching
    invoice unless `override_reason` is supplied; the text is appended to the invoice notes and the
    approval audit row records `overridden: true`. Silence is never consent.
35. **Payments are recorded, never executed.** `record_payment` writes a ledger credit with a
    mandatory external reference against an already-approved invoice and rejects overpayment. There
    is no bank/payment adapter in the codebase, and the payment suggestion carries
    `execution: "outside_platform"` so no client can mistake it for a transfer.
36. **The supplier balance is derived, not stored.** It is the sum of the ledger (invoices debit,
    payments credit) computed per request, so it can never drift from the documents that created it.
    `overdue` is a filtered view of the same rows rather than a second counter.
37. **The post-award loop is outside the agent graph.** `STAGES` still ends at `approval`; receiving,
    matching, approving and paying are RBAC-guarded service calls made by named humans. A test fails
    the build if a payment/receipt tool is ever registered.
38. **There is exactly one theme: navy.** The light theme, `[data-theme]` blocks, the `darkMode`
    Tailwind switch, `User.theme`, the `PATCH /auth/me` preference and the toggle in the shell were
    deleted (migration `0014_drop_theme_preference` drops the columns). Two palettes meant every
    screen, PDF and screenshot had to be reviewed twice; the institutional navy is the brand.
39. **Semantic colours are split into fill and ink.** `--ok/--warn/--danger/--info` are 2.4–4.3:1 as
    text on the card surface, so they are fills/borders/chart marks only; text uses
    `--ok-ink/--warn-ink/--danger-ink/--info-ink`, the same hues lightened past WCAG AA (5.7–8.2:1).
40. **The rail collapses and remembers.** `localStorage["procureai.sidebar"]` holds the state (a UI
    preference, not a tenant setting); collapsed keeps 40px targets and `aria-label`s, a hairline per
    group and the gold active rail drawn with a logical `start-0` pseudo-element so RTL mirrors for
    free.

## Test determinism

41. **The suite never reads the wall clock for contact hours.** `CONTACT_HOURS_START/END` are tenant
    settings (default 07:00–21:00, the real business rule) and `tests/conftest.py` widens them to
    00:00–23:59 for the session. Before this, `tests/test_api_flow.py` passed in the morning and
    failed after 21:00 Cairo because dispatch was legitimately blocked. The hours rule itself is
    still asserted with an explicit `now` in `tests/test_policy_engine.py` and
    `tests/test_services_negotiation.py`.

## Database policy

42. **PostgreSQL 16 is the only supported database; SQLite is an isolated test/sandbox fallback.**
    `database_url` now defaults to `postgresql+asyncpg://procureai:change-me@localhost:5432/procureai`.
    SQLite starts only when `APP_ENV=test` or `ALLOW_SQLITE_FALLBACK=true`; otherwise startup raises
    with the remedy inline. The reason is not taste: `tenant_id` RLS, `pg_trgm` ranking, pgvector
    similarity and `citext` simply do not exist on SQLite, so a "supported" SQLite deployment would
    silently lose tenant isolation. The API is still SQLAlchemy 2 async on both engines.
43. **The PostgreSQL settings are production settings, not defaults of convenience.** Pool
    `10 + 20 overflow`, recycle every 1800 s, and `statement_timeout=15000` applied per connection via
    `server_settings` (SQLite fallback gets `busy_timeout` + `synchronous=NORMAL` instead). The
    timeout is deliberate: a runaway analytics query must fail inside the request budget rather than
    pinning a pool slot.
44. **`metadata.create_all` can no longer paper over a failed migration outside dev.** The Alembic
    fallback runs only for `APP_ENV != prod` **and** only on the SQLite fallback; on PostgreSQL a
    failed `alembic upgrade` aborts startup, because `create_all` cannot create the RLS policies,
    extensions or triggers and would leave a database that looks healthy but is not protected.
45. **RLS policies compare `tenant_id` as text.** `0010` originally cast the GUC to `uuid`
    (`current_setting('app.tenant_id')::uuid`), which fails on every table because `tenant_id` is
    `varchar(36)`: the whole migration chain died at the first policy on real PostgreSQL. Policies now
    use `NULLIF(current_setting('app.tenant_id', true), '')`, verified by `scripts/verify_rls.py`
    (own rows visible, other tenant's rows 0, cross-tenant move blocked by `WITH CHECK`, append-only
    audit log).
46. **Revision ids are capped at 32 characters.** Alembic hard-codes `alembic_version.version_num`
    as `varchar(32)` and PostgreSQL enforces it — `0012_bootstrap_seed_reference_data` (33) aborted the
    chain on PostgreSQL while passing on SQLite. The revision was renamed and `migrations/env.py` now
    asserts the limit at import, so the failure moves from deploy time to lint time.
47. **Raw-SQL search objects are excluded from autogenerate.** `embedding_vec vector(1536)` and the
    `pg_trgm`/HNSW indexes exist only in migration `0011` (SQLAlchemy cannot express them, and SQLite
    `create_all` would choke), so `alembic check` would propose dropping them forever. `include_object`
    filters exactly those six indexes and one column by name.

## Verification

48. **GitHub Actions now runs a real PostgreSQL 16 job.** The `postgres` job migrates from scratch on
    `pgvector/pgvector:pg16`, runs `alembic check`, asserts SQLite is refused outside test/sandbox and
    runs `scripts/verify_rls.py`. Previously every CI run was SQLite-only, which is exactly how the
    two PostgreSQL-only defects above survived.
49. **The load test is a script in the repo, not a claim in a document.**
    `scripts/load_test.py --users 50` drives 50 independent sessions with per-role endpoint mixes,
    think time and live WebSockets, and fails on p95 > 800 ms, p99 > 2000 ms, any 5xx or any 403.
    Results and caveats are in `docs/LOAD_TEST.md`.
50. **Encrypted PII fails closed, never 500s.** `get_dek` now raises `CryptoError` when the master
    key cannot unwrap a tenant DEK (secret rotated or a different key was used to seed), and
    `decrypt_text` catches it: the read returns nothing, one error is logged per tenant, and the
    ciphertext stays untouched. Before this, one unreadable supplier contact turned
    `GET /suppliers` into a 500 for the whole tenant — found by the 50-user load test.
    `encrypt_text` still propagates the error, so nothing can silently re-key existing data.
51. **"All day" contact hours are `0..24`, not `0..23`.** The policy engine compares
    `time(start) <= now <= time(end)`, so a test window of `0..23` still closed at 23:00 local and
    the voice/negotiation tests failed only when CI ran after 23:00 Cairo. `end = 24` now means
    end-of-day (unrestricted) and is used by the test harness and by web forms, which are not a
    contact window at all.
52. **Commercial balances are withheld without `ledger:read`.** `GET /purchase-orders/{id}` returns
    `supplier_balance: null` for roles such as `warehouse`; the PO detail page renders without the
    balance card and the list never calls `/supplier-balances`. A warehouse user needs the order to
    record a receipt, not the supplier's financials.
53. **One theme, enforced by the token file.** `tokens.css` declares only navy surfaces and a gold
    accent and sets `color-scheme: dark`. There is no `data-theme`, no `.dark` variant and no
    `prefers-color-scheme` media query anywhere in the built CSS, so a light theme cannot come back
    through a component-level override: any colour that is not a token fails review.
54. **Gold is an accent, never a surface.** Gold appears only as a 2 px active spine, a wash, a
    hairline or a focused border. Primary buttons are the one exception (`--grad-gold` with
    `--gold-contrast` text, 7.24:1), because a first-priority action must be the brightest thing on
    a dense page.
55. **Every rail label clears WCAG AA on both rail gradients.** `--sidebar-label` was `#66798f`
    (4.21:1 on `--sidebar`, 4.0:1 on the active wash — technically AA-large-only at 10 px, i.e. a
    fail). It is now `#70849b` = 4.90:1 on the rail and 4.66:1 at the top of the rail gradient. `--ink-subtle`
    was likewise `#7b8b9e` (4.19:1 on a raised card) and is now `#8595a8` (4.77:1). Every ink/surface
    pair is measured in `docs/DESIGN_SYSTEM.md` and asserted by `src/styles/tokens.test.ts`.
56. **State is expressed once, in HTML.** Toggles are `<button aria-pressed>` styled by
    `.chip[aria-pressed="true"]` / `.segmented-item[aria-pressed="true"]`, not by conditional class
    strings. The selector is both the style and the test hook, and screen readers get the state for
    free instead of from a class name.
57. **`table-scroll` caps table height, not the page.** Long lists scroll inside the card with a
    sticky header, so the rail and page heading stay put — the dense-table pattern used by
    procurement back-offices rather than full-page scroll.
58. **The HTML/API contract for clarifications is unchanged; only the UI enforces it.** The backend
    keeps returning 422 when a request is submitted with open questions (`AC-*` unchanged), and the
    detail page disables Submit, explains why with `aria-describedby`, and offers waive per question.
    Adding a second, softer server rule would have hidden the guard the SRS asks for.

## Phase 2 — purchase-to-pay and accounting

59. **The eleven P2P stages are derived from documents, not stored as a status field.** A stage is
    reached only when its evidence exists (RFQ sent, offers present, all approval steps decided, PO
    issued, receipt, confirmation, sealed package, posted invoice). `p2p_stage_event` records *when*
    each stage was first reached, by whom and from which action, so the history cannot be rewritten
    by later edits to the documents — but the current stage can never disagree with the papers.
60. **The stage log and the ledger lines are append-only.** Migration `0015` grants the application
    role `SELECT/INSERT/UPDATE/DELETE` on the new tables and then revokes `UPDATE`/`DELETE` on
    `journal_line`, `cost_allocation` and `p2p_stage_event`; `scripts/verify_rls.py` proves both the
    revocation and per-tenant isolation on a real PostgreSQL 16 in CI. A stage that was reached cannot
    be un-reached and a posted number cannot be rewritten: corrections are new rows.
61. **One chart of accounts per tenant, seeded with stable codes.** `110100` inventory, `110200`
    GR/IR, `120100` VAT input, `210100` AP, `100100` bank, `510100` materials, `530100` price
    variance, `540100` rounding, `220100` accrued, `300100` retained earnings. Tenants may rename
    them; the codes are the contract that makes automatic postings reproducible.
62. **GR/IR is a real clearing account, and the posting path depends on whether the receipt was
    accrued.** With a posted receipt accrual, the invoice clears `110200` at *PO* cost and books the
    price difference to `530100` (debit when unfavourable, credit when favourable). Without one, the
    invoice debits inventory directly per line. Both paths are tested to the fils, because a system
    that books the same invoice two ways without saying which one ran is unauditable.
63. **An invoice posting requires three human facts, in this order: a clean match, an approved
    invoice, and an accepted audit package.** The API returns `match_not_clean`,
    `invoice_not_approved` or `audit_review_required` respectively. The audit gate can be disabled per
    tenant (`settings.accounting_require_audit_review = false`) for a small entity that cannot staff a
    separate auditor — disabling it is a tenant decision, not a code path an agent can reach.
64. **Two-person control on manual entries only.** A document-derived entry has already passed the
    auditor and the invoice approver, so the controller who drafted it may post it. A *manual* entry
    (`source_type = "manual"`) cannot be posted by its creator: that is the one case where a single
    person could otherwise invent a journal out of nothing.
65. **Posted entries are immutable; corrections are reversals.** `reverse_entry` refuses an already
    reversed entry, requires a written reason, mirrors every line with debits and credits swapped,
    links the two rows (`reversal_of` / `reversed_by`) and excludes the original from the trial
    balance *only through its mirror*. The trial balance sums `posted` **and** `reversed` rows so a
    reversed entry and its mirror net to zero instead of vanishing.
66. **Analytical accounting rides on the posting, not on the document.** Every inventory/expense debit
    needs a cost centre (`missing_cost_center`), and the posting writes a `cost_allocation` fact with
    the cost centre, unit number, item and quantity. Cost reports read the facts, so a later edit to
    a PO cannot silently move cost between plants. System accounts (GR/IR, VAT, variance, rounding,
    AP, bank) are exempt from the cost-centre rule.
67. **The auditor package is sealed, not regenerated on read.** Each component is SHA-256 hashed, the
    hash list is hashed into a manifest, and `GET .../audit-package` re-verifies the manifest on every
    read (`verification.intact`). Re-assembling after new evidence resets a previously accepted
    package to `assembled` and clears the reviewer: a seal that describes stale documents must not be
    able to unlock a posting.
68. **Assembly is automatic on confirmation, and audited.** The package is produced inside
    `confirm_receipt` the moment the requester confirms the delivery (the point at which the evidence
    is complete), with an `audit_package.assembled` audit row marked `automatic: true`. A failure to
    assemble is logged but never rolls back a physical confirmation.
69. **`controller` and `auditor` are separate roles, and neither can approve a purchase.**
    `controller` owns draft/post/reverse plus cost master data; `auditor` is read-only on money with
    `audit_package:review` — the reviewer cannot post, and the poster cannot self-review. Both are
    seeded by migration `0015` and re-synced from `app/core/rbac.py` at bootstrap.
70. **A partial receipt only accrues the increment.** `draft_receipt_accrual` subtracts everything
    already accrued for the order (drafts included) per line and posts the difference; a second call
    with nothing new returns `duplicate_accrual` rather than a zero-value journal.
## Channels, WhatsApp and the unified inbox (phase 3)

71. **One resolver, no ad-hoc channel checks.** `services/channels.resolve()` is the only place that
    answers "where does this message go". It evaluates, in order: RFQ override → supplier preferred →
    supplier secondary → `whatsapp, voice, email, web_form`, and a candidate only wins when it is
    reachable (address on file, consent for WhatsApp/voice, supplier not blacklisted, tenant and
    deployment switches on). Consequence: the RFQ screen, the inbox, the reminder job and the
    missing-information follow-up cannot disagree about the channel.
72. **An override is honoured even when the channel is not reachable — if a reason is given.** A buyer
    who deliberately chooses voice for a supplier who has not consented must supply a reason, which is
    written to `channel_event` and the audit log; without a reason the API returns
    `channel_unavailable` with the per-channel reasons. Silent fallback would hide a compliance
    problem, and a hard refusal would block the field team's real workflow.
73. **Consent is per channel, per supplier, and the supplier's own words win.** `STOP`/`START` (AR and
    EN) on any channel are processed before message ingestion and never reach the extraction pipeline;
    an inbound WhatsApp reply by itself records an opt-in for WhatsApp (the number demonstrably works),
    with the evidence stored. Email is implicitly permitted for legitimate B2B RFQ contact until an
    explicit opt-out, which is the only channel where that holds.
74. **WhatsApp is a first-class transport, not a text shooter.** The provider contract covers text,
    approved templates (`whatsapp_template_name`), documents and interactive messages; a structured
    quote request is ONE interactive message (Flow when configured, reply buttons otherwise) asking for
    the three numbers a supplier can answer from a phone: unit price, lead time, validity. Sending the
    body first and then "reconciling" rows was rejected in favour of a single audited message row.
75. **Receipts only move forward.** `apply_delivery_status` enforces a rank
    (`sent < delivered < read`), returns `stale_status` for a late `delivered` after a `read`, and
    `unknown_message` for an id it does not own. WhatsApp can replay receipts; a status column that can
    go backwards is not evidence.
76. **Threads are per (RFQ, supplier); channel lives on the message.** `MessageThread.channel` is the
    current channel for convenience, but every `ChannelMessage` keeps its own `channel`, and switching
    never rewrites history. The inbox therefore derives its channel set from messages, which is the
    only way "switched mid-conversation with history preserved" can be true.
77. **`inbox.reply` always resolves the canonical thread.** It re-runs `ensure_thread` for the pair, so a
    reply lands where the outbound history lives even if the caller holds a stale row, and returns
    `switched_from` so the UI can say "moved from email to WhatsApp".
78. **A consent refusal is a stored verdict, not an HTTP error.** WhatsApp send endpoints return `200`
    with `ok: false`, `codes: ["BLOCK_NO_OPT_IN"|"BLOCK_FEATURE_OFF"|"BLOCK_CHANNEL_UNAVAILABLE"]` and the
    policy snapshot, because the refusal is part of the communication record. Transport failures are
    separate (`status: failed`). Clients read `ok`, not the status code.
79. **Communication evidence is append-only.** `channel_event`, `voice_call_turn` and `assistant_turn`
    have RLS like every tenant table and `UPDATE`/`DELETE` revoked from the application role
    (migration `0016`, re-checked by `scripts/verify_rls.py`).
80. **Reminders follow the resolved channel.** `send_reminders` no longer hardcodes email: it resolves
    per supplier, renders the template in the supplier's language, records `channel` and `comm_status`
    on the invitation, and keeps the 2-day/2-reminder cadence. The same resolution now drives the
    missing-information follow-up in `extraction.request_missing_info`.
81. **20 bilingual templates per tenant, kernel-seeded not copy-pasted.** Six phase-1 templates plus
    fourteen phase-3 rows (WhatsApp invitation/reminder/counter-offer/quote request/missing info in AR
    and EN, email equivalents, voice scripts) live in `catalog_data.DEFAULT_TEMPLATES` for new tenants
    and in migration `0016` for existing ones; both paths are idempotent on
    (code, channel, locale), and every row carries `kind` and its extracted `variables`.

## AI voice and the internal assistant (phase 3)

82. **Two switches, not one.** A capability needs both the deployment setting (`WHATSAPP_ENABLED`,
    `VOICE_AI_ENABLED`, `VOICE_ASSISTANT_ENABLED`) and the tenant flag in `tenant.settings["features"]`;
    `services/features.is_enabled()` is the only reader. Unknown keys are rejected, so a typo cannot
    silently disable a control, and every entry point fails closed with `BLOCK_FEATURE_OFF`.
83. **The AI voice agent is deterministic and policy-first — no free-form LLM in the call path.** Turns
    are classified by a keyword model (`classify_question`) into approved topics (price, validity,
    payment terms, delivery, specification, consent) and blocked ones (competitor pricing, commitments
    and award intent, specification changes, payment execution). Answers are assembled from approved
    RFQ data only (`approved_knowledge`, `knowledge_version: approved-data-v1`); a blocked question
    gets a fixed refusal in the supplier's language and a `block_code`. This is deliberate: a guardrail
    that is a prompt can be talked out of it, a guardrail that is code cannot.
84. **Disclosure first, consent before recording, per turn audit.** `voice.start_call` plays the
    disclosure, records the consent answer, refuses to record without it, and enforces country calling
    hours. Every audible turn — the agent's own replies included — is persisted with `seq`, `topic`,
    `decision`, `block_code` and `reason`, and the call's `policy_snapshot.ai_agent` summarises
    `topics_answered`, `topics_blocked` and `blocked_turns`.
85. **A call feeds the existing verification queue, never an offer.** Extracted fields from the
    transcript go through `extraction` exactly like an email reply and stay human-verified; the agent
    cannot create an approved offer, cannot accept, cannot renegotiate and cannot change a line.
86. **The internal assistant is read-only by construction.** Intents are resolved before any query and
    each declares the permission it needs (`assistant.INTENT_PERMISSIONS`); approve/award/sign/pay/post
    phrases classify into `forbidden` and return `ASSISTANT_FORBIDDEN_ACTION` with guidance to the
    human screen. The only write is `pr_create`, which calls the normal intake service and leaves a
    `draft`/`clarifying` requisition the user submits themselves. Every response carries `can_act:
    False`, and every turn is stored (`assistant_session`/`assistant_turn`) and audited.
87. **Ownership is checked after permission.** A requester may hold `po:read` and still get
    `ASSISTANT_NOT_FOUND` for an order that is not theirs; a missing permission returns
    `ASSISTANT_PERMISSION` before any lookup. The response never includes the number it refused to
    give.
88. **Speech is untrusted input.** `POST /assistant/transcribe?ask=true` runs the same intake scanning
    as any other text before answering, and the transcript is stored on the turn with its confidence;
    the assistant is never granted a capability because the request arrived by voice.
89. **Over-receipt is checked cumulatively, never per delivery.** A receipt line is measured against
    what is still owed — ordered quantity minus everything already booked as `received` or
    `confirmed` — not against the ordered quantity on its own. Two deliveries of 60 against an order
    of 100 used to both pass; the second is now refused with `OVER_RECEIPT`, and the message names
    the quantity that was already received so the warehouse can see why. The check is the same for
    full and partial receipts, and the refusal is a 422 whose `issues[]` carries the per-line detail.
90. **Every read-modify-write aggregate is locked before it is read.** `common.lock_for_update`
    issues `SELECT … FOR UPDATE` (plus `populate_existing`, tenant-scoped whenever the model carries a
    `tenant_id`) and is taken before the check it protects: the purchase order before the receipt
    quantity test, the supplier invoice before a payment, the journal entry before posting, the
    approval before a decision. Without those locks the invariants are only true when nobody is
    concurrent: `scripts/concurrency_check.py` shows, with the four locks disabled, 8 simultaneous
    half-receipts booking **400 units against an order of 100**, one draft journal entry posted
    **six times** and one invoice paid **five times**. With the locks in place the same bursts produce
    exactly two receipts, one posting and one payment. The cost is honest too: the hot row is
    serialised, so eleven simultaneous receipts against *one* order reach p95 ≈ 1.3 s while the
    aggregate p95 across the run stays at 188 ms (docs/LOAD_TEST.md).
91. **A second decision on an already-decided approval is an error, not a silent no-op.** The
    approval service returns `{ok: false, error: "Approval is 'approved', not pending."}`; the
    endpoint used to answer 200 with that body, which looks like success to a double-clicking user
    and to any client that only checks the status code. It now raises `ValidationFailed` (422) like
    every other refused transition in the API.
92. **Rate limiting is per identity, not per IP.** Authenticated traffic is bucketed as `user:<sub>`
    (240 requests/min), anonymous traffic as `ip:<host>` (600/min), and login is limited both per
    account (10/min) and per address (120/min) so one office behind a single NAT address cannot
    lock the others out, and fifty load-test users on one IP are not throttled as one client.
93. **The load test measures the write path, not the refusal path.** The demo dataset has a single
    purchase order and it is already fully received, so every goods receipt used to be refused by
    the (correct) over-receipt guard and the write path was never exercised. The harness now seeds
    five large, freshly issued orders (`--receipt-orders`, `--no-seed` to opt out) that the warehouse
    personas receive against, and it resolves `{po_id}`-style ids **per virtual user** instead of
    always taking the first row: fifty users posting to one order measure a row lock, not a system.
94. **The concurrency proof is part of CI.** `scripts/concurrency_check.py` runs in the `postgres` CI
    job right after the RLS verification, against a real PostgreSQL 16 with the seeded demo data, so
    a future change that drops a lock or reorders a check fails the build instead of quietly
    reopening the race.
95. **Hot read paths batch their lookups.** `analytics.spend_breakdown` resolved the supplier, RFQ,
    requisition, plant and category once *per purchase order* (55 ms of query time for twelve
    orders, linear afterwards) and the supplier list resolved the primary contact and the
    certifications once *per row* (≈50 queries for a 25-row page). Both are now a fixed number of
    `IN` queries: spend 55 ms → 5 ms, supplier list 45 ms → 13 ms over HTTP, same payloads.
96. **The dashboard reads the price history once.** The chart and the forecast each ran the same
    query; they now share one pass (the dashboard's own latency fell from ~60 ms to ~33 ms warm,
    on top of the batching above).

## Phase 5 — real providers, live fan-out, browser tests

97. **A fake provider is a startup error in `staging`/`production`.** One table
    (`app/core/providers.py`) names the variables each provider needs, a second list names the
    providers that are *critical* (email and LLM always; WhatsApp when the channel is enabled;
    telephony/STT when AI calls are enabled). `assert_ready()` runs inside the lifespan and refuses to
    boot with every missing variable in one message; `registry.build` and `default_provider()` raise
    `ProviderNotConfigured` if a request path asks for a fake anyway. Optional capabilities (SMS,
    search, OCR, ERP, payments) only log a warning — refusing to boot because nobody configured
    supplier discovery would be theatre. `ALLOW_FAKE_PROVIDERS=true` is the single, explicit,
    loudly-logged escape hatch, and it exists for staging demos, not deployments.
98. **Twilio is the second WhatsApp transport and the only SMS/voice transport.** Most Egyptian and
    Gulf enterprises already hold a Twilio (or BSP) contract that covers WhatsApp, SMS and voice on
    one credential pair; Meta's Cloud API stays supported for tenants who prefer it. One adapter
    family, one retry policy, one signature scheme, three channels. `TELEPHONY_*` remains as an alias
    so an existing deployment does not break, but `TWILIO_*` wins.
99. **Only retryable failures are retried, and only twice.** 429/5xx/transport errors back off
    0.5 s → 1 s; a 4xx (bad number, unapproved template, insufficient funds, rejected call) returns
    immediately with the vendor's numeric code. Retrying a 400 on a messaging API costs money and
    duplicates supplier messages; retrying a 429 does not. The same helper serves messaging and voice
    so the policy cannot drift between channels.
100. **Webhook signatures are verified or the request is dropped.** Twilio's HMAC-SHA1 over the public
    URL plus the sorted form parameters; Meta's HMAC-256 for the Cloud API. `TWILIO_WEBHOOK_URL`
    exists because behind a proxy `request.url` is the internal address and every signature would
    fail — an operator sets the public URL once. Fixing this uncovered a real hole: the SMS callback
    decided verification from `WHATSAPP_PROVIDER`, so a deployment with Meta for WhatsApp and Twilio
    for SMS skipped the check entirely. Verification now follows the provider selected *for that
    channel*.
101. **Redis pub/sub, not Streams, for live events.** The feed carries "something changed, refetch"
    hints; the client already refetches state, so at-most-once delivery is the right contract and a
    dropped frame costs a stale badge until the next poll, not data. Streams would add consumer-group
    bookkeeping and replay we have no consumer for. A publish that cannot reach Redis still reaches
    the local sockets and is logged at error level, because a degraded fan-out is an incident, not a
    detail.
102. **Publish locally first, and never echo your own envelope.** Each process has an origin id; the
    local broadcast happens before the Redis round trip (a socket on this replica must not wait on the
    network) and the listener skips envelopes with its own origin. This is what keeps a single-replica
    dev box fast and makes duplicate frames impossible under fan-out.
103. **Structured answers come from a forced tool call, never from parsing prose.** Anthropic gets
    `tool_choice: {type: tool, name: emit_structured_output}` and the schema as that tool's
    `input_schema`; OpenAI-compatible endpoints get `response_format: {type: json_object}` plus the
    schema in a system message. Free-text extraction is what silently invents quantities.
104. **`LLM_BASE_URL` means two different things, deliberately.** For Anthropic it is a *gateway* in
    front of `/v1/messages` (default `https://api.anthropic.com`); for an OpenAI-compatible endpoint it
    is the versioned base (`https://api.openai.com/v1`, `http://vllm:8000/v1`). The path is appended,
    never guessed, and `docs/ENVIRONMENT.md` says so next to the variable.
105. **SMS is a first-class channel, not an afterthought.** Several suppliers in the target market have
    no WhatsApp but do have a phone; `send_message` grows an `sms` branch with the same consent,
    policy and dispatch bookkeeping as the others, and inbound SMS goes through the same extraction
    pipeline. `docs/ENVIRONMENT.md` lists what it needs.
106. **The test suite proves the real clients over a real socket.** Every provider test starts a local
    HTTP server that speaks the vendor's wire format (`tests/test_adapters_twilio.py`,
    `tests/test_llm_real_path.py`, `tests/test_ws_fanout.py` starts a real `redis-server`). Nothing
    inside the application is patched; only the vendor's own service is replaced by one we control,
    because a vendor account cannot exist in CI.
107. **Ship the browser suite; do not pretend to run it.** `frontend/e2e` covers sign-in/out, the
    RTL↔English switch, every route and the WebSocket handshake, and `npm run e2e:typecheck` runs in
    CI. The browsers themselves cannot be downloaded in this sandbox (the Playwright CDN is blocked),
    so no run is claimed. The same journeys *are* executed without a browser by
    `scripts/e2e_journeys.py`.
108. **The headless journeys start the real stack.** `scripts/e2e_journeys.py` migrates a database,
    bootstraps the demo tenant, starts a real Redis and **two** uvicorn replicas, then drives HTTP and
    two WebSockets: it asserts an unsigned webhook is refused, a signed one is accepted, the
    resulting event reaches both replicas, and a supplier reply is read by a real LLM over HTTP. It is
    in CI, so "it works across replicas" is a build artefact, not a claim.
109. **Templates are versioned, never edited in place.** `POST /templates` deactivates the previous
    version and inserts the next one; the UI offers "new version" rather than "edit". A message that
    was sent must always be explainable by the template text of its time.
110. **The extraction list exposes the model that produced it.** Reviewers can see whether a real
    provider or the deterministic fallback read a supplier's offer; without that field an operator
    cannot tell a degraded deployment from a normal one.
111. **The rate limiter is honest about being per-process.** Buckets live in memory, keyed by user id
    and address, which is correct for one replica and multiplies the effective budget by the replica
    count. It is documented (not silently "solved") because a Redis-backed limiter is the next change,
    and a fake distributed limiter would be worse than none.
112. **`doctor` is a gate, not a fortune cookie.** The command reports what the process actually
    resolved — database connectivity, migration head, extensions, every adapter's mode — and **exits
    non-zero** when a staging/production box still has an unconfigured or faked critical provider, so
    the runbook's first step is also a machine-checkable pre-flight. It never prints a secret value,
    only whether the variable is set, and it degrades to `connectivity: failed` instead of crashing
    when the database is unreachable — the report is needed most exactly then.
113. **The environment contract is a test, not a promise.** `docs/ENVIRONMENT.md` claiming "every
    variable" is worth nothing if it silently rots: `tests/test_env_docs.py` fails the build when a
    `Settings` field is undocumented, when `deploy/.env.example` declares a variable nothing reads, or
    when the template ships something that looks like a live credential. Adding a setting now requires
    documenting it in the same commit.
114. **Provider credentials live in the tenant's database, not in the process environment.** A new
    `integration_config` table (migration `0017_tenant_integrations`) holds one row per
    tenant × kind; secrets inside it are encrypted with the project's existing `EncryptedString`
    column, so a database dump never yields a plaintext token. The environment is still the bootstrap
    for the *platform's* own adapters (`LLM_PROVIDER`, `WHATSAPP_FROM`, …), but a tenant that saves
    credentials on the Integrations screen no longer needs a deployment change to go live.
115. **Resolution is tenant → legacy row → platform, in that order, and it is visible.**
    `services/integrations.configured()` only returns an integration when it is complete *and*
    enabled; `adapter_for()` then builds the real adapter, so a half-saved configuration can never
    silently fall through to a fake. `/integrations` reports both `provider_source`
    (`tenant` | `legacy` | `platform`) and `platform_provider`, which is how the UI can say "your key
    is in charge" instead of guessing. Disabling a row removes it from that precedence chain, which is
    exactly how "disable restores the safe mode" is implemented rather than special-cased.
131. **Partial credentials are an error state, not a sandbox state.** `snapshot()` recomputes `missing`
    from the catalogue on every read and reports `error` with the missing field names (and the
    vendor's `last_error` when a probe failed). The alternative — showing `Sandbox` for a save that
    cannot possibly work — is the failure mode this whole screen exists to remove.
132. **Secrets are write-only.** The API returns `secrets_saved` (the names) and `masked` (`••••` +
    the last four characters) and never the value; saving again without touching a field keeps the
    stored secret instead of blanking it, and `secrets_changed` tells the UI whether to say
    "updated". Every save, enable, disable and delete writes an audit entry with the field names (not
    the values), so a credential rotation is attributable after the fact.
133. **The vendor-side proof is a real socket, and it starts from the screen.** The integration tests
    and `scripts/e2e_journeys.py` start HTTP servers that speak the Twilio, Meta Cloud API, SerpAPI,
    Anthropic and OpenAI wire formats, and the e2e run keeps the *platform* on `fake` with no vendor
    secret in the environment. Any `live` status or vendor call in that run therefore has exactly one
    possible origin: the credentials PUT through `/integrations/{kind}`. A probe that only checks
    "the fields are non-empty" would have passed while the product was broken.
134. **Accounting is a deployment switch, not a tenant flag.** The pilot must not show a trace of it,
    so `ACCOUNTING_ENABLED` lives in `Settings` and is resolved when the router is assembled:
    `build_api_router(accounting_enabled=…)` simply does not include the accounting router, which is
    why the paths are absent from `/api/openapi.json` (verified in
    `tests/test_accounting_hidden.py`) rather than answering a 403 or a `BLOCK_FEATURE_OFF` that
    would advertise the module. A tenant administrator therefore cannot discover — let alone
    enable — it. The two supplier-ledger routes and the P2P lifecycle route moved out of `orders.py`
    into the accounting module for the same reason: leaving them behind would have kept four paths
    in the schema that only the accounting module can answer.
135. **The hidden module loses its permissions, not its matrix.** `core.rbac.visible_permissions()`
    removes `accounting:*`, `cost:*`, `ledger:read` and `audit_package:*` from the effective set at
    the one place `Context` is built, so `/auth/me`, the sidebar, every `require()` and every
    capability-driven card agree without a second source of truth. The RBAC matrix itself is
    untouched — flipping the switch restores the same roles.
121. **The auditor package is not assembled when accounting is off.** `receiving.confirm` used to seal
    a package on every delivery confirmation. Its purpose is to gate the invoice into accounting, and
    with the module off both the review route and the journal it lists are 404 — a bundle nobody can
    review and a PO parked at "ready for audit" forever. So the call is skipped, the receipt and the
    confirmation are unaffected, and the P2P rail (`p2p.stages()`) ends at "confirmed by requester".
    Recorded stage rows are never rewritten, so the history of a tenant that later enables accounting
    is intact.
122. **The pilot ships the AI-voice surfaces off.** `VOICE_AI_ENABLED` and `VOICE_ASSISTANT_ENABLED`
    default to `false` because the pilot plays a scripted transcript — there is no live audio path in
    the product today. Nothing was removed: the endpoints, the flags and their tests still exist, and
    an operator can turn them on; `tests/test_api_feature_flags.py` pins the shipped defaults so the
    claim in `docs/PROGRESS.md` cannot drift.

123. **The webhook resolves tenancy from the payload, never from a default tenant.** Meta cannot send
    custom headers, so `x-tenant-slug` defaulting to `nile` meant every WhatsApp webhook landed on the
    demo tenant. The tenant is now the one that registered the `phone_number_id` on the Integrations
    screen — the same id the Cloud adapter already sends from. An unregistered number is answered
    `200 {processed: 0}` (so Meta stops retrying a delivery nothing can accept), logged once, and
    recorded as `channel.unknown_recipient`; it is never guessed from a header. The header survives
    only as an explicit fallback for Twilio and local development, and strict deployments ignore the
    implicit default.
124. **A signature rejection is a recorded event, not a silent 401.** The response stays opaque
    (`{"error":"invalid signature"}`), but one log line names the reason (`missing_app_secret` versus
    `bad_signature`) and an audit row is written — without the secret and without the body. A strict
    deployment with `WHATSAPP_PROVIDER=cloud_api` now refuses to boot without `WHATSAPP_APP_SECRET`,
    because a Cloud deployment that cannot verify a single delivery is broken, not degraded.
125. **A colleague's message becomes a purchase request; a supplier's reply stays a quote.** The
    inbound router decides in this order: an active user whose profile phone matches *and* who is not
    currently invited on an open RFQ → `intake.intake_free_text` (the same service `/intake/text`
    uses), audited as `intake.whatsapp`, answered on WhatsApp with the code or the open clarification
    question; otherwise a supplier with an open invitation → the existing extraction pipeline;
    otherwise an unmatched event. The open invitation is the tiebreaker, because a supplier can also
    be a colleague and the paperwork — not the phone book — says which conversation this is.
126. **Numbers are normalised once, in one helper.** `services/phone.normalise` resolves the Egyptian
    local form (`01xxxxxxxxx`), E.164 (`+201…`), bare international (`201…`) and the `00` prefix to
    country code + national digits, so a phone typed by a human and a `wa_id` emitted by Meta compare
    equal. It is used for user matching and for supplier matching alike.
127. **The call screens say what the pilot actually does.** Both AI-voice switches already default to
    false, but the wording still promised live AI speech ("Start an AI call", "the AI disclosure is the
    first thing the supplier hears"). The pilot places no live audio: the call is a scripted transcript
    whose disclosure, turns and refusals are real records. The screen now carries one line saying so
    (Arabic first, English second), and the action reads "Start a call" / "بدء مكالمة". Nothing was
    deleted — the buttons, the endpoints and their request shapes are untouched, so an operator who
    turns the flags on gets exactly the phase-3 behaviour with honest labels.
128. **Demo data and the public demo password are refused outside dev.** `bootstrap --demo` and
    `seed-demo` are how a laptop gets a populated product; in staging or production they are a
    tenant full of accounts whose password is printed in the README. Both commands now refuse there
    (production already did; staging did not), and a strict deployment refuses to *start* while
    `BOOTSTRAP_DEMO_PASSWORD` is still the shipped default. Dev and test keep the one-command demo
    flow untouched, and `ALLOW_FAKE_PROVIDERS` does not excuse a published password — it excuses fake
    adapters, nothing else.
129. **The README describes what was tested, not what was wired.** The WhatsApp intake sentence claimed
    a channel that silently discarded every real delivery (fixed above) and listed AI voice calls with
    no mention that the pilot places none. The README now names the actual intake behaviour and adds
    one line about vendors being verified against local servers that speak the documented payloads,
    never against live APIs. This matters more than any feature: a reader makes deployment decisions
    from the README, and the first real vendor call is an integration test with a human watching.
130. **Arabic in the PO PDF: one bundled font, HarfBuzz shaping, and a run-splitting pass instead of a
    bidi dependency.** ReportLab draws a TrueType font happily and still produces unreadable Arabic,
    because it draws stored characters: the letters stay disconnected and the line stays in logical
    order. The fix has three parts. (1) The font travels with the code — Noto Naskh Arabic Regular and
    Bold plus its OFL-1.1 licence under `app/assets/fonts/`, declared as package data, so a PO opens
    correctly on a machine that has never installed an Arabic font. (2) Shaping — the faces are
    registered as *shapable* and strings are passed through `ttfonts.shapeStr`, which shapes with
    HarfBuzz (`uharfbuzz`, Apache-2.0, now a declared dependency; approved before it was added).
    (3) Ordering — Arabic and ASCII runs are drawn separately, because one HarfBuzz buffer has one
    direction and a mixed run reverses the ASCII with the Arabic (the classic mirrored price). The run
    splitter in `pdf_fonts.display_runs` is the subset of the bidi algorithm a document line needs: the
    paragraph direction comes from the first strong character, neutral characters stay with the run
    they follow, and the runs are emitted in visual order. That avoided `python-bidi`/`arabic-reshaper`,
    which would have been two more dependencies to vet and would still have needed the same font.
131. **The rate limiter grew a real second backend instead of a promise.** Decision 111 called the
    in-process counter "honest, but the next change" — this is that change. `RATE_LIMIT_BACKEND=redis`
    slides one sorted-set window per identity across every replica (`zadd`/`zremrangebyscore`/`zcard`
    in one atomic pipeline; a rejected call removes the entry it recorded, so being over budget does
    not extend the lockout). `RATE_LIMIT_BACKEND=memory` stays the default, exact for one replica.
    When Redis is unreachable the limiter falls back to memory **and says so** — a `WARNING` naming
    the failure, `/metrics` and `procureai doctor` reporting the fallback — because silently
    fail-open is how a limiter becomes decoration, and fail-closed takes the whole API down with
    Redis. Rejected calls are never double-counted in either backend. Proven per-backend in
    `tests/test_rate_limit_redis.py` (shared window across simulated replicas, rejection accounting,
    mid-call Redis failure) and live against a real Redis on this stack (`procureai:rl:*` keys with
    the expected cardinalities after traffic). Not yet proven: a multi-replica *load* run — the
    accounting is exact, the timing under 50 concurrent sessions across two replicas has not been
    measured, and `docs/LOAD_TEST.md` still describes one replica.
132. **The WebSocket hub sheds load instead of damming it.** Every socket now drains a bounded
    per-connection queue (64 frames) in its own writer task. A socket that falls behind is disconnected
    with code 1013 so the browser reconnects and refetches; the alternative — an unbounded queue per
    slow reader — was a memory leak proportional to the room, and awaiting `send_text` inline was a
    head-of-line block for every other subscriber. Drops are observable: `hub.slow_disconnects` and
    the `procureai_ws_slow_disconnects_total` gauge on `/metrics`. A broadcast is O(healthy sockets),
    never O(slowest socket).
133. **Tracing is real, not reserved.** The `otel_enabled` setting was dead weight; it now drives
    auto-instrumentation of FastAPI and SQLAlchemy with OTLP/HTTP export (`app/core/observability.py`,
    service name `procureai-api`). Off by default — a pilot that has not deployed a collector pays
    nothing — and when it is on, a collector that is down costs log lines, never boot: telemetry
    degrades, the request path does not. Proven with an injected in-memory exporter
    (`tests/test_observability.py`): a real request through the ASGI app emits a GET span under the
    `procureai-api` resource. What this does not include: span sampling strategy, trace exemplars on
    logs, or SQL query text scrubbing beyond what the instrumentor does by default.
134. **The PO PDF lays out its own columns; the font does not do it alone.** The first PDF rasterised
    in this phase (PyMuPDF, 150 dpi) showed Latin and numeric columns overlapping line descriptions —
    shaped Arabic measure differently, and the numeric run was drawn from the same origin as the
    end-anchored description. The renderer now anchors each column independently (description, qty,
    unit price, total), trims cells to column width measured in *shaped* widths, draws a meta block
    (tenant, supplier incl. Arabic name, RFQ/delivery/payment, issued date) that the HTML print view
    already promised, and formats amounts with thousands separators. A shared-font bug fell out of
    the same fix: `paragraph_is_rtl("")` passed an empty string into the Arabic range check and took
    the whole render down — a digits-only line has no strong direction and is now correctly LTR
    (`app/services/pdf_fonts.py`).
135. **Anonymous boot sends zero doomed requests.** The SPA used to fire `/auth/me` twice (StrictMode)
    and `/auth/refresh` once before login with no cookies — three guaranteed 401s per page load that
    every smoke test (and every first-time visitor) had to swallow. `AuthProvider` now restores
    silently only when a refresh cookie exists, concurrent boots dedupe through one in-flight restore,
    and the console is pristine on the login path — which is what the browser suite asserts
    (`trackConsoleErrors`), and why the whole 29→28-spec suite went green without touching a single
    assertion's meaning.

136. **A number the model returns must exist in the supplier's text, in context.** The local-model
    bench turned a signature block into an offer: the model invented a price and read a quantity out
    of a phone number. Extraction now drops any `unit_price`/`quantity`/`moq` whose value is not
    traceable to the reply *in the right context* — a price next to a currency or price word, a
    quantity next to a quantity word or unit (`app/services/extraction_guard.py`) — records the
    rejected claim at zero confidence for the human, and creates no offer when neither a price nor a
    quantity survives. Two currencies in one reply raise `CURRENCY_AMBIGUOUS` instead of silently
    taking the first, and two offer-shaped prices raise `MULTIPLE_OFFERS` with the alternatives kept
    as their own fields. Context, not bare presence: "100" is in every phone number.
137. **The counter-offer envelope has a floor as well as a ceiling.** Walk-away capped the top; a
    proposal at a tenth of the target still passed as `draft_ok` (bench: 10.50 against a 20,000
    target). A proposal below `floor_ratio` (default 50%) of the target now blocks with
    `BLOCK_BELOW_TARGET_FLOOR` — it is a typo, a unit mix-up or an injection, not a negotiation move.
    Per-policy override via `PolicySpec.floor_ratio`; a zero target disables the rule.
138. **The LLM timeout is configuration.** `LLM_TIMEOUT_SECONDS` (default 90) replaces the hard-coded
    `httpx.AsyncClient(timeout=90)` in both providers; a tenant integration may override it with
    `timeout_seconds`. Retries do not apply to a timeout: the caller degrades to the deterministic
    parser and the extraction is flagged `LLM_UNAVAILABLE`.
139. **An issued order is cancellable, and the cancellation never rewrites history.** `cancelled` is a
    second terminal outcome on the purchase order, available from any status including `closed`
    (`cancelled_from_status` keeps where it came from), because the money is the buyer's and a wrong
    award must not have to be corrected with money. The gate is the award's own: the committing
    approval step's role or a delegation to the caller, the segregation-of-duties rule, and that
    approver's limit against the order amount, through `approval.authority` — so nobody below the
    authority that approved the award can cancel, and there is no administrator bypass. The reason is
    mandatory and both the cancellation and a refused attempt are audited.
140. **A cancellation releases what the order still holds, and only that.** The commitment goes back to
    the budget; what a receipt consumed stays consumed, because the goods arrived and the money is
    gone until they return or the supplier credits them. `budget.release_reference` reads the ledger
    the order wrote (so a deleted or recoded requisition cannot strand the money), nets out the
    receipts that consumed on its behalf, and is capped by the budget-wide committed total — the same
    clamp that keeps `close_po` honest. Invoice-level budget reversal is deliberately not used: the
    variance booking compares the invoice total against the budget's global consumed sum, so an
    invoice's own consumption cannot be recovered reliably, and the cancellation derives what is
    owed from the invoice itself instead.
141. **Goods cannot be un-received and an invoice cannot be un-issued.** Cancelling an order that
    already produced paper routes it: a goods return for every receipt that accepted quantity, and a
    supplier credit for every invoice still open. Those obligations are *derived* from the receipts
    and invoices on every read (never frozen in the cancellation row), so a credit note recorded later
    closes its line on the same screen. A cancelled order refuses further shipping, receipts, closure,
    sending, invoicing and invoice approval; its money leaves the spend and savings totals but stays in
    the ledger as the record of what was received. There is no returns module in this build: the
    obligation is recorded, named and shown, and the physical return is executed and evidenced through
    the supplier credit note that settles it.

    *Open question, deliberately left to the owner.* Excluding a cancelled order from
    `spend_breakdown` removes the value of goods that were received and invoiced, while the budget
    keeps that money consumed (correctly: the goods are real). So on a cancelled-with-receipts order
    the dashboard and the budget disagree by exactly the received value. Neither answer is obviously
    right — the dashboard could show the received value as spend under a cancelled order, or keep it
    out and let the budget carry it — and it is a question about how the business reads its own
    numbers, so it is recorded here rather than decided in code. The current behaviour is the
    conservative one: no spend reported for an order the company gave back.
142. **An order with no approving step on record is held to the limit an award of its size would need
    today, and refused when no limit is configured.** Seeded, imported and pre-approval orders have no
    `Approval` row to measure authority against; the fallback is the same `ApprovalLimit` table the
    award gate reads, never an invented seniority, and a missing limit is a refusal rather than a
    pass. If the award's authority exists but nobody holding its role still has a limit that covers the
    order (a limit lowered after issue), the same limit test takes over so an order cannot become
    uncancellable, and the audit row records that basis.

## Contracts and price agreements (design, migration 0040)

The ADR is normative and the design is the specification; these entries are the index, and where one
disagrees with either, they win. Schema only at this stage: no service, API or screen. Three reviews
refused earlier heads for real defects, which is why several entries below name a specific failure
mode rather than a preference.

143. **A contract and a price agreement are two objects, not one.** `contract` is an agreement with a
    period, a ceiling and terms; `price_agreement` is what an item costs from a supplier over a window,
    and may stand alone as a rate card. Different renewal rhythms, different approvers. The link is one
    nullable `price_agreement.contract_id`; a join table would let the same fact be expressed two ways.
    A second link, `price_agreement_line.contract_line_id`, exists because without it a quantity
    ceiling has nothing to measure a release against.
144. **A call-off is its own document, and the read path has to follow it.** `purchase_order.rfq_id`
    and `approval.rfq_id` become nullable; the alternative was fabricating an internal RFQ with one
    offer per call-off, which puts fake competitions in the comparison and in the savings report. The
    first revision said five call sites; there are fifteen, listed once in the design's section 1,
    and three are crashes:
    `approval.py:413` raises `NoResultFound` in the only place authority is enforced, `po.py:181-186`
    dereferences the RFQ while writing `document_html`, and `po_cancel.py:145` passes `None` into
    `authority()` so the segregation set is empty. The rest is silence: analytics drops the money into
    `Uncategorised`, `savings_by_buyer` skips it, `award_link` calls it awardless, receipts and
    invoices skip budget consumption, the rail shows a competition that never happened, and the
    approvals inbox groups by `rfq_id` so every call-off approval lands in one unlabelled bucket.
    `pending_steps` needs the same treatment: it filters on `rfq_id`, which for a standalone call-off
    approval is `IS NULL` and matches every other one in the tenant.
145. **The ceiling is an append-only ledger written at one point only: order issue.** The first
    revision said call-off creation in one section and order issue in another. Release at creation
    leaks ceiling for every abandoned call-off and has no state that gives it back; check at creation
    and release at issue puts the check outside the lock that protects the release, so N pending
    call-offs all pass and then all issue. `check_release` is a read labelled "available now, not
    reserved", `commit_release` is the write under `lock_for_update(contract)`, and the loser of a
    race fails at issue with the shortfall named. There is no `adjust` kind: the ceiling is
    `contract.value`, changed by an amendment, so an adjust would either double count or need a
    negative row that a positive-movement ledger refuses. One row per `(kind, ref_type, ref_id)` is
    enforced by a unique constraint, not only by the service guard `budget.py` uses, which also means
    a document that was unreleased can never be released again: cancellation is terminal here, so a
    correction is a new call-off and a new order. Remaining is **committed, not spent**, and the screen
    says "available to commit".
146. **Contract periods are calendar dates, not timestamps.** A contract runs to a day, and
    `2027-03-31T00:00Z` is already 1 April in Cairo, so a call-off on the last afternoon of the
    contract would be refused a day early. The cost is two date conventions in one schema; the column
    names carry which is which.
147. **Price variance beyond tolerance is a named human decision by default.** Tolerance is the
    contract's, then `tenant.settings["contract_price_tolerance_pct"]`, then 0.5 percent, the same
    shape as the invoice tolerance. Beyond it, `price_variance_policy` is `block`, `warn` or
    `approve`; the default is `approve`, because `block` stops a legitimate purchase and `warn` is a
    number nobody reads. The person who raised the call-off cannot clear it.
148. **The contract alert job proposes and never renews.** `renewal_mode = "auto_renew"` changes the
    message, not the contract: extending an agreement is a commitment and a cron job is not a person.
    The idempotency key is `(tenant_id, contract_id, contract_line_id, kind, threshold)` with `NULLS
    NOT DISTINCT`: the line belongs in the key because five lines crossing 80 percent are five alerts,
    and the flag is load-bearing because contract-level alerts carry no line.
149. **One gate, resolved through an approval subject.** `decide()` resolves the subject once and
    `authority()` takes that subject instead of an `RFQ`, so segregation of duties is enforced
    identically for an award, a release and an amendment, and `po_cancel` uses the same resolver. A
    null check at line 413 would have moved the crash, not fixed it. The excluded pair is the
    subject's requester and buyer, not `contract.owner_id`: the owner is usually the procurement
    manager who is supposed to approve releases. Call-offs go through the delegation of authority **by
    default** (Mo, 17 Dec: the Egyptian market default), configurable with an auto-approve threshold
    that ships at zero. An amendment that raises the ceiling, extends the period or widens the scope
    carries its own approval, or `contract:amend` would be the permission to raise your own ceiling.
150. **The three-way match gains a third price, and a missing snapshot is a defect.** PO lines from a
    call-off snapshot `agreed_unit_price`, so the invoice is compared against the agreed price as well
    as the order: a PO raised above the agreed price matches its own invoice perfectly.
    `CONTRACT_PRICE_VARIANCE` sits beside `PRICE_VARIANCE` because they answer different questions. A
    contract line with no snapshot blocks invoice approval rather than passing, on the same reasoning
    as the sanctions-clear finding.
151. **A contract cannot be activated without a document hash, and the hash is inside the audit
    payload.** The chain proves the rows agree with each other; the hash proves the row agrees with the
    paper. A hash does not prove who signed: that is `signature_reference` and the human activation.
152. **An active contract is amended, never edited, and a renewal is a new contract.** Amendments are
    append-only rows with their own document, effective date and, where they commit exposure, their own
    approval. A renewal sets `renewed_from_id` and leaves the old row's end date alone.
153. **The contract ceiling is net of VAT, and every remaining-value figure says so.** Egyptian
    contracts are quoted net and VAT is applied on the invoice. The second half is the point: a figure
    whose basis is unstated is a figure a CFO has to guess about.
154. **A failed price match is a decision for the buyer, never a silent "off contract".** Resolution
    returns `item_exact`, `category` or `none`. On `none` the buyer is shown the live agreements for
    that supplier and the nearest lines by name, and either picks one or marks the purchase off
    contract with a reason, audited with the candidate list. Fuzzy auto-matching was rejected for the
    same reason the hardcoded savings column was removed. The off-contract decision is per line and it
    routes: covered lines become call-offs, off-contract lines go to the RFQ, and `create_rfq_from_pr`
    refuses with `CONTRACT_COVERS_REQUEST` only when every line is covered. A mixed requisition
    therefore splits, which is the normal case, and the RFQ carries the reason the buyer gave instead
    of the buyer reaching for the market-test override written for a different purpose.
155. **The price key is normalised on both sides, in `numbers.py`, and stored.** `normalise_item_key`
    lives beside `normalize_uom` and calls `normalize_digits` first: the locale is `ar` and the rest of
    the parse path already accepts Arabic-Indic numerals, so `حديد ١٢ مم` and `حديد 12 مم` must not be
    different keys. It truncates the raw string to 120 characters before normalising, which is the
    order `price_history` already applies when it writes `item_key`; the two orders agree for every
    description of 120 characters or fewer and disagree only when a longer description's punctuation
    collapses its first 120 characters below 120. `item_key_norm` is stored on `price_history`,
    `contract_line` and `price_agreement_line` and backfilled in 0040, and is the only key a
    comparison joins on. The cap is now a matching rule, so it is handled three ways: `item_key_capped`
    (never on `price_history`, whose key is already truncated) sends every truncated key to the
    picker; `raw_key_digest` joins the tier constraint and is **empty unless the key is capped**, so
    two truncated descriptions coexist while `Rebar 12mm B420D` and `rebar, 12 mm b420d` still
    collide; and the cap is computed on the incoming description, because a requisition line stores
    neither key nor flag. `services/extraction.py` and `services/seed.py` both write it, and
    `benchmark_price` keeps the raw key and is not part of the comparison. The build must add three
    tests: the migration's normaliser agrees with the service's, an Arabic-numeral pair, and a capped
    key never reported as exact.
156. **Unit conversion must be plausible, not merely present.** `numbers.unit_factor` reads a
    hardcoded table in which `pcs`, `box`, `set`, `bag`, `roll` and `drum` are all 1, and
    `unit_conversion`, which looks like the factor of record, is seeded and read by nothing. So `drum`
    against `pcs` returns 1.0 rather than `None` and the comparison runs one to one with no flag. A
    factor of exactly 1 between two different units is refused unless `unit_conversion` says otherwise
    for that pair, and the refusal is `UOM_NOT_CONVERTIBLE` with both units shown.
157. **The RFQ-or-call-off invariant is a CHECK constraint, and the migration is 0040.** The first
    revision rejected a CHECK on the grounds that it needs a batch table recreate on SQLite; the
    migration already batches `purchase_order` and `approval` for the NOT NULL relaxation, so it costs
    nothing. The revision is 0040 because the pre-demo fixes take 0039 and land first; its
    `down_revision` literal still names `0038_audit_chain_unique` and is marked provisional, and
    `test_migrations_graph.py` fails loudly on two heads so the re-parent cannot be forgotten quietly.

158. **Supplier performance is measured from deliveries, judged over a period, and overridable only
    with a name and a reason.** Quality was a typed field and `rate_from_outcomes` passed it through, so
    a delivery the requester rejected at inspection left the score untouched while the receipt held the
    evidence. Quality is now accepted ÷ delivered quantity (quantity weighted, so rejecting 1 of 1,000
    is not the same event as rejecting 1 of 1; a receipt rejected at inspection counts as nothing
    accepted); OTIF is per order, in full and on time against the promised date, with an order that has
    no promise reported as unmeasured rather than assumed on time; invoice accuracy is the share of
    invoices whose recorded three-way match came out clean. The composite is a weighted mean over only
    the metrics that have data and null when there are none, because "no evidence" and "bad" are
    different statements. A manual judgement survives, but beside the measured value with an actor and
    a reason in the audit chain, and the scorecard says which number is in force. Reviews record one
    period each, with the snapshot the reviewer saw, so a bad year stops following a supplier for ever.
    Weights and the grace period are tenant settings with documented defaults (0.40/0.40/0.20, 0 days).
    A composite is only presented above an evidence floor (default 3 measured orders and 2 receipts) and
    the same floor governs the live rating that supplier selection reads: one accepted delivery is not a
    100% supplier, and the scorecard never shows a number without the counts behind it. Invoice accuracy reads the
    first three-way match, not the latest run, excludes voided invoices except ones that were wrong when
    they arrived, and leaves "billed before the receipt was confirmed" out of the figure as promptness
    rather than error.
    Consequence: `supplier.rating_quality` is now derived, a typed quality figure needs a reason, and
    `POST /suppliers/{id}/ratings` refuses a quality value without one.

159. **A quote that arrives by phone is an offer, and it goes through the same writer as a parsed
    reply.** The comparison screen was only reachable from a supplier's message: a buyer who took a
    price over the phone had no way to record it, so a demo (or a real Tuesday) needed a hand-built
    row before anything downstream could be shown. `POST /rfqs/{rfq_id}/offers` writes that offer
    under `offer:verify` - the same authority as confirming a parsed field, because it is the same
    act - and it refuses an RFQ that is not still buying, a supplier who was not invited, a second
    offer for a supplier who already has one (a revision is a negotiation round, not a second
    column), a line from another RFQ, a duplicate line, and a price that is not positive. The offer
    lands `verified` rather than `received`: a person read the numbers, which is what the
    verification drawer does to a parsed one. Lines, subtotal, FX, the base total, the price-history
    row, the invitation's `responded` state and the RFQ's move to `replied` all come from one
    function (`services/offers.py:write_offer`) shared with `services/extraction.py:_build_offer`,
    because two copies of that arithmetic drift the first time one of them is fixed. The quote's
    letterhead numbers - tax registration and commercial register - are optional and checked against
    the supplier's record: a number that contradicts it is a refusal (the quote is another firm's),
    a number the record was missing is captured with the offer, and a malformed one is a 422.
160. **The demo dataset is invented, labelled, and consistent in every direction.** It is shown to
    clients as a real Egyptian procurement department, so the master data reads like one: firms
    named in the market's idiom, a governorate and industrial zone in the address, a phone in the
    prefixes that zone uses, rebar near 40,000 EGP a tonne rather than a 21,000 from an older sheet,
    and the tax registration number (nine digits, also the VAT number) and commercial register
    number with its issuing office - the pair, because a register number is unique only within its
    office. Every firm is invented and says so: no name, number, address or phone is taken from a
    real company, because publishing a real firm's tax record in a demo is a worse defect than an
    unconvincing one, and each row carries a `demo_data` flag and a note the suppliers screen shows.
    The same review that found the seeded reply-without-an-offer found three more shapes of the same
    falsehood - invitations that said nobody answered beside offers, a stage history that skipped the
    reply, a `selected` offer with no approval and no purchase order (which analytics reads as
    realised savings) - and a timeline in which an RFQ was sent after it was answered. The seed now
    writes each RFQ's timeline once, in order (`services/seed.py:_backdate_rfq`), and
    `tests/test_seed_open_rfq_offers.py` asserts every direction, including that the tests fail on the
    seed they were written against.
161. **The ETA wire format follows the Postman collection, and the taxpayer facts are a per-tenant
    profile rather than a constant.** The ETA publishes two descriptions of the same API and they
    disagree: the prose Invoice v1.0 page writes `i`, `internalId`, `branchId` and a signature `type`,
    while the R3.0 Postman collection and the ETA's sample document write `I`, `internalID`, `branchID`
    and `signatureType`, and put submission on `/api/v1/documentsubmissions`. The collection is the
    wire, so the collection wins and `services/eta/spec.py` records every disagreement next to the
    constant; validation reads either spelling so an older client's document is checked rather than
    rejected on a capital letter. The collection's invoice sample is version 0.9, so the version
    string and the field set still come from the v1.0 prose page. Separately: the ETA needs a
    registration number, an activity code from its published table, a branch id and a structured
    address, and the schema had none of them. They are a per-tenant row (`tenant_eta_profile`,
    migration 0043) entered by an administrator and validated at save time — the activity code
    against the 435-code published table, the registration number as digits, the eSeal certificate
    against the profile's number — because a plausible-looking tax registration number on a filed
    invoice is worse than a refusal. Secrets (Client Secret, eSeal key material) are envelope-
    encrypted like the integration store. The supplier gained `governate`, `building_number` and
    `postal_code` for the receiver side of a tenant-issued document, and a `PATCH /suppliers/{id}`
    to fill them. The document's issuer is explicit (`issuer_role`), with no default: a purchase
    invoice is the supplier's document and cannot be filed by the buyer, while a tenant-issued
    document can be signed and submitted with the profile's seal — and only with the separate
    `eta:file_as_issuer` permission plus a recorded justification, because one request field should
    not be enough to turn a purchase into a sale. The invariant is "the holder of
    `eta:file_as_issuer` may file", not "only an admin may file": no other role carries the
    permission today, but the rule is the permission.

161. **A supplier message has a transport, or it says it was not sent.** The RFQ path recorded every
    invitation as `sent` because the platform's fake email adapter answered `ok=True` in memory, and
    `messaging.send_message` decided the status from the error string alone, so `ok=False` with an
    empty error also read as sent; `delivery_status` and `sent_at` were stamped unconditionally, the
    invitation advanced to `sent`, the RFQ board moved to its `sent` stage, and an `OutboxEvent`
    published `message.sent` that nothing ever consumed. Meanwhile the tenant's real mailbox lived in
    a second stack (`TenantEmailConfig`, `/admin/email-config`, `services/email_provider.py`) that the
    purchase-order send and the notification outbox used, so a tenant could save and successfully
    test-send a mailbox while RFQ dispatch still went out through the fake. There is now one mailbox,
    one client and one vocabulary. `/admin/email-config` is the only email configuration (the
    duplicate SMTP kind is gone from the integrations catalogue), and `services/email_provider.py` is
    the only SMTP client: the RFQ path, the purchase-order send and the outbox all leave through it,
    so the recorded id is the `Message-ID` that went on the wire and an attachment is the attachment
    the server received. `services/email_delivery.py` resolves the sender — the tenant's mailbox,
    then the deployment mailbox from `SMTP_*`, then nothing — and returns an attempt whose outcome is
    `sent`, `failed` or `not_configured`, with the server's own words kept on the row
    (`channel_message.extra["delivery"]`) and in the channel event. A message reads `sent` only when
    a server accepted it: `sent_at` stays null otherwise, the invitation does not advance, the RFQ
    does not enter its `sent` stage, the outbox writes `message.not_sent` with the reason instead of
    publishing a send, and usage is metered only for real sends. `comm_status` gained `not_sent`, so a
    row whose every outbound message failed or was never attempted cannot read as sent on the RFQ
    board, and the API carries `delivery_outcome`, `delivery_transport` and `delivery_error` per
    supplier plus the email state for the screen to say plainly that no mailbox is configured. A fake
    adapter is never a transport, for any channel: WhatsApp and SMS still hand the request to the
    adapter so its payload stays testable, but a fake provider's `ok=True` is recorded as
    `not_configured`, never as delivery. Delivery receipts stay out of scope; the difference between
    "a server accepted this" and "nothing was attempted" is not.

## Frontend theme

162. **Supplier discovery fails closed when provider configuration or service availability is missing.** A selected live search provider must have its credential, outages remain errors rather than empty success, and synthetic suppliers require a distinct local-only opt-in. Search failures are surfaced to the UI with an actionable message.
163. **A selected real payment provider never degrades into a successful fake transaction.** Stripe without its secret is rejected, including when the broad fake-provider override is set; a fake gateway must be selected explicitly.
164. **Provider safety extends to OCR, speech, and incomplete payment gateways.** Synthetic OCR and speech fixtures use separate local-only opt-ins and are refused in strict environments; Whisper without required credentials refuses. Paymob is rejected until its adapter has real credential settings and a live provider path.

165. **Budget enforcement is the tenant's decision, and one gate decides every commitment.**
    `BUDGET_ENFORCEMENT_ENABLED` alone meant every tenant shared one answer, an operator could not see
    which tenant refused anything, and an enforcing tenant looked exactly like a recording one until
    someone read the environment. `tenant.budget_enforcement` now holds `''` (not decided - inherits
    the deployment default, which is off, so an existing install is unchanged), `off` or `enforce`,
    and `services/budget.enforcement_state()` is the single resolver that reports the mode, the layer
    that decided it and its effect. Every route that creates a commitment goes through
    `budget.commit_document()`: submit, RFQ creation (the requisition's `clarification_resolved` never
    meant money, so a requisition could reach an award with no commitment behind it), and the order
    that hardens the award (which used to return silently with no requisition and with no envelope).
    With the mode on, an uncoded document, one with no amount and one whose scope has no active
    envelope are refused rather than passed; a refusal carries the envelope, the amounts, the
    shortfall and the remedies, each with the permission that grants it. With the mode off nothing is
    refused and the decision says so (`recorded_only`, plus why nothing was recorded), so "off" is a
    visible state rather than a silence. The public `commit(enforce=False)` escape hatch is gone:
    `commit` always checks, and the only unchecked write is private and reachable only through the gate.
166. **An API key names its tenant before a tenant is bound, and a revocation bites on the next
    request.** `api_key` is tenant-scoped with FORCE row-level security, so a key - which arrives
    before any tenant is known - cannot be resolved by an ordinary SELECT. Migration 0045 adds
    `api_key_tenant_for_hash()`, a SECURITY DEFINER function that answers with a tenant id and nothing
    else for a live key, following the shape 0036 used for public portal tokens. The row is then read
    on the request session with the tenant bound, and the revocation check is repeated there, so the
    row wins if the two ever disagree. Nothing is cached: the lookup runs on every request, because
    the only revocation an operator can perform is the one that takes effect immediately. Scopes are a
    closed catalogue of read-only RBAC permissions (`services/api_keys.API_KEY_SCOPES`); a key can
    never be granted a write, a decision or an admin scope, and the machine surface is read-only by
    construction.

## Ledger currency (migration 0046)

167. **The ledger is kept in the tenant's base currency, and the rate is frozen on every line.**
    Each `journal_line` carries its own `currency`, the `base_currency` it was converted to, the
    `fx_rate` used and the converted `debit_base`/`credit_base`. The rate is chosen once, in
    `post_entry`, and written on the row: a later FX change cannot rewrite a posted entry, and every
    report (trial balance, cost report, supplier sub-ledger, spend analytics) sums base amounts
    instead of adding different currencies under one label. Spend analytics converts each order at
    the rate for its own order date, because a commitment total in one currency is what a buyer
    reads. A reversal copies the original's rate and swapped base amounts, so it cancels the entry to
    the fils even after the market has moved. `cost_allocation` and `supplier_ledger_entry` store the
    same facts, written once when the row is created, because both tables are append-only; a cost
    allocation is therefore materialised at posting, when its amount and base amount are both
    decided. Conversion rounds each line to four places, and a residual of a few 0.0001 between the
    two base sides lands on the entry's largest line, so a converted entry still balances exactly.

    **Rows posted before 0046.** A row already in the base currency converts at 1. A foreign row uses
    the latest rate the tenant had recorded on or before its entry date. Where a foreign row has no
    recorded rate, migration 0046 **refuses to run** and names the rows and the missing pair; it does
    not relabel a foreign amount as base currency at 1, which would put a confident wrong number in
    the books. The operator records the missing `fx_rate` rows and runs `alembic upgrade head` again;
    the check runs before any column is added, so a refused upgrade leaves the schema untouched. The
    backfill binds `app.tenant_id` per tenant while it reads and writes, because those four tables are
    FORCE ROW LEVEL SECURITY and an unbound migration reaches zero rows, converts nothing and still
    exits 0 - the silent no-op 0044's docstring names. `docs/RUNBOOK.md` carries the operator check
    that the rows really landed.

    **FX gain/loss is not booked.** When a foreign invoice is paid at a different rate from the one
    it was posted at, the difference stays in the AP control account. It is not left invisible: the
    supplier sub-ledger reports it as `fx_difference` per supplier (and `fx_differences` per invoice
    on the supplier account), the supplier-balances list carries `total_fx_difference`, and the
    supplier ledger drawer shows "Unreconciled FX" when it is non-zero. Booking it needs an FX
    gain/loss account and a posting rule, which is a separate change.
