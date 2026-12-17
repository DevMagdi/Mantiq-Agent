# ADR-0143: Contract management and price agreements

**Status:** proposed. Design accepted for build; no service code exists yet.
**Date:** 17 December 2026.
**Context document:** `docs/design/contracts-and-price-agreements.md`.
**Schema:** migration `0039_contracts`.

## Context

The product buys well and remembers badly. A requisition, an RFQ, a comparison, an award, an order,
a receipt, an invoice and a posting are each a document with a hash, and the chain from need to
ledger is real. What is missing is the thing that comes before the first requisition: the agreement
with the supplier that says what we pay, for how long, and up to how much.

Without it, every purchase is a fresh competition. That is a cost problem (the negotiated price is
forgotten the moment the offer expires), an adoption problem (a buyer will not re-run an RFQ for a
consumable they buy every month, so they buy it outside the system and the system's coverage figure
becomes a fiction), and a governance problem (a purchase order can be raised at any price, and the
three-way match will confirm it happily, because the match compares the invoice with the order and
never with what was agreed).

This ADR records the decisions that shape the build, the alternatives that were rejected, and the
places where the design is a judgement call rather than a conclusion.

## Decisions

### 1. A contract and a price agreement are different objects

**Decision.** Two entities. `contract` holds parties, period, ceiling and terms. `price_agreement`
holds what an item costs from a supplier over a window, and may reference a contract or stand alone.

**Why.** They are renewed on different rhythms, approved by different people and audited for
different things. A rate card outlives the contract that introduced it. A services contract has no
item prices at all. Merging them forces one of two bad shapes: duplicate the rate card for every
contract, or create a contract row per item.

**Rejected: one `contract` table with a `kind` discriminator.** It reads simpler and fails on the
second requirement: a supplier's price list with no agreement behind it has no period, no ceiling and
no approver, so half the columns become nullable and every query has to know which kind it is
looking at.

**Rejected: a join table between contract and price agreement.** It allows the same fact (which
contract a price belongs to) to be expressed two ways, and every read would have to handle both. One
nullable `contract_id` is one resolution path.

**Trade-off.** A price agreement that belongs to several contracts is not expressible. In practice a
supplier's rates are per supplier, not per contract, so the standalone form covers it; if a real case
appears, the answer is to widen the agreement rather than to add the join table.

### 2. A call-off is a document, not an RFQ with one offer

**Decision.** `contract_call_off` is its own entity. `purchase_order.rfq_id` and `approval.rfq_id`
become nullable, and a contract order carries `contract_id` and `call_off_id` instead.

**Why.** The alternative is to fabricate an internal RFQ with one offer for every call-off. That
would put fake competitions on the RFQ board, in the comparison screen and in any savings figure, and
an auditor reading the trail would be reading a fiction. The schema is the audit evidence; inventing
documents to satisfy a NOT NULL constraint is the kind of shortcut this codebase has been removing
all year (see migrations 0035 and 0037, and the `award_approval_id` story in `DECISIONS.md` 139).

**Cost, stated honestly.** This is the most invasive decision here. It relaxes two NOT NULL columns
on two of the busiest tables, and it touches code that assumes an order has an RFQ. Five call sites
were identified and are listed in the design (section 5); three of them already guard with
`if not po.rfq_id`, which means the guard was written defensively and now becomes a behaviour that
silently skips budget consumption for a contract receipt. That is the specific bug this decision will
produce if the service work is done carelessly.

**Rejected: a separate `contract_order` document that never becomes a purchase order.** It would
break everything downstream: receipts, invoices, matching, postings and the audit package are all
keyed on `po_id`. A parallel order type would duplicate the entire post-award half of the product.

**Rejected: keep `rfq_id` NOT NULL and give call-off orders a synthetic RFQ marked internal.** Same
fiction as above, plus a second hidden state that every report has to exclude.

### 3. The ceiling is enforced from an append-only ledger, not a stored balance

**Decision.** `contract_ledger` with `release`, `unrelease` and `adjust`. Remaining value is the sum.

**Why.** `budget.py` already does exactly this and for a stated reason: a stored balance and the rows
that justify it drift, and the drift is found by someone else. Two mechanisms for the same idea in
one product is how a team learns to trust neither.

**Rejected: a `released_value` column on the contract.** Fast, and wrong the first time a release is
reversed or a transaction is retried.

**Trade-off.** Every compliance read is an aggregate. With an index on `(contract_id, created_at)`
and a realistic volume (a large contract has hundreds of releases, not millions) this is cheap. If it
ever is not, the answer is a materialised summary written by the same service that writes the ledger,
not a column edited by hand.

**Semantics chosen deliberately.** `release` happens when the money is committed (the order is
issued), not when goods arrive. SAP calls this the released value against a contract target, and it
is the right model because a contract is exhausted by being drawn on, not by being delivered. What is
open against the order is the order's own state, which the PO already tracks. An earlier draft
carried both a `commit` and a `consume` kind and needed a release-on-consume rule to avoid double
counting; that is a design that produces a bug once a year in a place nobody looks.

### 4. Contract dates are `Date`, not `UTCDateTime`

**Decision.** `start_date` and `end_date` are calendar dates. Every other period in this schema
(`budget.period_start`, `rfq.deadline`) is a timestamp.

**Why.** A contract runs to a day. With a timestamp, `2027-03-31T00:00Z` is already 1 April in Cairo,
and a call-off placed on the last afternoon of the contract is refused a day early, or accepted a day
late, depending on which side of the boundary the code compares. The tenant's timezone is
`Africa/Cairo` and the documents print dates, so the calendar date is the fact, not a rendering of
one.

**Cost.** Two date conventions in one schema, and a reader has to know which is which. The column
names (`start_date`, `end_date`) carry it, and the migration docstring says it once.

### 5. Price variance is a policy on the contract, defaulting to a named human decision

**Decision.** Tolerance from the contract, then the tenant setting, then 0.5 percent. Beyond
tolerance, `price_variance_policy` is `block`, `warn` or `approve`, defaulting to `approve`.

**Why.** Three buyers will answer this three ways and all three are defensible. A fixed-price
agreement should block. A commodity line should warn. The general case should stop and ask a named
person, because the failure this feature exists to prevent is a price quietly drifting away from what
was agreed, and both `block` and `warn` fail at that in opposite directions: one stops a legitimate
purchase, the other records a number nobody reads.

**Rejected: a single global setting.** It forces a category decision to be made per installation
rather than per agreement, and the first client with both a fixed-price steel contract and a
commodity resin contract breaks it.

**Trade-off.** A default of `approve` means a demo can hit a stop. The mitigation is that the
decision screen is one click and the refusal names the two prices and the person who can clear it.

### 6. The alert job proposes and never renews

**Decision.** `procureai.contract_alerts` runs daily, writes a `contract_alert_log` row per alert, and
notifies. `renewal_mode = "auto_renew"` changes the message, not the contract.

**Why.** Extending an agreement is a commitment. `policy_engine.py` already refuses the agent every
verb that commits (`accept`, `sign`, `pay`), and an auto-renewing contract would be the largest
commitment in the product, made by a cron job, at 6am, unseen. The product's whole position is that
the machine prepares and a human decides.

**Idempotency is a unique constraint, not a timestamp.** `UNIQUE (tenant_id, contract_id, kind,
threshold)`. A `last_run` column is the thing that is missing when a worker restarts, and three
copies of "expires in 60 days" is how a buyer learns to ignore the alert that matters.

### 7. Contract compliance is a precondition on the existing approval chain, not a new chain

**Decision.** `request_approval` gains a contract path and writes `contract_id` / `call_off_id`; the
banding, limits, delegation, segregation and SLA logic are untouched.

**Why.** The money was approved once, when the agreement was signed and its value committed. A
call-off approval is about the release, not about the agreement, and giving contracts their own
approval machinery would duplicate `approval.py` and let the two drift.

**Call-offs are in the chain by default.** An earlier draft let an in-ceiling release skip approval
on the reasoning that the agreement had been approved once. The Egyptian market default, and Mo's
answer, is the opposite: a release is a commitment and goes through the delegation of authority. The
buyer who can draw on an agreement with no approval at all is the first control a CFO asks about.
It stays configurable (`tenant.settings["contract_calloff_requires_approval"]`, default on, plus an
auto-approve threshold that defaults to zero), because a group buying consumables at volume will want
a release limit, but the shipped default is the controlled one.

**What must not drift.** `approval.authority` reads `rfq.buyer_id` and `requisition.requested_by` to
enforce segregation of duties. On a call-off it must read the call-off's own `requested_by` and
`created_by`. Not the contract owner: `owner_id` is the person accountable for the agreement, which
in most groups is the procurement manager who is supposed to approve releases, so excluding the owner
would make a contract unapprovable whenever the owner holds the approver role. The excluded pair is
the person who asked for the release and the buyer who raised it, which is the pair the award path
already excludes. Get this wrong and a buyer approves their own release, which is the control the
review found working.

### 8. The three-way match gains a third price, and a missing snapshot is a defect

**Decision.** PO lines from a call-off snapshot `agreed_unit_price`. Matching compares the invoice
against the order and against the agreed price, with a separate issue code
`CONTRACT_PRICE_VARIANCE`. A contract PO line with no snapshot blocks invoice approval with
`CONTRACT_SNAPSHOT_MISSING`.

**Why.** A PO raised above the agreed price matches its own invoice perfectly. The gap that matters
is between the agreement and the order, and nothing in the product looks there today. Comparing
against the agreed price at match time, rather than joining to the contract, keeps the check cheap
and, more importantly, keeps it stable: an amendment after the order was placed must not retroactively
change what was agreed on the day.

**Why a defect and not a pass.** The sanctions-clear finding in the same review is the precedent: a
check that cannot see its input and reports success is worse than no check, because it manufactures
assurance.

### 9. Activation requires a document hash, and the hash is in the audit chain

**Decision.** A contract cannot reach `active` without `document_hash`, and the hash is written into
the `contract.activated` audit payload.

**Why.** The audit chain proves internal consistency of rows. Without the document hash, a contract
row could be edited and re-chained by anyone with database access, and the paper it claims to
represent would be unrelated. With it, the file and the row have to agree, and `verify_chain` plus a
hash comparison on the document is a check a DBA cannot quietly defeat. This is the same reasoning as
`audit_package.manifest_hash`, applied to the document that starts the whole flow.

**Limit, stated.** A hash proves the file is the one that was hashed. It does not prove who signed
it. That is why the human act and `signature_reference` are separate columns.

### 10. An active contract is amended, never edited

**Decision.** Amendments are append-only rows with their own document, effective date and approval.
The header holds current values.

**Why.** `DECISIONS.md` 21 already established this for negotiation policies: versioned, never
mutated. A contract is a stronger case than a negotiation policy, because it is the document an
auditor asks for.

**Rejected: full temporal (SCD-2) history on the contract row.** It doubles every read for a history
that the amendments and the audit chain already provide, and it makes the common query ("what is the
ceiling today") the awkward one.

**Trade-off.** Reconstructing the contract as it stood on a given date means folding amendments from
the beginning. That is a compliance report, not a screen, and it is bounded work.

### 11. The migration relaxes two NOT NULL columns and backfills nothing

**Decision.** Additive, no data change, and `downgrade()` refuses when a contract order exists.

**Why.** There is no historical contract data in this database, and fabricating any would be creating
legal records with no paper. The downgrade refusal is the same principle: a rollback that silently
deletes the only record of what an order was bought under is worse than one that stops and says so.

**The invariant that is not a CHECK constraint.** "An order comes from an RFQ or a call-off, never
from neither" lives in the service layer. A CHECK on an existing table means recreating it in batch
mode on SQLite, which is the dev and test backend, and no existing table here carries a CHECK. The
new tables do carry theirs, because `create_table` writes them for free. The asymmetry is deliberate
and is the kind of thing a future reader will otherwise "fix" by adding the constraint and breaking
the SQLite suite.

### 12. Behind a feature flag

**Decision.** `CONTRACTS_ENABLED` plus a `contracts` entry in `features.FEATURES`, router included
conditionally, exactly as accounting does.

**Why.** A pilot tenant that does not run contracts must not see an empty Contracts item in the
sidebar, and FastAPI derives its OpenAPI schema from the routes it actually has. A module that is
present and empty reads as a broken product, which is a worse first impression than an absent one.

### 13. The contract ceiling is net of VAT, and the screen says so

**Decision.** `contract.value` is net of tax. Every remaining-value figure in the UI states "net"
beside the number.

**Why.** Egyptian contracts are quoted net and VAT is applied on the invoice, so a net ceiling means
VAT cannot silently consume remaining value. The second half of the decision matters as much as the
first: a figure whose basis is unstated is a figure a CFO has to guess about, and the review that
started this work was largely about numbers that did not survive one question.

**Rejected: gross ceiling.** It would make remaining value depend on the tenant's VAT rate and on
whether a given line is standard-rated, which is a tax calculation inside a procurement control.

### 14. A failed price match is a decision for the buyer, never a silent "off contract"

**Decision.** Resolution has three outcomes (`item_exact`, `category`, `none`). On `none`, the system
shows the live agreements for that supplier and the nearest lines by name, and the buyer either picks
a line or marks the purchase off contract with a reason. Nothing is inferred.

**Why.** The failure mode that would kill adoption is a buyer told "off contract" while looking at a
contract that plainly covers the item. That buyer stops using the module and buys outside the system,
and the coverage number becomes fiction. A picker costs one interaction and turns a matching weakness
into a visible, auditable human decision.

**Rejected: fuzzy auto-match above a similarity threshold.** It would apply a price to an item the
contract does not name, silently, with a confidence nobody sees. That is the same shape as the
hardcoded savings percentage.

**Consequence.** Coverage becomes a statement about decisions rather than about string similarity, and
the selection is audited with the candidate list. The honest cost is one extra click on the minority
of lines that do not match.

## Consequences

**What gets easier.** Off-contract spend becomes a number instead of an opinion. A negotiated price
survives the RFQ that produced it. The approval chain stops being the only control on price, and the
one place where a buyer could raise an order above the agreed price now has a name attached to the
decision.

**What gets harder.** Orders are no longer uniformly RFQ-derived, and five call sites have to handle
both shapes. `purchase_order` and `approval` lose a NOT NULL that other code was quietly relying on.
Two date conventions coexist. Every contract read is an aggregate over a ledger.

**What this makes possible next.** The catalogue (an item can point at a price agreement line), the
reverse auction (a call-off is the natural place to allow "we have an agreement, but compete this
release anyway"), and supplier scorecards (a contracted line has a promised date to measure against).

## Risks

| risk | how it shows up | mitigation |
|---|---|---|
| A contract receipt consumes no budget | the guards at `receiving.py:240/379/470` return early when there is no RFQ | the call-off path resolves the requisition from `call_off.pr_id`; a test asserts a contract receipt writes a budget ledger row |
| Segregation of duties silently stops firing | `authority` resolves a null `rfq` to no requester and no buyer | a test asserts a call-off raised by a buyer cannot be approved by that buyer |
| Price resolution picks between two live agreements | two agreements on one item produce two prices | `PRICE_AGREEMENT_AMBIGUOUS` refuses and returns both |
| A ceiling is exhausted by an FX move, not by overspending | releases are converted at the day's rate | the rate is stored on every ledger row, so the reason is visible rather than mysterious |
| The migration collides with the other branches | two heads, alembic refuses to upgrade, the suite errors before asserting | re-parent the later revision; `test_migrations_graph.py` names the collision |
| The demo shows an empty module | feature flag off, or no seed data | the flag defaults off and the seed is a separate, named commit |

## Where this design is uncertain

These are judgement calls, not conclusions, and a reader should be able to disagree with each. Three
of the five from the first draft were settled by Mo on 17 December and are now decisions 13 and 14 and
the revision to decision 7.

1. **`release` at order issue rather than at receipt.** It is the SAP model and it is simpler, but a
   procurement head who thinks in "consumed" rather than "committed" will read remaining value as
   more pessimistic than they expect. If that reaction is strong, the answer is a second figure on the
   screen, not a second ledger kind. Still open.
2. **Item-level price matching through `item_key`.** The key is a truncated description today
   (`extraction.py:646`), so exact matching will miss. Decision 14 makes the misses visible and
   recoverable rather than silent, which is the best available answer without an item master. The
   underlying limitation stands: this design does not require an item master but it is bounded by the
   absence of one.
3. **The auto-approve threshold for call-offs.** Default 0, so nothing skips the chain. A real number
   is a business decision per tenant, and shipping 0 is the conservative reading.
4. **`terms` as unnormalised JSON.** Right for now, because nothing consumes it. The first feature that
   needs a penalty or a warranty term to be computable will have to migrate it, and that migration
   will be easier than maintaining fifteen mostly-empty columns for two years.

## What was verified, and what was not

**The suite, on this branch, Python 3.11.18 via uv, SQLite shape, `-m "not rls_shape"` as CI's SQLite
job runs it: 1549 passed, 16 skipped, 15 deselected, no failures.** That includes
`tests/test_migrations_graph.py` (one head) and `tests/test_migrations_match_models.py` (`alembic
check` reports no drift). No existing test fails because `purchase_order.rfq_id` and
`approval.rfq_id` became nullable: the three call sites that read them already guard with
`if not po.rfq_id`, which is why the change is safe at the type level and dangerous at the behaviour
level, and that is exactly what the build has to fix.

Also verified directly: `alembic upgrade head` applies all 39 revisions; `downgrade 0038` then
`upgrade head` round-trips; `ck_contract_period` rejects an inverted period; the new columns exist and
both `rfq_id` columns are nullable; all nine tables register on `Base.metadata` (83 models).

**Not verified:** anything on PostgreSQL, which is where the RLS policies, the grants and the
append-only revokes actually take effect, and the `rls_shape` tests that prove them. Those need the
`postgres-suite` job. And every line of service code in the design document, which does not exist yet.

The migration must not be merged on its own. `alembic check` and
`tests/test_migrations_match_models.py` compare models against the migration, and the ORM classes
here are in a new module (`app/db/models/contracts.py`) registered through
`app/db/models/__init__.py`, precisely so that the two can land together in one commit.
