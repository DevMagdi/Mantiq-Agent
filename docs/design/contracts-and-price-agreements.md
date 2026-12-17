# Contracts and price agreements

**Status:** design. Migration `0039_contracts` is written and verified; no service, API or screen code
exists yet. Read `docs/design/ADR-0143-contract-management.md` for the decisions and the alternatives
that were rejected, and `docs/DECISIONS.md` entries 143 to 152 for the one-line register.

**What is in the tree:** `backend/app/db/models/contracts.py`, migration
`backend/migrations/versions/0039_contracts.py`, and six nullable columns on three existing tables.
`alembic upgrade head`, `downgrade 0038` and `upgrade head` again were run against SQLite, and
`alembic check` reports no drift. Nothing was run against PostgreSQL, so the row-level-security half
of the migration is unexecuted.

---

## 1. What the system does today

The purchase flow is: requisition, RFQ, offers, comparison, approval chain, award, purchase order,
receipt, invoice, three-way match, journal entry, audit package. Every step is grounded in a document
and the documents are hash-chained.

The gap is not a missing field on that flow. It is a missing object in front of it. Today:

* `purchase_order.rfq_id` is NOT NULL and `create_po_for_offer` builds an order only from an `Offer`
  with `OfferLine` rows (`services/po.py:30`). There is no way to place an order without a
  competition, so a price that was agreed in March has to be re-competed in June to be ordered.
* `approval.rfq_id` is NOT NULL and `request_approval` takes an `RFQ` (`services/approval.py:310`).
  The approval chain measures an award, not an agreement.
* The only record of a negotiated price is `price_history`, written from an offer
  (`services/extraction.py:646`, keyed on the first RFQ line's description, truncated to 120
  characters) and `benchmark_price`. Neither is a commitment: neither says "this supplier charges
  this until that date".
* Nothing expires, nothing renews, and nothing tells anyone that a supplier's rates went stale three
  months ago.

So a procurement head opening this system sees every purchase as a one-off event. That is the
complaint in the review, and it is correct.

## 2. Two objects, not one

| | `Contract` | `PriceAgreement` |
|---|---|---|
| Answers | who we buy from, for how long, up to how much, on what terms | what one item costs from one supplier, from when to when |
| Has a ceiling | yes, value, and optionally per line quantity | no |
| Has call-offs | yes (framework, blanket) | no |
| Can exist alone | yes | yes (a rate card with no agreement behind it) |
| Renewed | annually, by a new contract row | on the supplier's own cadence, often more often |
| Approved by | the approval chain that commits the money | the contract that carries it, or the category owner |

They are separate tables because they are separate commitments with separate expiry dates, and
because forcing them together produces two bad shapes: a rate card that must be re-created for every
contract that references it, or a contract row per item.

The link is one nullable column, `price_agreement.contract_id`. A price agreement under a contract
inherits its supplier and its period bounds; a standalone one carries its own. A join table was
rejected: it would let the same fact be expressed two ways, and every read would then have to handle
both.

## 3. Lifecycle

```
draft ──▶ in_review ──▶ active ──┬──▶ expiring ──▶ expired
                       │         │
                       │         └──▶ terminated
                       └──▶ superseded            (a renewal replaced it)

price agreement:  draft ──▶ active ──▶ expired | terminated | superseded
call-off:         draft ──▶ [pending_approval] ──▶ approved ──▶ ordered
                                                          └──▶ cancelled
```

Three rules that are not negotiable in the model:

1. **`signed` is not a status.** The product does not sign, and `policy_engine.py` already refuses
   `sign_contract` as an intent (`FORBIDDEN_INTENTS`). A contract becomes `active` when a named human
   records the activation and the hash of the signed document. There is no agent path to `active`.
2. **An active contract is not edited.** A change is an amendment row with its own document, its own
   effective date and its own approval. The header holds current values; the history is the
   amendments plus the audit chain. This is the same rule the negotiation policy already follows
   (DECISIONS 21: versioned, never mutated).
3. **A renewal is a new contract.** `renewed_from_id` points back. The old row keeps the end date it
   had, because an expired contract that quietly grew a new end date destroys the two things the
   spend report and the audit package read: what was agreed, and when.

## 4. Schema

Nine tables. Every one carries `tenant_id`, a forced RLS policy, and no database foreign keys, which
is the convention every other table here follows (integrity lives in the service layer). Money is
`Numeric(18, 4)`, quantities `Numeric(18, 6)`, codes come from `services.common.next_code` under the
per-tenant advisory lock.

### `contract`

| column | why it exists |
|---|---|
| `code` | `CTR-YYYY-NNNNN`, unique per tenant |
| `kind` | `framework`, `blanket`, `one_off`, `service` |
| `status` | the lifecycle above |
| `supplier_id` | master data reference |
| `counterparty_legal_name`, `counterparty_registration`, `buyer_entity` | **the frozen name on the paper.** A supplier record can be renamed or merged; a signed contract cannot. These are snapshots taken at activation, and they are what the printed contract and the auditor read |
| `value` | the ceiling, **net of tax**, in `currency`. Zero is legal: a service contract is a terms document |
| `start_date`, `end_date` | `Date`, not timestamp. See ADR decision 4 |
| `notice_days` | how far before `end_date` the alert fires. Default 60 |
| `renewal_mode` | `manual` (default), `auto_renew`, `none` |
| `price_variance_policy` | `block`, `warn`, `approve` (default) |
| `price_tolerance_pct` | null falls back to `tenant.settings["contract_price_tolerance_pct"]`, default 0.5, the same shape as the invoice tolerance in `services/invoicing.py` |
| `allow_call_off` | a `one_off` contract sets this false and every release is refused |
| `call_off_requires_approval` | null falls back to `tenant.settings["contract_calloff_requires_approval"]`, whose default is **on**. Every release goes through the delegation of authority unless the tenant turns it off or the amount is under its auto-approve threshold. See section 14 |
| `owner_id` | the person the alerts go to |
| `terms` | JSON snapshot: payment terms, incoterm, warranty, penalties, governing law, delivery terms. Not normalised, and deliberately: none of it has a consumer yet. A term that becomes load-bearing (a penalty used in a supplier score) gets a column then |
| `signed_at`, `signature_reference` | who signed, and the reference on the paper |
| `document_hash` | sha256 of the signed file. Activation is refused without it |
| `activated_at`, `activated_by` | the human act that made it live |
| `terminated_at`, `terminated_by`, `termination_reason` | termination is a state, and the reason is mandatory |
| `renewed_from_id` | the contract this one replaced |

### `contract_line`

What the agreement committed to buy. `item_key` uses the same key `price_history` and
`benchmark_price` already use, so a contracted price can be compared with an observed one without an
item master screen that this product does not have. `target_quantity` and `target_value` are both
nullable: a value-only framework is normal. `over_release_pct` defaults to 0, which means a call-off
past the line quantity is refused rather than rounded.

### `price_agreement` and `price_agreement_line`

`price_agreement` carries the supplier, the window, the kind (`rate_card`, `fixed_price`,
`index_linked`, `discount`) and an optional `contract_id`. `price_agreement_line` carries one price:
`item_key` or `category_code`, `uom`, `unit_price`, an optional `discount_pct`, a quantity tier
(`min_qty` NOT NULL default 0, `max_qty` nullable), `moq`, `lead_time_days`, and an optional
line-level validity window that overrides the agreement's.

`min_qty` is NOT NULL on purpose. With a nullable tier start, PostgreSQL treats every NULL as
distinct and `uq_price_agreement_line_tier` would let two prices for the same item at the same tier
both insert. The unique constraint is the thing that makes the resolution function deterministic.

**How a price is resolved.** `resolve_agreed_price(supplier_id, item_key, on_date, quantity)`:

1. candidate agreements: same tenant, same supplier, `status = 'active'`, `valid_from <= on_date`,
   and `valid_to` null or `>= on_date`;
2. candidate lines: `valid_from`/`valid_to` on the line override the agreement's window;
   `min_qty <= quantity` and (`max_qty` is null or `max_qty >= quantity`);
3. prefer an exact item match over a category match, then the higher `min_qty`, then the later
   `valid_from`;
4. if two candidates survive with **different prices**, refuse with
   `PRICE_AGREEMENT_AMBIGUOUS` and return both, rather than picking one. The award-link backfill in
   migration 0035 set the precedent: an ambiguous permission or price is refused with the missing
   fact named, never guessed;
5. no candidate: `PRICE_AGREEMENT_NONE`. This is **not** the same as "off contract". It means the
   resolver could not match, and a human decides what that means; section 15 is what the buyer sees.

`item_key` matching is exact after normalisation (casefold, collapse whitespace, strip punctuation).
It will miss "Rebar 12mm B420D" against "rebar 12 mm". That is honest: item-level matching is only
as good as the item master, and the item master has a model and no screen. Until it has one, the
category fallback is what makes the feature useful, and the misses are visible as off-contract
purchases rather than silent.

### `contract_call_off`

A release against a contract: `contract_id`, optional `pr_id`, `cost_center_id`, `amount`, `status`,
`needed_by`, `delivery_location`, `lines` (JSON, the same shape as `purchase_order.lines`, with
`price_agreement_line_id`, `agreed_unit_price` and `price_variance_pct` on each line), `approval_id`,
`po_id`.

`lines` is JSON rather than a table for the same reason `purchase_order.lines` and
`goods_receipt.lines` are: the document is issued as a whole, `services/receiving.py:44` already
reads PO lines out of JSON, and a second representation of the same line would be a second thing to
keep in step.

### `contract_ledger`

Append-only, and the only source of what has been released. `kind` is `release`, `unrelease` or
`adjust`; `amount`, `currency`, `rate_to_base`, `amount_base`, `quantity`, `ref_type`, `ref_id`,
`actor_type`, `actor_id`, `reason`.

`rate_to_base` is stored on every row, as `budget_ledger_entry` does, so a later FX move cannot
rewrite what a release cost on the day it was made.

### `contract_amendment`, `contract_document`, `contract_alert_log`

`contract_amendment` is the signed change: `kind` (`value`, `period`, `terms`, `scope`,
`termination`), `effective_from`, `reason`, `before` and `after` as JSON, the document, and who
approved it. Append-only.

`contract_document` is the paper: `kind` (`signed_contract`, `amendment`, `annex`, `price_list`,
`termination_notice`), `storage_key`, `sha256`, `uploaded_by`. A dedicated table rather than
`attachment`, because `attachment` is shaped for supplier replies (`kind`, `message_id`, `rfq_id`)
and a contract document has a retention rule of its own.

`contract_alert_log` is one row per alert actually raised, with
`UNIQUE (tenant_id, contract_id, kind, threshold)`. That constraint is the idempotency key for the
daily job: without it, a worker that restarts twice sends three copies of "this contract expires in
60 days" and the buyer stops reading them.

### Columns added to existing tables

| table | change | why |
|---|---|---|
| `purchase_requisition` | `contract_id`, `price_agreement_line_id` | a need can be declared against an agreement, which is what makes the line's target price the agreed price instead of a typed number |
| `purchase_order` | `contract_id`, `call_off_id`; `rfq_id` nullable | an order placed under an agreement |
| `approval` | `contract_id`, `call_off_id`; `rfq_id` nullable | an approval raised on a call-off that breaches a ceiling |

## 5. Buying against a contract

### The requisition

`purchase_requisition.contract_id` is set by the requester or, more usually, by the buyer when they
route the request (`intake.py` routing path). Setting it does three things:

1. `price_agreement_line_id` is filled by `resolve_agreed_price` for each line, and
   `pr_line.target_price` is written from the agreed price. Today that field is a number a human
   typed; after this it is grounded in a document, which is also what makes any later savings figure
   defensible.
2. The line is checked against the contract's `contract_line` scope. An item the agreement does not
   cover is refused with `CONTRACT_SCOPE_MISMATCH` and the covered categories listed, so the buyer
   learns what the agreement does cover instead of filing a ticket.
3. The RFQ step is skipped. A need covered by a live agreement does not get competed again; it gets a
   call-off. `create_rfq_from_pr` refuses with `CONTRACT_COVERS_REQUEST` when the requisition carries
   a contract, and offers an explicit override for the buyer who wants to test the market against the
   agreement.

### The call-off

`create_call_off(session, tenant, contract, lines, actor)`:

1. locks the contract row (`lock_for_update`, as `create_rfq_from_pr` locks the requisition);
2. resolves each line's price and compares it with what the caller proposed. A difference beyond
   tolerance is handled by `contract.price_variance_policy` (section 6);
3. computes `amount` in the contract's currency, converting any line priced in another currency at
   the FX rate for the day (`services.common.get_fx_rate`), and stores the rate on the line;
4. checks the ceiling (section 6) and writes `release` rows to `contract_ledger`;
5. raises an `Approval` with `contract_id` and `call_off_id` set and `rfq_id` null, and leaves the
   call-off in `pending_approval`. This is the default path, not the exception: the Egyptian default
   is that a release goes through the delegation of authority like any other commitment. The chain
   resolves from the call-off amount and category through the existing `resolve_chain`, so bands,
   limits, delegation and SLA are unchanged. It is skipped only when the tenant turns
   `contract_calloff_requires_approval` off, or when the amount is at or below the tenant's
   `contract_calloff_auto_approve_below`, and a skipped approval is recorded with the buyer as the
   actor and the setting that allowed it as the reason;
6. on approval, `create_po_for_call_off` issues the order.

### The purchase order

A new `create_po_for_call_off(session, tenant, call_off, contract, actor)` sits next to
`create_po_for_offer` and does what it does, from a different source:

* `po.lines` from `call_off.lines`, with `contract_id`, `price_agreement_line_id`,
  `agreed_unit_price`, `price_variance_pct` and `variance_state` snapshotted on each line;
* `po.contract_id`, `po.call_off_id`, `po.rfq_id = None`;
* `award_approval_id` from the call-off's approval when there is one, so the cancellation authority
  in `po_cancel.py` still resolves to the person who committed the money;
* the same `po.issued` audit row, the same buyer notification, the same `p2p.touch`, and the same
  budget hardening. `_harden_budget` currently reads the requisition through `rfq.pr_id`
  (`po.py:85`); it must be split so it takes a requisition, and the call-off path passes the
  requisition from `call_off.pr_id`.

### What has to change in the existing code

Five call sites assume an order has an RFQ. Some already guard with `if not po.rfq_id`, which was
defensive and now becomes a behaviour: a guarded branch silently skips work for a contract order.

| site | today | what it must do |
|---|---|---|
| `services/p2p.py:90-100` | `select(Offer).where(Offer.rfq_id == po.rfq_id)` and the approvals query | guard on `po.rfq_id`, and read the requisition through `call_off.pr_id` so the rail still starts at `requested` |
| `services/receiving.py:240`, `379`, `470` | `if not po.rfq_id: return` (budget consumption paths) | resolve the requisition from the call-off instead of returning early, or a contract receipt consumes no budget |
| `services/invoicing.py:285` | same guard for budget variance | same |
| `services/audit_package.py:83` | approvals by `po.rfq_id` | also read approvals by `po.call_off_id`, and add the contract as a package component |
| `services/po_send.py:55` | `if po.rfq_id else None` | nothing breaks; the send just carries no RFQ reference |

The rail is derived from documents (`p2p.derive_stage`), and a contract order has no RFQ, so its rail
starts at `requested` and reaches `po_issued` directly. No new stage is added: "bought under a
contract" is an attribute of the purchase, not a step in it, and adding a twelfth stage would make
every existing order look like it skipped one.

## 6. Price variance, and what happens when the numbers disagree

Tolerance, in order of precedence: `contract.price_tolerance_pct`, then
`tenant.settings["contract_price_tolerance_pct"]`, then 0.5 percent. Same shape as the invoice
tolerance, so there is one idea of "close enough" in the product and not two.

Inside tolerance: the line records `variance_state = "within_tolerance"` and nothing stops.

Beyond tolerance, `contract.price_variance_policy` decides:

| policy | behaviour | when it is the right setting |
|---|---|---|
| `block` | the order is refused with `CONTRACT_PRICE_BREACH` | fixed-price agreements, and any contract a client's internal audit treats as a hard ceiling |
| `warn` | the order proceeds, the line carries `variance_state = "warned"`, and the breach appears on the contract's compliance panel | commodity lines where the market moves and the buyer must not be stopped |
| `approve` (default) | the order is held until a named person with the variance authority records a decision; the decision, the actor, the reason and both prices go into the audit chain | the general case |

`approve` is the default because the alternative defaults are worse in a demo and in an audit. A
`block` default stops a legitimate purchase at the worst moment; a `warn` default is a number nobody
reads. `approve` keeps the purchase moving and leaves a name against the decision, which is exactly
what the review asked for.

The variance decision is its own permission (`contract:variance`), held by `procurement_manager` and
`finance_approver`, and it is refused to the person who raised the call-off, on the same segregation
rule `approval.authority` already applies.

## 7. The ceiling

Remaining value is never stored on the contract. It is `value - (sum(release) - sum(unrelease) +
sum(adjust))`, computed from `contract_ledger`, for the same reason `budget.py` derives its state
from `budget_ledger_entry`: a number on a row and the rows that justify it drift, and the drift is
always discovered by someone else.

Enforcement is `release` at the moment the money is committed, not at receipt:

* PO issued from a call-off: `release` the order amount.
* PO cancelled (`po_cancel.py`): `unrelease` what the order still held. A receipt that already
  consumed stays consumed, because the goods arrived; that is the same rule cancellation already
  follows for budgets (DECISIONS 140).
* Amendment that raises or lowers the ceiling: `adjust` by the difference, with the amendment id as
  `ref_id`.
* Quantity ceilings: the same rows carry `quantity` against `contract_line_id`.

Concurrency: two buyers releasing the last 100,000 of a 1,000,000 contract at the same moment. The
contract row is locked (`SELECT ... FOR UPDATE` through `services.common.lock_for_update`) for the
length of the check-and-release, so the second one waits and then sees the first one's release. This
is the same lock `next_code` and `create_rfq_from_pr` already take, and it is the reason the check
cannot be a plain read.

Refusals, all as stable codes, in the style of `approval.py`:

`CONTRACT_NOT_ACTIVE`, `CONTRACT_EXPIRED`, `CONTRACT_SUPPLIER_MISMATCH`, `CONTRACT_SCOPE_MISMATCH`,
`CONTRACT_VALUE_EXHAUSTED`, `CONTRACT_QUANTITY_EXHAUSTED`, `CONTRACT_PRICE_BREACH`,
`PRICE_AGREEMENT_NONE`, `PRICE_AGREEMENT_AMBIGUOUS`, `CONTRACT_CALL_OFF_NOT_ALLOWED`.

`CONTRACT_VALUE_EXHAUSTED` names the shortfall and the contract's remaining value, in the tenant's
currency, and offers the two legitimate routes: an amendment, or a purchase outside the contract.

## 8. Expiry, renewal and the worker job

`procureai.contract_alerts`, a daily beat entry (`crontab(minute=15, hour=6)`), written as a thin
wrapper over `services.contracts.run_alert_sweep` in the shape `rfq_reminders` already uses: iterate
`active_tenant_ids()`, open a `tenant_session` per tenant, call the service, commit.

Per contract, in one pass:

| check | threshold | who hears |
|---|---|---|
| expiry notice | `end_date - notice_days` | `owner_id`, and the `procurement_manager` role |
| expiry reached | `end_date` passed | owner; status moves to `expired` |
| value nearly spent | 80 percent and 100 percent released | owner |
| quantity nearly spent | same, per line | owner |
| price agreement lapsing before its contract | 30 days before `valid_to`, while the contract still runs | owner |
| dead contract | `end_date` within 60 days and no release ever recorded | `procurement_manager` |

Every alert writes a `contract_alert_log` row first and only notifies if the insert succeeds, so the
unique constraint is what makes the job idempotent rather than a `last_run` timestamp somebody
forgets to set.

**The job never renews anything.** `renewal_mode = "auto_renew"` does not extend a contract; it
changes what the alert says and raises a decision task instead of a notice. Extending an agreement is
a commitment, and `policy_engine.py` already refuses the agent the verbs that commit money. The job
proposes; a human activates the renewal, which is a new contract row with `renewed_from_id` set.

Status transitions inside the sweep: `active` to `expiring` when inside the notice window, `expiring`
to `expired` when the end date passes. Both write audit rows. A contract whose status is changed by
the clock still has an actor: `actor_type = "system"`, `actor_label = "contract-alert-sweep"`.

## 9. How this meets the rest of the system

### The approval chain

No new chain type. Contract compliance is a precondition on the existing one:

* `request_approval` gains a `contract_id` path: when the requisition carries a contract and the
  award is a call-off, the amount is checked against the contract's remaining value under the same
  lock, and `Approval.contract_id` / `Approval.call_off_id` are written with `rfq_id` null.
* `approval.authority` resolves the requester and the buyer through whichever source is present:
  `rfq.buyer_id` and `requisition.requested_by` today, and on a call-off the call-off's own
  `requested_by` and `created_by`. Segregation of duties must keep firing on a contract release, and
  it can only do that if the function knows both documents. The identities are deliberately the
  call-off's, not the contract's: `contract.owner_id` is the person accountable for the agreement,
  which in most groups is the procurement manager who is *supposed* to approve releases. Excluding
  the owner from approving would make a contract unapprovable whenever the owner holds the approver
  role. The exclusions are the person who asked for the release and the buyer who raised it, which
  is the same pair the award path excludes.
* `award_over_approval` and `award_commitment` are unchanged: they compare an award against the
  approved amount. What changes is that the amount approved may now be bounded by a contract rather
  than by an RFQ.
* `resolve_chain` is untouched. Bands are still bands. The contract does not get its own chain,
  because the money was approved once when the agreement was signed, and the call-off approval is
  about the release, not about the agreement.

### Three-way matching

`compute_match` compares invoice against PO against confirmed receipts, with a 0.5 percent default
price tolerance. The contract adds a third price to compare against, and it matters because a PO
raised above the agreed price matches its own invoice perfectly: the fraud, or the drift, is in the
gap between the agreement and the order, and today nothing looks there.

* Each PO line carries `agreed_unit_price` from the call-off, so the check needs no join at match
  time.
* New issue code `CONTRACT_PRICE_VARIANCE`: invoice unit price against the agreed price, not against
  the PO price. It sits beside `PRICE_VARIANCE` rather than replacing it, because they answer
  different questions and an auditor will ask both.
* A PO with `contract_id` set and a line with no `agreed_unit_price` is a defect, not a pass:
  `CONTRACT_SNAPSHOT_MISSING` blocks approval of the invoice and names the line. Silent passes are
  how the sanctions-clear bug happened.

### Accounting

No change to postings. A contract is not a financial document: it accrues nothing, and treating the
ceiling as a liability would put an unaudited number in the books. Spend by contract is derived from
purchase orders that carry `contract_id`.

The trade-off is stated: PO-derived spend includes orders not yet received, so a contract's spend
figure and the posted ledger can differ by what is in flight. The alternative, carrying `contract_id`
onto `cost_allocation` at posting time, is cleaner and needs a column plus a backfill; it is
deferred rather than dismissed, and if a client asks for contract spend that reconciles to the
ledger, that column is the answer.

### The audit chain

Every state change writes through `services.audit.audit`, which is what puts it inside
`sha256(prev_hash + canonical payload)`:

`contract.created`, `contract.activated`, `contract.amended`, `contract.terminated`,
`contract.renewed`, `contract.release`, `contract.unrelease`, `contract.adjust`,
`contract.price_variance_approved`, `contract.price_variance_refused`, `contract.alert_raised`.

The `after` payload of `contract.activated` carries `document_hash`, so the chain covers the identity
of the signed file and not only the row. An attacker who edits the PDF changes the hash of the
document without changing the audit row, and `contract_document.sha256` no longer matches, which is a
detectable state rather than a silent one.

`audit_package` gains the contract as a component (code, supplier, period, value, remaining, and the
document hash), so the auditor's sealed bundle proves which agreement a purchase was made under. The
manifest hash covers it like any other component.

## 10. API surface and permissions

```
GET    /contracts                         list, filter by status, supplier, expiring, owner
POST   /contracts                         create (draft)
GET    /contracts/{id}                    header, lines, compliance, ledger summary
PATCH  /contracts/{id}                    edit a draft only
POST   /contracts/{id}/documents          upload the signed paper
POST   /contracts/{id}/activate           human activation, requires a document hash
POST   /contracts/{id}/amend              a signed change
POST   /contracts/{id}/terminate          reason mandatory
POST   /contracts/{id}/renew              creates the successor
GET    /contracts/{id}/ledger             the release history
GET    /contracts/{id}/call-offs
POST   /contracts/{id}/call-offs          raise a release
POST   /call-offs/{id}/approve            when the contract or tenant requires it
POST   /call-offs/{id}/order              issues the purchase order
POST   /call-offs/{id}/cancel             unreleases
GET    /contracts/{id}/compliance         remaining value and quantity, breaches, alerts
GET    /price-agreements
POST   /price-agreements
POST   /price-agreements/{id}/lines
GET    /price-agreements/resolve          the price for item, supplier, date, quantity
POST   /contracts/{id}/variance-decisions record a decision on a price breach
```

New permissions in `core/rbac.py`: `contract:read`, `contract:write`, `contract:activate`,
`contract:amend`, `contract:terminate`, `contract:variance`, `contract:calloff`,
`price_agreement:read`, `price_agreement:write`.

| role | gets |
|---|---|
| `procurement_manager` | all of the above |
| `buyer` | read, call-off, variance decision for their categories |
| `requester` | read, and select a contract on their own requisition |
| `finance_approver` | read, variance decision |
| `auditor` | read only, including the ledger and documents |
| `admin` | no contract permission it does not hold through a business role. There is no administrator bypass, which is the rule `approval.authority` already states |

## 11. Screens

| screen | what it must show |
|---|---|
| Contracts list | status, supplier, period, value, remaining, days to expiry, owner. Default sort: expiring first |
| Contract detail | header and frozen party names; lines with released against target; the price agreements under it; call-offs and their orders; documents with hashes; the ledger; amendments; the compliance panel; the audit trail for this contract |
| Price agreements | standalone rate cards, with the resolve tool: "what does this supplier charge for this item on this date" |
| Requisition | a contract picker that shows the agreed price per line as it resolves, and, when a covered item does not match, the candidate picker from section 15 with "use this line" and "off contract with a reason" |
| Purchase order detail | a contract badge, the agreed price per line, and the variance state |
| Analytics | contract coverage: share of spend placed under an agreement, and off-contract spend by category. This is the number a procurement head opens with, and unlike the 12.5 percent column it is computable from documents |

Arabic labels go in `services/documents.py:LABELS` for anything printed, and in `src/i18n` for
screens, following the existing rule that a missing Arabic label is a visible gap in a test rather
than a silent English word in an Arabic document.

## 12. Migration, rollout, rollback

**Migration.** `0039_contracts`, one revision off `0038_audit_chain_unique`. Additive: nine tables,
six nullable columns, two NOT NULL relaxations, no backfill. Nine new RLS policies through the loop
migration 0031 established; `contract_ledger`, `contract_amendment` and `contract_alert_log` also
lose UPDATE and DELETE for `procureai_app`, the same way `journal_line` and `audit_log` did.

`tests/test_rls_policies.py` asserts at least 79 tenant-scoped tables; there are now 88, and every
new one has a policy, so the catalogue sweep passes without touching the test.

**Merge risk, stated plainly.** `tests/test_migrations_graph.py` requires exactly one head. Two other
branches are in flight off `0038`, so whichever lands second must re-parent its revision. This one
was written last and is `0039`; if another revision takes that number first, this file needs its
`revision` and `down_revision` changed, not merged.

**Rollout.** Behind a flag, like accounting: `CONTRACTS_ENABLED` in `settings` plus a `contracts`
entry in `features.FEATURES`, and the router included conditionally in `build_api_router`. A pilot
tenant that does not use contracts must not see an empty module in the sidebar, and FastAPI derives
its schema from the routes it actually has.

**Rollback.** `downgrade()` refuses when any purchase order carries `call_off_id`, because dropping
the columns would delete the only record of what those orders were bought under. That refusal is
deliberate and printed: a downgrade that silently orphans evidence is worse than one that stops.

**Demo data.** Not in this revision. The demo needs two contracts (one framework with two call-offs,
one standalone rate card), one contract expiring inside its notice window so the alert is visible,
and one price agreement lapsing before its contract. Seeding is a separate commit against
`services/seed.py`.

## 13. What this design does not do

* **No signatures.** No e-signature integration, no signing flow. A human uploads the signed paper
  and records the reference. Anything else would put an agent's name on a contract.
* **No reverse auction, sealed envelopes or bidding rounds.** That is the next gap in the review, and
  it shares `offer` and `rfq` with this work; doing them together would put two large changes in the
  same files.
* **No catalogue or punch-out.** A price agreement is not a catalogue: it has no browse screen, no
  images and no punch-out session. The catalogue is a separate piece of work and this schema is
  designed not to block it (a catalogue item can reference a `price_agreement_line`).
* **No index repricing.** `index_linked` records the reference and the base value. Nothing
  recalculates a price when the index moves.
* **No supplier scorecard input.** OTIF and invoice accuracy are the supplier-loop branch's work. The
  contract gives it one input it does not have today (promised against actual delivery dates on a
  contracted line), and that is the only connection.
* **No multi-entity buying.** `buyer_entity` is a snapshot string, not a legal-entity table. A group
  with several buying entities under one contract is a later problem, and inventing an entity graph
  now would be a model with no consumer.

## 14. The four decisions, as taken

Mo answered all four on 17 December: "go with the Egyptian market default". Three assumptions held,
one flipped. Recorded here so the build does not re-litigate them.

1. **Contract value is net of VAT.** Egyptian contracts are quoted net and VAT is applied on the
   invoice, so a net ceiling means VAT never silently eats the remaining value. Consequence for the
   UI: every remaining-value figure states that it is net, next to the number, not in a footnote. A
   CFO who has to guess which basis a number is on stops trusting the screen.
2. **A call-off goes through the delegation of authority, by default.** This flipped from the earlier
   draft. The buyer who can release against an agreement with no approval at all is the first control
   a CFO asks about. It stays configurable, because a group with high-volume consumables will want a
   release limit that skips the chain, and the threshold is a tenant setting
   (`contract_calloff_auto_approve_below`, default 0, meaning nothing skips).
3. **No automatic index repricing.** The field stays on `price_agreement` as a record of what a price
   was tied to; nothing recalculates. Rare enough in this market that building a pricing engine would
   be speculative.
4. **An expired contract lets an open order stand.** Only new releases are refused. Stopping a
   delivery mid-way to punish a date is the worse failure.

Still genuinely open, and smaller:

* **The value of the auto-approve threshold**, per tenant. Default 0 (nothing skips the chain) is the
  conservative reading and the one to ship; a number is a business decision.
* **Whether only one contract may be live per supplier per category.** Default: many, with
  `PRICE_AGREEMENT_AMBIGUOUS` refusing at resolution time. A hard rule would be a partial unique
  index, and it is a two-line change if the business wants it.

## 15. When the item is covered and the match still fails

Section 4 can fail three ways, and each one has a different right answer in the UI. This is the
moment the feature either earns trust or loses it: a buyer told "off contract" while looking at a
contract that plainly covers the item learns to distrust the contract module, and goes back to
buying outside the system. That failure would cost more than the feature gains.

| outcome | what the system knows | what the buyer sees | what is recorded |
|---|---|---|---|
| matched on the item | the agreement has a line for this exact normalised item key | the agreed price, the agreement code and its expiry, no friction | `price_agreement_line_id`, `match_basis = item_exact` |
| matched on the category | no item line, but the agreement prices this category | the price, labelled as a category rate, with the item key the agreement was actually struck on | `match_basis = category` |
| no match | nothing in the agreement covers this item or its category | a picker: the live agreements for this supplier, and the nearest lines by name, each with unit price, uom and validity | a decision, either a chosen line or off-contract with a reason |

**The rule that makes it trustworthy: the system never converts "I could not match" into "off
contract" by itself.** Off-contract is a statement a human makes, it carries a reason, and it appears
on the compliance panel as off-contract spend. A silent fallback would be the same class of defect as
the hardcoded 12.5 percent savings column: a plausible number with nothing behind it, discovered by
the client instead of by us.

### What the picker shows

For a requisition line "Rebar 12mm B420D, 40 tons", when the item key does not match exactly:

* the live agreement, by name, with its expiry and its remaining value;
* candidate lines, best first, each with the item key as the agreement spells it, the unit price, the
  uom, the quantity tier and the validity window;
* for each candidate, the price this line would carry if that candidate were chosen, including any
  tier the quantity falls into;
* two actions: **use this line**, or **mark off contract** with a mandatory reason.

Similarity uses trigram matching on `item_key`. The extension and the index pattern already exist for
supplier name search (`ix_supplier_name_trgm`, migration 0011), so the machinery is there; on SQLite,
where `pg_trgm` does not exist, the fallback is a prefix match on the first two tokens. Candidates
are suggestions, never selections: the buyer picks, and the pick is audited
(`contract.price_match_selected`) with the candidate list, the chosen line and the actor. That audit
row is the record an auditor asks for when a contract price was applied to an item the contract does
not literally name.

### The unit trap

The second way a covered item fails: the agreement is priced per ton and the requisition is in
kilograms. `unit_conversion` holds the factor, and resolution converts before comparing. Where no
factor exists the line is flagged `UOM_NOT_CONVERTIBLE` and the two units are shown side by side
rather than compared, because a comparison across unconverted units is worse than no comparison:
21,500 EGP per ton reads as a 21,500 EGP saving per kilogram.

### What this does to the coverage number

A buyer's selection counts as on-contract, because a human asserted the price applies. An off-contract
mark is excluded from coverage and reported, with the reason and the buyer. Coverage is therefore a
statement about decisions people made, not about how well a string matched, which is the only version
of that number a procurement head can defend.
