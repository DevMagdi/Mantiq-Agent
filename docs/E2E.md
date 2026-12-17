# End-to-end testing

Two layers, because they answer different questions.

| Layer | Question it answers | Runs where |
| --- | --- | --- |
| `scripts/e2e_journeys.py` | "Do the real integrations work together, across two replicas?" | Every CI build, and any laptop |
| `frontend/e2e/*.spec.ts` (Playwright) | "Does a browser actually render and drive this?" | A machine with browser binaries |

## 1. Headless journeys (always available)

```bash
python scripts/e2e_journeys.py            # from the repository root
```

The script builds its own environment and tears it down again:

1. migrates a temporary database (`alembic upgrade head`), bootstraps and seeds the demo tenant;
2. starts a real Redis (`redis-server`, from the `redislite` dev dependency or `PATH`);
3. starts **two** uvicorn replicas on free ports, both pointed at that Redis and the same database;
4. starts a vendor-side HTTP server that speaks the Twilio Messages API (including the account
   resource Twilio's own SDKs verify against), the Anthropic Messages API and the OpenAI
   chat-completions API;
5. leaves the *platform* on the fake providers (`WHATSAPP_PROVIDER/SMS_PROVIDER/TELEPHONY_PROVIDER/
   LLM_PROVIDER=fake`) and no vendor secret in the environment, so every real call below can only
   come from credentials saved through the Integrations screen;
6. opens one WebSocket per replica and drives the journeys.

It then asserts fifteen things, printing `PASS` per journey:

* sign in, token refresh (single-use cookie), sign out revokes the refresh session;
* requisition → clarification → submit → RFQ → dispatch;
* an outbound WhatsApp quote request that Twilio (the stub) really receives, with the `whatsapp:`
  addressing and the sender number;
* an **unsigned** inbound webhook is refused with `401`, a **signed** one is accepted;
* the resulting `offer.extracted` frame arrives on the socket of **both** replicas;
* a supplier reply is extracted by the real LLM provider over HTTP (`anthropic:<model>` recorded);
* `/channels/capabilities` reports the real provider;
* turning the WhatsApp feature flag off makes the server refuse a send (`BLOCK_FEATURE_OFF`);
* **integrations**: a tenant administrator saves a real Anthropic key and Twilio credentials on the
  Integrations screen — both adapters flip `sandbox`/`fake` → `live`, the secret is never echoed back
  (only `••••` + the last four characters), both probes really hit the vendor (the Twilio probe
  authenticates against `/2010-04-01/Accounts/{sid}.json`), and a reload still hides the secret;
* **integration safety**: `PATCH enabled:false` makes the adapter `disabled` and the next supplier
  reply is extracted with **no** vendor call and no `anthropic:` model recorded, then re-enabling
  restores the real provider.

Options: `--database-url postgresql+asyncpg://…` to use PostgreSQL, `--redis-url redis://…` to use an
existing Redis, `--keep` to keep the temporary database for inspection.

## 2. Browser suite (Playwright)

```bash
cd frontend
npx playwright install chromium     # needs network access to the Playwright CDN
npm run e2e                         # starts the Vite dev server itself (webServer in the config)
```

On hosts where the Playwright CDN is unreachable, the same suite runs CDN-less through the
`@sparticuz/chromium` npm package (a Chromium build shipped via the registry):

```bash
npm run e2e:local                   # unpacks al2023 libs, launches that Chromium, runs the suite
```

Both paths are supported by `playwright.config.ts`: where `PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH` is
set the config launches that binary; otherwise Playwright uses its own browser download. Status at the
time of writing: **38 of 38 tests pass across the ten spec files**, run with `npm run e2e:local` by the
`Shipped stack + full browser suite` job in `.github/workflows/stack-e2e.yml`, which reports the count
it collected and refuses a run that skipped, retried or lost a test. The `e2e` job in
`.github/workflows/ci.yml` runs four of those specs on every push - `journey`, `sourcing`,
`cross-tenant` and `post-rfq`, five tests - through the same CDN-less Chromium path, not the whole
suite. (Counting `test(` sites gives 23, not 38: `screens.spec.ts` generates one test per row of a
16-route table plus the 404, so the source has fewer call sites than the run has tests.)

Prerequisites: the backend running on `http://127.0.0.1:8000` with the demo tenant seeded
(`procureai bootstrap --demo`), because the suite signs in with the demo accounts. To point it at a
deployed environment instead:

```bash
E2E_BASE_URL=https://staging.example.com npm run e2e
```

What the specs cover:

| Spec | Coverage |
| --- | --- |
| `auth.spec.ts` | sign-in form, wrong password, anonymous redirect, sign-out, Arabic (RTL) default and the English switch |
| `screens.spec.ts` | all 16 navigable routes mount without a console error or an error boundary, per role — plus the in-shell 404 for an unknown URL |
| `realtime.spec.ts` | the session token opens an authenticated socket, `connected` then `pong`, and an invalid token is closed with `4401` |
| `integrations.spec.ts` | the Integrations screen renders real per-provider fields (no JSON textarea), an incomplete save reports `Error` with the missing field names, and enable/disable round-trips through the API |
| `journey.spec.ts` | the requester's leg: a typed need becomes a requisition, budget-coded and clarified until it is ready to source |
| `sourcing.spec.ts` | a ready requisition becomes an RFQ through the drawer, and the board it lands on |
| `cross-tenant.spec.ts` | a second tenant cannot open another tenant's RFQ by URL, and its row is absent from the list by row id - in the board payload and in the rendered rows |
| `post-rfq.spec.ts` | the award from the Details header, the approval chain, the order, a short receipt, the invoice and the payment - and the comparison tab's own **Request approval** as the other entry path |
| `storage.spec.ts` | an uploaded spreadsheet is written to object storage and parsed back, and a supplier reply with an attachment is stored and read back for extraction |
| `verification-drawer.spec.ts` | the drawer renders right-to-left in Arabic with the currency undecided, sets price and currency in one action, reads correctly once settled - and the shell does not scroll sideways |

`npm run e2e:typecheck` compiles the suite under the project's strict TypeScript settings and runs in
CI, so the specs cannot rot silently even where browsers are unavailable.

### CI

The `e2e` job (`.github/workflows/ci.yml`) migrates a real PostgreSQL 16 from scratch, bootstraps and
seeds the demo tenant, serves the API against a real Redis (`RATE_LIMIT_BACKEND=redis`,
`WS_FANOUT_ENABLED=true`) and runs this suite on every push through the same CDN-less Chromium path
(`npm run e2e:local`), so the CI job needs no browser CDN and no apt step. The specs mutate the
shared demo tenant, so they run on a fresh database per run and one worker at a time. (An earlier
revision of the job used `npx playwright install --with-deps chromium`; the library install step
failed on the runner and the CDN-less path is what runs now — one browser source, everywhere.)
`npm run e2e:typecheck` still keeps the specs honest where browsers cannot be installed at all.

## 3. Unit-level end-to-end

`tests/test_api_p2p_accounting_e2e.py` and `tests/test_api_phase4_full_cycle.py` still walk the whole
purchase-to-pay cycle over HTTP with eight personas. They are the fastest regression net; the two
layers above add "the providers are real" and "a browser works".

## The full journey: what the running product actually does

Written down from driving the real stack (backend + vite + Chromium via `scripts/local_e2e.sh`), so
the next person does not rediscover it click by click.

**Leg 1, the requester (implemented in `e2e/journey.spec.ts`).**

1. `/requests` → **New request** opens a drawer. `#intake-text` needs at least 12 characters;
   **Analyse request** posts to `/api/v1/intake/text` and the drawer closes onto the new requisition.
2. The requisition opens as a dialog titled with its code (`PR-YYYY-NNNNN`). It carries **Budget
   coding** (cost centre, category) and the screen says a request that is not coded is never checked
   against a budget, so a person codes it before submitting.
3. **Clarifications** are answered one at a time (type, then **Save**) or waived. Waiving the last
   open question is what makes the requisition ready: the **Submit to create RFQ** button disappears
   and the footer offers **New RFQ** instead. There is no separate submit click to wait for.
4. The requisition is now ready to source.

**Leg 2, sourcing (implemented in `e2e/sourcing.spec.ts`).** **New RFQ** opens a drawer on `/rfqs`
with: the purchase request preselected, an optional RFQ code, **Deadline** (days, default 7),
**Negotiation mode** (draft only / semi-automatic / bounded autonomous), and a supplier checklist with
each supplier's country and score. **Save** stays disabled until the required fields are set. The board
behind the drawer has columns Draft, Sent, Replied, Negotiating, Closed.

**Leg 3, money (the paid half of `e2e/post-rfq.spec.ts`).** After the award the approval chain is what
creates the purchase order (`/purchase-orders` says so when empty). Invoices are recorded and matched
on `/accounting`, payments recorded from the invoice, and the dashboard totals are the assertion that
ties the whole journey together.

**The receiving boundary, which the journey must assert in both directions.** `app/services/receiving.py`
refuses `accepted + rejected` above what was received (`QUANTITY_OVERFLOW`) and checks `accepted`
against the outstanding quantity rather than against `received` (`OVER_RECEIPT`). So a short
acceptance - 8 accepted out of 10 received with nothing rejected - is valid and must book, while an
over-receipt must be refused. The frontend form was once stricter than the service and blocked real
receipts, which is why the pair belongs in the journey: two assertions, opposite directions, same
boundary. The contract smoke stops at the approval decision, so the post-award half is covered in two
places rather than one: over HTTP by `tests/test_api_p2p_accounting_e2e.py`, and in a browser by this
journey.

**Leg 4, the post-RFQ chain (implemented in `e2e/post-rfq.spec.ts`).**

Driven from the running product, so the next person does not rediscover it:

- The RFQ detail screen carries tabs: **Details**, **Comparison matrix (n)**, **Negotiation**,
  **Human verification**, **Messages**. The award itself belongs to the comparison; since the
  award-placement work the Details header also carries a **Ready to award** signpost to it, and that
  signpost awards nothing on its own, so the chain is still entered from the comparison.
- Before an offer exists there is no award action and **Export** is disabled, which is correct.
- **Dispatch to suppliers** appears only while the RFQ is undelivered. Each supplier row then has
  **Send WhatsApp** and **Switch channel**.
- There is no "simulate a supplier reply" control in the interface: replies arrive from the outside.
  The journey therefore injects one with `POST /api/v1/rfqs/{id}/simulate-reply`
  (`supplier_id`, `unit_price`, `lead_time_days`) and does everything else through the UI. A spec
  that hides that would be claiming the supplier answered by clicking.
- The approval chain is decided per role - the manager cannot decide the finance step, and the API
  refuses with `APPROVAL_WRONG_ROLE` (`tests/test_approval_chain_roles.py` proves it at the API level).
- Since `feat/rfq-award-placement` the Details screen also carries a primary **Ready to award** /
  **جاهز للترسية** action. It is a claim about the RFQ, so it is only on screen when the claim is
  true: at least one offer came back that is not rejected, no offer is `selected`, the status is one
  the RFQ can still be awarded in (`draft`, `sent`, `replied`, `negotiating` - never `closed`,
  `cancelled` or `expired`), the comparison is not `blocked_for_low_confidence` (the matrix's own
  warning asks for a verification before comparing or awarding, and the claim must not contradict
  it), and the reader holds `comparison:read` and `rfq:update`. A rejected quote stays a column on
  the matrix so the decision that excluded it stays visible, which is why the gate is "every column
  is rejected" rather than "any column is rejected": one live offer means there is still something
  to award, and naming a rejected offer to the endpoint is refused on its own. It moves to the
  comparison and nothing else; the chain still starts from that tab's **Request approval**, which is
  why the spec walks both entry paths. The endpoint refuses a chain on a terminal RFQ, on an RFQ
  with nothing awardable, on an offer that was rejected, or on offers that commit nothing
  (`APPROVAL_RFQ_NOT_OPEN`, `APPROVAL_RFQ_HAS_NO_AWARDABLE_OFFER`, `APPROVAL_OFFER_REJECTED`,
  `APPROVAL_OFFER_COMMITS_NOTHING`; the response body carries them lower-cased, e.g.
  `approval_rfq_not_open`, which is the form `tests/test_api_request_approval_awardable.py`
  asserts), so the label is no longer the only thing standing between a cancelled request and an
  approval.

**The money path is gated by a confirmed receipt, not by the order.** Probed from the running
product: the purchase-order screen offers **Record invoice**, and the drawer that opens says "No
invoice recorded" with the reason - *a requester confirms the delivery; the warehouse cannot sign off
on its own receipt*. So the post-RFQ journey continues: warehouse records a goods receipt, the
requester confirms it, and only then does the invoice drawer enable **Record and match**. A spec that
tries to invoice straight off the order will find the button disabled and learn nothing about why.
