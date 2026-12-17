# ADR-0143: Contract management and price agreements

**Status:** proposed, second revision after review. Design accepted for build; no service code exists
yet.
**Date:** 17 December 2026, revised the same day.
**Context document:** `docs/design/contracts-and-price-agreements.md`.
**Schema:** migration `0040_contracts`.

## Context

The product buys well and remembers badly. A requisition, an RFQ, a comparison, an award, an order, a
receipt, an invoice and a posting are each a document with a hash, and the chain from need to ledger
is real. What is missing is the thing that comes before the first requisition: the agreement with the
supplier that says what we pay, for how long, and up to how much.

Without it, every purchase is a fresh competition. That is a cost problem (the negotiated price is
forgotten the moment the offer expires), an adoption problem (a buyer will not re-run an RFQ for a
consumable they buy every month, so they buy it outside the system and the coverage figure becomes a
fiction), and a governance problem (a purchase order can be raised at any price, and the three-way
match confirms it happily, because the match compares the invoice with the order and never with what
was agreed).

The first revision of this ADR was refused by review for six reasons, four of them corrections to its
own text and two corrections to premises it had inherited from the surrounding code. They are folded
into the decisions below, and the fact that they were wrong is worth recording: the ceiling
arithmetic, the price key and the unit factor were each plausible, each looked verified, and each
would have shipped a bug that only appears once rows exist.

## Decisions

### 1. A contract and a price agreement are different objects

**Decision.** Two entities. `contract` holds parties, period, ceiling and terms. `price_agreement`
holds what an item costs from a supplier over a window, and may reference a contract or stand alone.

**Why.** They are renewed on different rhythms, approved by different people and audited for different
things. A rate card outlives the contract that introduced it. A services contract has no item prices
at all. Merging them forces one of two bad shapes: duplicate the rate card for every contract, or
create a contract row per item.

**Rejected: one `contract` table with a `kind` discriminator.** It reads simpler and fails on the
second requirement: a supplier's price list with no agreement behind it has no period, no ceiling and
no approver, so half the columns become nullable and every query has to know which kind it is looking
at.

**Rejected: a join table between contract and price agreement.** It lets the same fact (which contract
a price belongs to) be expressed two ways, and every read would handle both. One nullable
`contract_id` is one resolution path.

**Trade-off.** A price agreement that belongs to several contracts is not expressible. A supplier's
rates are per supplier, not per contract, so the standalone form covers it.

### 2. A call-off is a document, not an RFQ with one offer, and the read path has to follow

**Decision.** `contract_call_off` is its own entity. `purchase_order.rfq_id` and `approval.rfq_id`
become nullable, and a contract order carries `contract_id` and `call_off_id` instead.

**Why.** The alternative is to fabricate an internal RFQ with one offer for every call-off. That puts
fake competitions on the RFQ board, in the comparison screen and in any savings figure, and an auditor
reading the trail reads a fiction. The schema is the audit evidence; inventing documents to satisfy a
NOT NULL constraint is the shortcut this codebase has spent a year removing.

**The cost is larger than the schema change, and the first revision understated it.** It said five
call sites. There are fifteen, listed once in section 1 of the design; this decision does not restate
the list, because a list in two documents drifts and this one already did. Three of the fifteen are
crashes rather than gaps, and they are worth naming here because they define the work:
`approval.py:413` raises `NoResultFound` in the only place authority is enforced, so on a call-off
nothing is checked at all; `po.py:181-186` dereferences the RFQ while writing `document_html`, so
creating a contract order fails; `po_cancel.py:145` passes `None` into `authority()`, so the
segregation set is empty and any holder of the approver role with a limit can cancel a contract
order.

That list is in the design as a build checklist. A design that stops at the schema hands the team a
feature that crashes on its first document.

**Rejected: a separate `contract_order` document that never becomes a purchase order.** Receipts,
invoices, matching, postings and the audit package are all keyed on `po_id`; a parallel order type
duplicates the whole post-award half of the product.

**Rejected: keep `rfq_id` NOT NULL and give call-off orders a synthetic RFQ marked internal.** Same
fiction, plus a second hidden state every report has to exclude.

### 3. The ceiling is an append-only ledger, written at one point only

**Decision.** `contract_ledger` with `release` and `unrelease`, amounts strictly positive, one row per
`(kind, ref_type, ref_id)` per contract. `remaining = contract.value - (sum(release) -
sum(unrelease))`. The release is written **when the order is issued**, inside the contract's row lock.

**Why an append-only ledger.** `budget.py` already does exactly this, for a stated reason: a stored
balance and the rows that justify it drift, and the drift is found by someone else.

**Why one write point.** The first revision specified release at call-off creation in one section and
at order issue in another. Both are wrong on their own. Release at creation leaks ceiling for every
call-off that is rejected or abandoned, and there is no state that would ever give it back. Check at
creation and release at issue leaves the check outside the lock that protects the release, so N
pending call-offs each pass their own check and then all issue.

So `check_release` is a read, labelled "available now, not reserved", and `commit_release` is the only
write, under `lock_for_update(contract)`. Two approved call-offs competing for the last 100,000: the
second fails at issue with the shortfall named and returns to `approved` with the refusal recorded.
That is the honest outcome, and it costs no reservation machinery.

**Why no `adjust` kind.** An `adjust` row would either double count against a header that already holds
the current value, or need a negative amount, which `budget._entry` refuses and a positive-movement
ledger cannot express. The ceiling changes by amendment, and the amendment is the record.

**Why a unique constraint and not only a service guard.** `budget.py` guards with
`_existing(kind, ref_type, ref_id)`, which is correct and is one forgotten `if` away from a double
release. `uq_contract_ledger_movement` is the backstop, and a retried issue is a normal Tuesday.

**The line link is enforced for quantities only.** `contract_ledger.contract_line_id` is nullable
because a value-only release has no line, and `ck_contract_ledger_quantity_line` refuses a movement
that carries a quantity without one. That a line-based contract's release names a line is
service-enforced: a bug there gives a release that counts against the value ceiling and no quantity
ceiling. Stated because idempotency got a unique key and this guarantee did not.

**One release and one unrelease per document, permanently.** The constraint also means a document
that was unreleased can never be released again. That is deliberate rather than a gap: cancelling an
order is terminal here (DECISIONS 139), so re-issuing the same order is not a legitimate operation,
and a correction is a new call-off and a new order with its own approval, linked back through
`contract_call_off.supersedes_call_off_id` with the `unrelease` reason naming the successor. Stated in
the design so a builder does not add a fourth kind to work around a constraint that is doing its job.

**`remaining` is committed, not spent.** It measures what can still be drawn on. Values that become
known after issue, an invoice total, a receipt, a price correction, release nothing, because a
ceiling is exhausted by being drawn on and not by being paid. The screen labels it "available to
commit"; a CFO who reads it as headroom against spend reads it wrong.

**Rejected: a `hold`/reservation lifecycle.** It closes the race at creation and costs a second
lifecycle, an expiry sweep and a new set of states, to protect a control that only bites when a
contract is nearly exhausted. Revisit if a client actually hits it.

### 4. Contract dates are `Date`, not `UTCDateTime`

**Decision.** `start_date` and `end_date` are calendar dates. Every other period in this schema
(`budget.period_start`, `rfq.deadline`) is a timestamp.

**Why.** A contract runs to a day. With a timestamp, `2027-03-31T00:00Z` is already 1 April in Cairo,
and a call-off placed on the last afternoon of the contract is refused a day early, or accepted a day
late, depending on which side of the boundary the code compares.

**Cost.** Two date conventions in one schema. The column names carry it and the migration docstring
says it once.

### 5. Price variance is a policy on the contract, defaulting to a named human decision

**Decision.** Tolerance from the contract, then the tenant setting, then 0.5 percent. Beyond
tolerance, `price_variance_policy` is `block`, `warn` or `approve`, defaulting to `approve`.

**Why.** Three buyers will answer this three ways and all three are defensible. A fixed-price
agreement should block. A commodity line should warn. The general case should stop and ask a named
person, because the failure this feature exists to prevent is a price quietly drifting away from what
was agreed, and both `block` and `warn` fail at that in opposite directions.

**Trade-off.** A default of `approve` means a demo can hit a stop. The decision screen is one click
and the refusal names both prices and the person who can clear it.

### 6. The alert job proposes and never renews

**Decision.** `procureai.contract_alerts` runs daily, writes a `contract_alert_log` row per alert, and
notifies. `renewal_mode = "auto_renew"` changes the message, not the contract.

**Why.** Extending an agreement is a commitment. `policy_engine.py` already refuses the agent every
verb that commits, and an auto-renewing contract would be the largest commitment in the product, made
by a cron job, at 6am, unseen.

**Idempotency.** The unique key is `(tenant_id, contract_id, contract_line_id, kind, threshold)` with
`NULLS NOT DISTINCT`. The line belongs in the key because five lines crossing 80 percent are five
alerts; the flag is load-bearing because contract-level alerts carry no line, and the default NULL
handling would let all of them share a key without colliding. SQLite ignores the flag, so the service
checks for an existing row there, as 0038 already does for its chain index.

### 7. One gate, resolved through an approval subject

**Decision.** `decide()` resolves the approval's subject once, through
`resolve_subject(session, tenant, approval)`, and `authority()` takes that subject instead of an
`RFQ`. A subject is an award, a call-off or an amendment, and it carries the code, the currency, the
requester, the buyer and the documents. Every caller, including `po_cancel.cancel_authority`, goes
through the same resolver.

**Why.** `decide()` is the only place authority is checked, and it currently hands an `RFQ` to
`authority()`, `split_problems()`, `award_commitment()` and `finalize_award()`. Adding a null check at
line 413 would move the crash rather than fix it: the gate has to be told what it is gating. One
resolver keeps the gate in one function, which is the property the module docstring already claims and
which a second copy for contracts would destroy.

**Segregation of duties.** The excluded pair is the subject's requester and buyer: `pr.requested_by`
and `rfq.buyer_id` for an award, `call_off.requested_by` and `call_off.created_by` for a release,
`amendment.created_by` for a ceiling raise. Not `contract.owner_id`: the owner is the person
accountable for the agreement, usually the procurement manager who is supposed to approve releases, so
excluding the owner would make a contract unapprovable whenever the owner holds the approver role. If
the owner raised the release, they are excluded as its requester, which is the rule that matters.

**Award-only branches refuse.** Split award, offer selection and `finalize_award` return
`APPROVAL_NOT_AN_AWARD` when the subject is not an award. A release has no split, and saying so is
better than a stack trace.

**The subject also scopes `pending_steps`.** It filters `Approval.rfq_id == approval.rfq_id`, which
for a standalone call-off approval compiles to `IS NULL` and matches every standalone call-off
approval in the tenant: it can mark another contract's queued step pending and return a next step
instead of completing. Scoping by the subject is the same fix as the gate, in the same function.

**Call-offs go through the chain by default.** An earlier draft let an in-ceiling release skip
approval, on the reasoning that the agreement had been approved once. The Egyptian market default, and
Mo's answer, is the opposite: a release is a commitment. The buyer who can draw on an agreement with
no approval at all is the first control a CFO asks about. It stays configurable
(`contract_calloff_requires_approval`, default on, plus an auto-approve threshold that defaults to
zero) because a group buying consumables at volume will want a release limit.

**Amendments that commit exposure carry their own approval.** A ceiling raise, a period extension or a
scope change is a commitment, so `approval.amendment_id` is written and the chain runs on the
increase. Without this, `contract:amend` is the permission to raise your own ceiling: the owner drafts
the raise and the owner approves it. `terms` and `termination` amendments carry no approval, because
they document or reduce exposure.

### 8. The three-way match gains a third price, and a missing snapshot is a defect

**Decision.** PO lines from a call-off snapshot `agreed_unit_price`. Matching compares the invoice
against the order and against the agreed price, with a separate issue code
`CONTRACT_PRICE_VARIANCE`. A contract PO line with no snapshot blocks invoice approval with
`CONTRACT_SNAPSHOT_MISSING`.

**Why.** A PO raised above the agreed price matches its own invoice perfectly. The gap that matters is
between the agreement and the order, and nothing looks there today. Comparing against the snapshot
rather than joining to the contract keeps the check cheap and, more importantly, stable: an amendment
after the order was placed must not retroactively change what was agreed on the day.

**Why a defect and not a pass.** The sanctions-clear finding in the same review is the precedent: a
check that cannot see its input and reports success is worse than no check, because it manufactures
assurance.

### 9. Activation requires a document hash, and the hash is in the audit chain

**Decision.** A contract cannot reach `active` without `document_hash`, and the hash is written into
the `contract.activated` audit payload.

**Why.** The audit chain proves internal consistency of rows. Without the document hash, a contract row
could be edited and re-chained by anyone with database access and the paper it claims to represent
would be unrelated. With it, the file and the row have to agree. Same reasoning as
`audit_package.manifest_hash`, applied to the document that starts the flow.

**Limit.** A hash proves the file is the one that was hashed. It does not prove who signed it, which is
why the human act and `signature_reference` are separate.

### 10. An active contract is amended, never edited

**Decision.** Amendments are append-only rows with their own document, effective date and, when they
commit exposure, approval. The header holds current values.

**Why.** `DECISIONS.md` 21 established this for negotiation policies. A contract is a stronger case,
because it is the document an auditor asks for.

**Rejected: full temporal (SCD-2) history on the contract row.** It doubles every read for a history
the amendments and the audit chain already provide, and makes the common query awkward.

### 11. The migration relaxes two NOT NULL columns, adds the CHECK, and backfills one key

**Decision.** Additive, with two exceptions that are stated: the two NOT NULL relaxations, and the
`price_history.item_key_norm` backfill. `downgrade()` refuses when a contract order exists.

**Why the CHECK is there now.** The first revision rejected a CHECK constraint on the grounds that
adding one means recreating the table in batch mode on SQLite. That was wrong: this migration already
calls `batch_alter_table` on `purchase_order` and `approval` for the NOT NULL relaxation, so
`batch.create_check_constraint` costs nothing. The invariant "an order and an approval come from an
RFQ or from a call-off, never from neither" is now enforced by the database, not only by a service
function and a promise.

**Why the backfill.** `price_history.item_key_norm` is the comparison key, and without a backfill every
existing observation is invisible to a contract price check. It is the one place where writing history
is the safer choice: the column is derived, deterministic, and the raw `item_key` is untouched.

### 12. Behind a feature flag

**Decision.** `CONTRACTS_ENABLED` plus a `contracts` entry in `features.FEATURES`, router included
conditionally, as accounting does.

**Why.** A pilot tenant that does not run contracts must not see an empty Contracts item, and FastAPI
derives its OpenAPI schema from the routes it actually has.

### 13. The contract ceiling is net of VAT, and the screen says so

**Decision.** `contract.value` is net of tax. Every remaining-value figure in the UI states "net"
beside the number.

**Why.** Egyptian contracts are quoted net and VAT is applied on the invoice, so a net ceiling cannot
have VAT silently consume remaining value. The second half matters as much: a figure whose basis is
unstated is a figure a CFO has to guess about, and the review that started this work was largely about
numbers that did not survive one question.

### 14. A failed price match is a decision for the buyer, never a silent "off contract"

**Decision.** Resolution has three outcomes (`item_exact`, `category`, `none`). On `none`, the buyer is
shown the live agreements for that supplier and the nearest lines by name, and either picks a line or
marks the purchase off contract with a reason. Nothing is inferred.

**Why.** The failure mode that would kill adoption is a buyer told "off contract" while looking at a
contract that plainly covers the item. That buyer stops using the module and the coverage number
becomes fiction. A picker costs one interaction and turns a matching weakness into a visible,
auditable human decision.

**Rejected: fuzzy auto-match above a similarity threshold.** It applies a price to an item the
contract does not name, silently, with a confidence nobody sees. Same shape as the hardcoded savings
percentage.

### 15. The price key is normalised on both sides, and stored

**Decision.** `normalise_item_key` lives in `services/numbers.py` beside `normalize_uom`, and it
truncates the raw string to 120 characters, maps Arabic-Indic and Persian numerals to ASCII through
`normalize_digits`, casefolds, collapses non-word runs, splits digit runs from letter runs, and trims.
It is applied when a key is written, and stored as `item_key_norm` on `price_history`, `contract_line`
and `price_agreement_line`. Comparisons join on it.

**Why.** The first revision assumed a normalised contract key would meet `price_history.item_key` in
the middle. The exact reason, third attempt and the one that survives a probe: for a description of
120 characters or fewer both orders compute from the identical string and always agree, punctuation
or not. They disagree only when the raw description is longer than 120 and normalising its first 120
characters collapses it below 120, which pulls characters from beyond the cut under one order and not
the other. A doubled space shortens the text, so it can only matter past the cap; a unit written
against the number lengthens it, so it makes agreement more likely. Measured: a 178-character
comma-separated specification did not match before this change and does now; a 125-character
description and its 120-character prefix already agreed. Truncating first removes the disagreeing
case. The comparison returning empty reads as "no samples" rather than as an error, which is why the
failure would have been invisible.

**Why stored rather than computed.** A normalised expression on both sides would need an expression
index and the same function in two places. A stored column is comparable, indexable, and backfillable
in one pass. The cost is that two writers must agree, which is what the shared test asserts.

**Why the numerals are not optional.** The default locale is `ar` and every other parse path in the
product already accepts Arabic-Indic digits, so a normaliser that skips `normalize_digits` makes
`حديد ١٢ مم` and `حديد 12 مم` different keys. That is the same silent no-samples failure as the
punctuation case, arriving through the one rule this design did not inherit from `numbers.py`, and
fixing it later means re-backfilling every stored key. The function goes in `numbers.py` rather than a
new module for the same reason: it is the same kind of function, and the next normaliser should not
have to rediscover the rule.

**Why the order matters.** `price_history.item_key` is truncated to 120 raw characters when it is
written, so normalising a longer string on the contract side computes from a different prefix and the
two disagree for exactly the long descriptions the feature is for. Both sides truncate first.

**The cap is a matching rule now, so it is handled as one, in three places.** Two specifications
identical to character 120 and different after it produce the same key.
`item_key_capped` records that a key is a truncation, and such a key never produces `item_exact`.
`raw_key_digest` joins the tier unique constraint so two such lines can both exist, and it is
**empty unless the key is capped**: an unconditional digest would also let `Rebar 12mm B420D` and
`rebar, 12 mm b420d` be stored twice on one rate card, which is the duplicate the normaliser exists
to refuse, and it would be expensive to tighten later once the duplicates are in. And the cap is
computed on the **incoming** description, not only read off the candidate, because a requisition line
stores no key and no flag: without that, a long description whose first 120 characters match a short
agreement line resolves as exact from a truncated input.
`price_history` carries no capped flag at all: its key is already truncated when written, so the flag
could never be true for history and would claim a capability it does not have.

**Every writer, not just the extraction path.** `services/extraction.py` writes the key from a
supplier reply; `services/seed.py:_make_price_history` writes the demo tenant's. Missing the second
means every contract price comparison on the demo data shows nothing, in front of the person who
asked for the feature. `benchmark_price` keeps the raw key and is compared by exact equality: it is
a market series, not a contract price, and this design does not claim otherwise.

**What the build must prove, and does not yet.** A test that the migration's normaliser and the
service's agree, a digits test, and a test that a capped key is never reported as `item_exact`. None
exists in this branch: they are requirements on the build, not facts about the head. The digits test
is specified narrowly on purpose: a single Arabic pair passes while the Persian range diverges, so it
compares the two translation tables over all twenty code points of both ranges, or pushes every
character of both scripts through both normalisers.

**Rejected: normalising only on read.** It leaves the history raw and makes every query carry the
function, and the truncation rule has to be re-derived at each site.

### 16. Unit conversion must be plausible, not merely present

**Decision.** Resolution uses `numbers.unit_factor`, then refuses a factor of exactly 1 between two
different units unless `unit_conversion` says so explicitly for that pair. Refusal is
`UOM_NOT_CONVERTIBLE` and the buyer sees both units side by side.

**Why.** The first revision assumed the factor table was real. `numbers.unit_factor` reads a hardcoded
`UNIT_TABLE` in which `pcs`, `box`, `set`, `bag`, `roll` and `drum` are all 1, and `unit_conversion`,
the table that looks like the factor of record, is seeded by bootstrap and read by nothing. So `drum`
against `pcs` returns 1.0 rather than `None`, and the comparison runs one to one with no flag. Mass is
the one dimension with real factors, which is why the ton and kilogram example looked safe and the box
and drum case would have shipped.

**Consequence.** This design is the first thing that reads `unit_conversion`, which makes it the factor
of record for any pair the hardcoded table cannot tell apart.

## Consequences

**What gets easier.** Off-contract spend becomes a number instead of an opinion. A negotiated price
survives the RFQ that produced it. The approval chain stops being the only control on price, and the
place where a buyer could raise an order above the agreed price now has a name against the decision.

**What gets harder.** Orders are no longer uniformly RFQ-derived, and fifteen call sites have to
handle both shapes, three of which are crashes today. The list is section 1 of the design. `purchase_order` and `approval` lose a NOT NULL
that other code quietly relied on. Two date conventions coexist. Every contract read is an aggregate
over a ledger. The price key needs a normalised column, and the unit factor needs a plausibility rule,
because the two tables that looked authoritative are not.

**What this makes possible next.** The catalogue (an item can point at a price agreement line), the
reverse auction (a call-off is the natural place to compete a release against an existing agreement),
and supplier scorecards (a contracted line has a promised date to measure against).

## Risks

| risk | how it shows up | mitigation |
|---|---|---|
| A contract receipt consumes no budget | the guards at `receiving.py:240/379/470` and `invoicing.py:285` return early when there is no RFQ | the call-off path resolves the requisition from `call_off.pr_id`; a test asserts a contract receipt writes a budget ledger row |
| A call-off approval enforces nothing | `decide()` raised `NoResultFound` before the fix, and it is the only gate | decision 7: one subject resolver, one `authority()`; a test asserts a call-off approval refuses a self-approval and an over-limit approver |
| Segregation of duties silently stops firing on cancellation | `po_cancel.py:145` passed `None` into `authority()`, so the excluded set was empty | the same resolver is used for cancellation; a test asserts the buyer who raised a call-off cannot cancel its order |
| The owner raises and approves their own ceiling | `contract:amend` with no chain | decision 7: a value, period or scope amendment carries an approval and the raiser cannot approve it |
| A release is written twice | a retried issue, an at-least-once queue | `_existing` guard plus `uq_contract_ledger_movement` |
| Two approved call-offs exhaust the ceiling between them | both pass the advisory check, both issue | the authoritative check is inside `lock_for_update(contract)` at issue; the second fails with the shortfall named |
| Price comparison silently finds nothing | raw against normalised keys, or a key over 120 characters | `item_key_norm` on both sides, backfilled, with a shared test |
| A unit comparison runs one to one | `drum` against `pcs` returns 1.0 | the plausibility rule, and `unit_conversion` as the override |
| A capped key prices the wrong item | two specifications identical to 120 characters, one applied to the other as an exact match | `item_key_capped` sends every capped match to the picker, and `raw_key_digest` lets both lines exist so the resolver reports ambiguity instead of picking |
| A correction loses its trail | a release, an unrelease and an unrelated call-off | `supersedes_call_off_id` on the successor and the successor's code in the unrelease reason |
| The rail shows a competition that never happened | `p2p` writes `rfq_sent` and `offers_received` from the RFQ it does not have | `derive_stage` and `record_stage` corrected, and the frontend renders `stages()` per order |
| A call-off approval completes the wrong chain | `pending_steps` filters `rfq_id IS NULL` and matches every standalone call-off approval in the tenant | scope `pending_steps` by the subject; a test with two open call-offs on different contracts |
| The demo shows no contract prices | `seed.py` writes `price_history` without `item_key_norm` | named as a writer in decision 15, and a test asserts a seeded row is resolvable |
| The migration collides with another branch | two heads, alembic refuses to upgrade | `test_migrations_graph.py` names the collision; this revision is 0040 and parents on `0039_sanctions_not_configured` |

## Known costs, recorded rather than fixed

**Alert idempotency exists twice.** The unique key on `contract_alert_log` is database-enforced on
PostgreSQL and ignored on SQLite, because `NULLS NOT DISTINCT` is not a SQLite feature, so the
service also checks for an existing row and the suite proves only the service half. That is the
criticism this ADR makes of a stored balance beside a ledger, applied to itself: one rule, two
implementations, and the one production relies on is the one the suite cannot reach. It is kept
because the alternative is no constraint on PostgreSQL, which is worse. The `rls` job is the only
place the database half can be exercised.

**The normaliser exists twice.** The migration inlines its own copy so a later service change cannot
alter what a historical backfill meant, and the service owns the canonical one. Two copies of a
matching rule is the same hazard in a different place; the shared test is the only thing holding them
together, which is why it is a build requirement rather than a nicety.

## Where this design is uncertain

1. **`release` at order issue rather than at receipt.** It is the SAP model and it is simpler, but a
   procurement head who thinks in "consumed" rather than "committed" will read remaining value as more
   pessimistic than they expect. If that reaction is strong, the answer is a second figure on the
   screen, not a second ledger kind.
2. **No reservation for a pending call-off.** The buyer can be approved and then lose the race at
   issue. I chose that over a hold lifecycle. If a client hits it in practice, the fix is a `hold`
   kind and an expiry sweep, not a redesign.
3. **Item-level matching through a normalised description.** Decision 15 makes the two sides
   comparable and decision 14 makes the misses visible, but a key built from a description is not an
   item master. This design does not require one and is bounded by the absence of one.
4. **The auto-approve threshold for call-offs.** Default 0, so nothing skips the chain. A real number
   is a per-tenant business decision.
5. **`terms` as unnormalised JSON.** Right for now, because nothing consumes it. The first feature that
   needs a penalty or a warranty term to be computable will have to migrate it.

## What was verified, and what was not

**The suite, on this branch, Python 3.11.18 via uv, SQLite shape, `-m "not rls_shape"` as CI's SQLite
job runs it: 1549 passed, 16 skipped, 15 deselected, no failures.** That includes
`tests/test_migrations_graph.py` (one head) and `tests/test_migrations_match_models.py` (`alembic
check` reports no drift). `ruff check app tests` passes. No existing test fails because
`purchase_order.rfq_id` and `approval.rfq_id` became nullable: three call sites already guard with
`if not po.rfq_id`, so nothing crashes and nothing asserts the old shape. The change is safe at the
type level and dangerous at the behaviour level, which is what the build has to fix.

Verified directly against SQLite: `alembic upgrade head` applies all revisions; `downgrade 0038` then
`upgrade head` round-trips; `alembic check` reports no drift; the new CHECK constraints refuse an order
with neither an RFQ nor a call-off and a zero-amount ledger row; `uq_purchase_order_call_off` refuses a
second order for one call-off; `uq_contract_ledger_movement` refuses a duplicate release and still
accepts the matching unrelease; the normaliser maps `Rebar 12mm B420D` and `rebar  12 MM b420d` to the
same key and caps at 120 characters.

**Not verified:** anything on PostgreSQL, which is where the RLS policies, the grants, the
append-only revokes and `NULLS NOT DISTINCT` actually take effect, and the `rls_shape` tests that
prove them. Those need the `postgres-suite` job. And every line of service code in the design
document, which does not exist yet.

The migration must not be merged on its own. `alembic check` and
`tests/test_migrations_match_models.py` compare models against the migration, and the ORM classes are
in a new module (`app/db/models/contracts.py`) registered through `app/db/models/__init__.py`,
precisely so the two land in one commit.
