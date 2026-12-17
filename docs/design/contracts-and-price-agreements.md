# Contracts and price agreements

**Status:** design, second revision after review. Migration `0040_contracts` is written and verified;
no service, API or screen code exists yet. `docs/design/ADR-0143-contract-management.md` holds the
decisions and the alternatives that were rejected; `docs/DECISIONS.md` 143 to 157 is the one-line
register.

**What is in the tree:** `backend/app/db/models/contracts.py`, migration
`backend/migrations/versions/0040_contracts.py`, six nullable columns on three existing tables, and
one normalised key column on `price_history` with a backfill. `alembic upgrade head`, `downgrade
0038` and `upgrade head` again were run against SQLite; `alembic check` reports no drift; the suite
is green. Nothing was run against PostgreSQL, so the row-level-security half of the migration is
unexecuted.

**Revision note.** This is 0040 because the seven pre-demo fixes take 0039 and land first. The
`down_revision` literal still names `0038_audit_chain_unique` and is marked provisional in the file;
when the fixes' revision id lands, that one literal changes and the two stop being siblings.

---

## 1. What the system does today

The purchase flow is: requisition, RFQ, offers, comparison, approval chain, award, purchase order,
receipt, invoice, three-way match, journal entry, audit package. Every step is grounded in a document
and the documents are hash-chained.

The gap is not a missing field on that flow. It is a missing object in front of it. Today:

* `purchase_order.rfq_id` is NOT NULL and `create_po_for_offer` builds an order only from an `Offer`
  with `OfferLine` rows (`services/po.py:30`). There is no way to place an order without a
  competition, so a price agreed in March has to be re-competed in June to be ordered.
* `approval.rfq_id` is NOT NULL and `request_approval` takes an `RFQ` (`services/approval.py:310`).
  The approval chain measures an award, not an agreement.
* The only record of a negotiated price is `price_history`, written from an offer
  (`services/extraction.py:646`) keyed on the first RFQ line's description truncated to 120
  characters, and `benchmark_price`. Neither is a commitment: neither says "this supplier charges
  this until that date". And the key is compared by exact equality, which matters in section 15.
* Nothing expires, nothing renews, and nothing tells anyone that a supplier's rates went stale three
  months ago.

**The read path assumes the RFQ even more thoroughly than the write path.** This is the part that
makes the schema change expensive, and it is why it is listed here rather than buried in section 9.
A grep for `rfq_id` on a purchase order returns at least fifteen places, and three of them are
crashes rather than gaps:

| site | what it does with an order that has no RFQ |
|---|---|
| `approval.py:413` | `select(RFQ).where(RFQ.id == approval.rfq_id).scalar_one()` raises `NoResultFound`. `decide()` is the only place authority is checked, so on a call-off **nothing is enforced at all** |
| `po.py:181-186` | `render_po_html` dereferences `rfq.code`, `rfq.incoterm`, `rfq.delivery_location`, `rfq.payment_terms`, so creating a contract order crashes while writing `document_html` (`po_pdf` does guard, and is safe) |
| `po_cancel.py:145` | resolves the RFQ to `None` and passes it to `authority()`, which reads `buyer_id` and `requested_by` off `None`: the segregation set is empty, so any holder of the approver role with a limit can cancel a contract order |
| `analytics.py:148` | the order's money lands in `Uncategorised` / `Unassigned` |
| `analytics.py:251` | `savings_by_buyer` skips the order entirely |
| `award_link.py:92` | lists it as awardless (it guards, but the report is wrong) |
| `p2p.py:97-99` | offers and approvals queried by `rfq_id IS NULL` |
| `p2p.record_stage` / `derive_stage` | writes `rfq_sent`, `offers_received`, `under_approval` and marks them done, so the rail shows a competition that never happened |
| `receiving.py:240`, `379`, `470` | `if not po.rfq_id: return`, so a contract receipt consumes no budget |
| `invoicing.py:285` | the same guard on budget variance |
| `audit_package.py:83` | approvals looked up by `po.rfq_id`, so the auditor bundle has none |
| `api/v1/approvals.py` | the approval inbox groups chains by `rfq_id`, so every call-off approval lands in the `None` bucket with no code, no title, and a chain that is the union of every call-off in the tenant. This is the screen the default approval path depends on |
| `po_send.py:55` | sends with no RFQ reference (harmless) |

Every one of these is in scope for the build. A design that only changes the schema hands the team a
feature that crashes on its first document, and a reviewer is right to refuse it.

## 2. Two objects, not one

| | `Contract` | `PriceAgreement` |
|---|---|---|
| Answers | who we buy from, for how long, up to how much, on what terms | what one item costs from one supplier, from when to when |
| Has a ceiling | yes, value, and optionally per line quantity | no |
| Has call-offs | yes (framework, blanket) | no |
| Can exist alone | yes | yes (a rate card with no agreement behind it) |
| Renewed | annually, by a new contract row | on the supplier's own cadence, often more often |
| Approved by | the chain that commits the money | the contract that carries it, or the category owner |

They are separate tables because they are separate commitments with separate expiry dates, and
because forcing them together produces two bad shapes: a rate card re-created for every contract that
references it, or a contract row per item.

The link is one nullable column, `price_agreement.contract_id`. A price agreement under a contract
inherits its supplier and its period bounds; a standalone one carries its own. A join table was
rejected: it would let the same fact be expressed two ways, and every read would have to handle both.

`price_agreement_line.contract_line_id` is a second, different link: which contract line a price
belongs to. Without it a quantity ceiling has nothing to measure a release against, so the link is
part of the schema rather than a later convenience.

## 3. Lifecycle

```
contract:  draft ─▶ in_review ─▶ active ─┬─▶ expiring ─▶ expired
                              │          │
                              │          └─▶ terminated
                              └─▶ superseded            (a renewal replaced it)

price agreement:  draft ─▶ active ─▶ expired | terminated | superseded
call-off:         draft ─▶ pending_approval ─▶ approved ─▶ ordered
                                 ├─▶ rejected      (an approver refused)
                                 └─▶ cancelled     (the raiser withdrew it)
amendment:        draft ─▶ pending_approval ─▶ effective | rejected
```

Four rules that are not negotiable in the model:

1. **`signed` is not a status.** The product does not sign, and `policy_engine.py` already refuses
   `sign_contract` as an intent. A contract becomes `active` when a named human records the
   activation and the hash of the signed document. There is no agent path to `active`.
2. **An active contract is not edited.** A change is an amendment row with its own document, its own
   effective date and, when it commits exposure, its own approval. The header holds current values;
   the history is the amendments plus the audit chain. Same rule the negotiation policy follows
   (DECISIONS 21).
3. **An amendment that raises the ceiling, extends the period or widens the scope is a commitment.**
   It carries an `Approval` (`approval.amendment_id`), it goes through the same bands, and the person
   who raised it cannot approve it. Without this, `contract:amend` is a permission to raise your own
   ceiling: the owner drafts the raise and the owner approves it. `terms` and `termination` amendments
   do not carry an approval, because they reduce or document exposure rather than create it.
4. **A renewal is a new contract.** `renewed_from_id` points back. The old row keeps the end date it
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
| `counterparty_legal_name`, `counterparty_registration`, `buyer_entity` | **the frozen name on the paper.** A supplier record can be renamed or merged; a signed contract cannot. Snapshots taken at activation, and what the printed contract and the auditor read |
| `value` | the ceiling of record, **net of tax**, in `currency`. Zero is legal: a service contract is a terms document. Changed only by an amendment, never by a ledger row |
| `start_date`, `end_date` | `Date`, not timestamp. See ADR decision 4 |
| `notice_days` | how far before `end_date` the alert fires. Default 60 |
| `renewal_mode` | `manual` (default), `auto_renew`, `none` |
| `price_variance_policy` | `block`, `warn`, `approve` (default) |
| `price_tolerance_pct` | null falls back to `tenant.settings["contract_price_tolerance_pct"]`, default 0.5, the same shape as the invoice tolerance |
| `allow_call_off` | a `one_off` contract sets this false and every release is refused |
| `call_off_requires_approval` | null falls back to `tenant.settings["contract_calloff_requires_approval"]`, whose default is **on**. Section 14 |
| `owner_id` | the person the alerts go to and who is accountable, not a shortcut around approval |
| `terms` | JSON snapshot: payment terms, incoterm, warranty, penalties, governing law, delivery terms. Not normalised, deliberately: none of it has a consumer yet |
| `signed_at`, `signature_reference` | who signed, and the reference on the paper |
| `document_hash` | sha256 of the signed file. Activation is refused without it |
| `activated_at`, `activated_by` | the human act that made it live |
| `terminated_at`, `terminated_by`, `termination_reason` | termination is a state, and the reason is mandatory |
| `renewed_from_id` | the contract this one replaced |

### `contract_line`

What the agreement committed to buy. `item_key` is the string as written; `item_key_norm` is the
canonical form (section 15) and the only key a price comparison joins on. `target_quantity` and
`target_value` are both nullable: a value-only framework is normal. `over_release_pct` defaults to 0,
so a call-off past the line quantity is refused rather than rounded.

### `price_agreement` and `price_agreement_line`

`price_agreement` carries the supplier, the window, the kind (`rate_card`, `fixed_price`,
`index_linked`, `discount`) and an optional `contract_id`. `price_agreement_line` carries one price:
`item_key`, `item_key_norm` and `raw_key_digest`, or `category_code`, plus `uom`, `unit_price`, an
optional `discount_pct`, a quantity tier (`min_qty` NOT NULL default 0, `max_qty` nullable), `moq`,
`lead_time_days`, an optional line-level validity window, and `contract_line_id`.

`contract_line_id` is nullable and nothing enforces it: `services/contracts` sets it when a line is
created under a contract and leaves it null on a standalone rate card. The call-off's JSON lines carry
their own `contract_line_id`, so the two have to be kept in step by the service and neither is a
constraint. It is in the register as a service guarantee for that reason.

`min_qty` is NOT NULL on purpose. With a nullable tier start, PostgreSQL treats every NULL as
distinct and `uq_price_agreement_line_tier` would let two prices for the same item at the same tier
both insert. The unique constraint is what makes the resolution function deterministic.

**How a price is resolved.** `resolve_agreed_price(supplier_id, item_key, on_date, quantity)`:

1. candidate agreements: same tenant, same supplier, `status = 'active'`, `valid_from <= on_date`,
   and `valid_to` null or `>= on_date`;
2. candidate lines: the line's own `valid_from`/`valid_to` override the agreement's window;
   `min_qty <= quantity` and (`max_qty` is null or `max_qty >= quantity`);
3. prefer an exact `item_key_norm` match over a category match, then the higher `min_qty`, then the
   later `valid_from`;
4. if two candidates survive with **different prices**, refuse with `PRICE_AGREEMENT_AMBIGUOUS` and
   return both rather than picking one. The award-link backfill in migration 0035 set the precedent:
   an ambiguous permission or price is refused with the missing fact named, never guessed;
5. no candidate: `PRICE_AGREEMENT_NONE`. This is **not** the same as "off contract". It means the
   resolver could not match, and a human decides what that means; section 15 is what the buyer sees.

### `contract_call_off`

A release against a contract: `contract_id`, optional `pr_id`, `requested_by`, `cost_center_id`,
`amount`, `status`, `needed_by`, `delivery_location`, `lines` (JSON, the same shape as
`purchase_order.lines`, with `price_agreement_line_id`, `contract_line_id`, `agreed_unit_price` and
`price_variance_pct` on each line), `approval_id`, `po_id`.

`lines` is JSON rather than a table for the same reason `purchase_order.lines` and
`goods_receipt.lines` are: the document is issued as a whole, `services/receiving.py:44` already
reads PO lines out of JSON, and a second representation of the same line would be a second thing to
keep in step.

### `contract_ledger`

Append-only, and the only source of what has been released. `kind` is `release` or `unrelease`.
Columns: `contract_id`, `contract_line_id`, `amount`, `currency`, `rate_to_base`, `amount_base`,
`quantity`, `ref_type`, `ref_id`, `actor_type`, `actor_id`, `reason`, `created_at`.

Three constraints, each closing a specific hole (rows 5 to 7 of the register in section 4):

* `UNIQUE (tenant_id, contract_id, kind, ref_type, ref_id)`: one movement of each kind per referenced
  document. This is the database backstop for the `_existing(kind, ref_type, ref_id)` guard
  `services/budget.py` already uses, so a retried issue cannot release the same ceiling twice. A
  retry is a normal Tuesday, and the service guard alone is one forgotten `if` away from a double
  release.
* `CHECK (amount > 0)`: the same rule `budget._entry` enforces in code. A ledger of positive
  movements cannot express a correction by signing the number, so a correction is a second movement.
* No `adjust` kind. See section 7.

`rate_to_base` is stored on every row, as `budget_ledger_entry` does, so a later FX move cannot
rewrite what a release cost on the day it was made.

### `contract_amendment`, `contract_document`, `contract_alert_log`

`contract_amendment` is the signed change: `kind` (`value`, `period`, `terms`, `scope`,
`termination`), `effective_from`, `reason`, `before` and `after` as JSON, the document,
`approval_id`, `status`, and who approved it. Append-only.

`contract_document` is the paper: `kind` (`signed_contract`, `amendment`, `annex`, `price_list`,
`termination_notice`), `storage_key`, `sha256`, `uploaded_by`. A dedicated table rather than
`attachment`, because `attachment` is shaped for supplier replies (`kind`, `message_id`, `rfq_id`)
and a contract document has a retention rule of its own.

`contract_alert_log` is one row per alert actually raised, keyed
`UNIQUE (tenant_id, contract_id, contract_line_id, kind, threshold)` with `NULLS NOT DISTINCT`. Two
details matter: the line is in the key, because five lines crossing 80 percent are five alerts and
not one alert with four silent collisions; and `NULLS NOT DISTINCT` is load-bearing, because
contract-level alerts carry no line and the default NULL handling would let every one of them share a
key without colliding. On SQLite the flag is ignored, so the service-level existence check is what
holds there, the same way 0038's chain uniqueness behaves.

### Columns added to existing tables

| table | change | why |
|---|---|---|
| `purchase_requisition` | `contract_id`, `price_agreement_line_id` | a need declared against an agreement, which is what makes the line's target price the agreed price instead of a typed number |
| `purchase_order` | `contract_id`, `call_off_id`; `rfq_id` nullable; `UNIQUE (tenant_id, call_off_id)` partial | an order placed under an agreement, and one order per call-off: a second issue would overwrite `contract_call_off.po_id` and leave the first order pointing at a release that no longer names it |
| `approval` | `contract_id`, `call_off_id`, `amendment_id`; `rfq_id` nullable | an approval raised on a release or on a ceiling raise |
| `price_history` | `item_key_norm`, backfilled | the comparison key. Section 15 |

Two CHECK constraints are added, inside the `batch_alter_table` blocks the NOT NULL relaxation needs
anyway: `purchase_order` must have an `rfq_id` or a `call_off_id`, and `approval` must have one of the
three. They cost nothing extra because the table is recreated on SQLite regardless, and on PostgreSQL
they are a plain `ALTER TABLE ... ADD CONSTRAINT`.

### Guarantee register

Every guarantee in this design, what holds it, and the test that proves it. A guarantee not marked
`database` does not survive a caller that forgets it. This table is the only place a layer is stated;
the prose above and below states the rule and nothing about who enforces it.

| guarantee | layer | proving test |
|---|---|---|
| one code per tenant for a contract, a call-off, a price agreement | database | unique constraint, exercised by a duplicate insert |
| period forward, ceiling non-negative, over-release non-negative, price non-negative, tier ordered | database | CHECK constraints |
| an order has an RFQ or a call-off; an approval has an RFQ, a call-off or an amendment | database | `ck_purchase_order_source`, `ck_approval_source` |
| one order per call-off | database | `uq_purchase_order_call_off` |
| one release and one unrelease per document, permanently | database | `uq_contract_ledger_movement` |
| a ledger movement is positive | database | `ck_contract_ledger_amount` |
| a quantity movement names a contract line | database | `ck_contract_ledger_quantity_line` |
| one price per item and tier, where two truncated keys may differ and everything else collides | database | `uq_price_agreement_line_tier` on norm, conditional raw digest, tier |
| one alert per contract, line, kind and threshold | database on PostgreSQL, service on SQLite | the constraint plus the service's existence check; the suite proves the service half only |
| tenant isolation on these nine tables | database on PostgreSQL | the RLS catalogue sweep in `test_rls_policies.py` |
| the ledger, amendments and alert log cannot be edited or deleted | database on PostgreSQL | UPDATE and DELETE revoked from the application role |
| a contract cannot be activated without a document hash | service | activation test with and without a hash |
| an amendment that raises the ceiling carries an approval | service | amendment test asserting the approval row and the raiser's refusal |
| a release names a line when the contract is line-based | service | release test on a line-based contract |
| every call-off line carries a contract line | service | call-off test with an off-contract line refused; the lines are JSON, so no constraint can hold it |
| segregation of duties on an award, a release and an amendment | service | one test per subject kind, each asserting a self-approval is refused |
| a capped key is never treated as exact, on either side | service | two tests: a capped candidate, and a capped incoming description |
| a line marked off contract routes to the RFQ, not to a call-off | service | routing test on a mixed requisition |
| a release is written only when the order is issued | service | create and approve a call-off, assert no ledger row; issue, assert one |
| the ceiling check runs under the contract row lock | service | concurrency test on PostgreSQL; SQLite cannot prove the lock, so the `postgres-suite` job owns it |
| a failed match is never turned into off-contract by the system | service | resolver returns `none`, assert the line is unresolved and no off-contract flag written; only a named buyer action sets it |
| an active contract is not edited | service | PATCH on an active contract refused; the amendment path writes a row instead |
| the alert job never renews a contract | service | sweep an `auto_renew` contract and assert `end_date` unchanged and a decision notification raised |
| a renewal never re-dates the contract it replaced | service | renew, then assert the old row's `end_date` unchanged and `renewed_from_id` set on the successor |
| every state change writes an audit row | service | one test per action name asserting an `audit_log` row inside the chain |

## 5. Buying against a contract

### The requisition

`purchase_requisition.contract_id` is set by the requester or, more usually, by the buyer when they
route the request (`intake.py`). Setting it does three things:

1. `price_agreement_line_id` is filled by `resolve_agreed_price` for each line, and
   `pr_line.target_price` is written from the agreed price. Today that field is a number a human
   typed; after this it is grounded in a document, which is also what makes any later savings figure
   defensible.
2. When a line does not resolve to an item the agreement covers, the buyer gets the picker in
   section 15, not a refusal: the live agreements for that supplier, the nearest lines by name, and
   the choice between a line and "off contract" with a reason. The requisition is where a human
   decides what a purchase is; refusing here would make the picker unreachable and would tell the
   buyer only that the answer is no.
3. Each line is routed by its own decision. A line that resolved to a contract line becomes a
   call-off; a line the buyer marked off contract goes to the RFQ. A requisition can therefore split:
   covered lines are released against the agreement, off-contract lines are competed. That is the
   normal case in a mixed basket, and it is why "off contract" is a decision on a line rather than on
   the requisition.
   `create_rfq_from_pr` refuses with `CONTRACT_COVERS_REQUEST` only when **every** line is covered,
   because then there is nothing to compete. When at least one line is off contract it proceeds for
   those lines, without the market-test override, and carries the reason: the RFQ's stage history
   records `off_contract` with the line and the reason the buyer gave, prefilled. The market-test
   override stays for the purpose it was written for, competing a covered line on purpose, and is not
   the route an off-contract line takes.

### The call-off

`create_call_off(session, tenant, contract, lines, actor)`:

1. resolves each line's price and compares it with what the caller proposed. A difference beyond
   tolerance is handled by `contract.price_variance_policy` (section 6). Every line must also carry a
   `contract_line_id`, because a release is attributed to a contract line: without it a quantity
   ceiling has nothing to count against. A line with no contract line is refused with
   `CONTRACT_SCOPE_MISMATCH` and the covered lines listed.
   This is not the picker's predicate and it is not meant to be. The picker asks "does this key match
   a line", and its two answers are a chosen line or off contract. The call-off asks "does this line
   have a contract line", which a chosen line satisfies and an off-contract line cannot. An
   off-contract line never reaches a call-off: section 5.1.3 sends it to the RFQ. The call-off's
   check is therefore a guard against a caller that skipped the decision, not a second chance to make
   it;
2. computes `amount` in the contract's currency, converting any line priced in another currency at
   the day's rate (`services.common.get_fx_rate`), and stores the rate on the line;
3. runs `check_release`, a **read-only** check of the remaining ceiling, and shows the result. It
   writes nothing. Section 7 explains why;
4. raises an `Approval` with `contract_id` and `call_off_id` set, `rfq_id` null, and leaves the
   call-off in `pending_approval`. This is the default path: the Egyptian default is that a release
   goes through the delegation of authority like any other commitment. The chain resolves from the
   call-off amount and category through the existing `resolve_chain`, so bands, limits, delegation
   and SLA are unchanged. It is skipped only when the tenant turns `contract_calloff_requires_approval`
   off, or when the amount is at or below `contract_calloff_auto_approve_below` (default 0, so
   nothing skips), and a skipped approval is recorded with the buyer as actor and the setting as the
   reason;
5. on approval, `create_po_for_call_off` issues the order. Issuing writes the release; the write
   point is ADR decision 3 and is stated once there.

### The purchase order

A new `create_po_for_call_off(session, tenant, call_off, contract, actor)` sits next to
`create_po_for_offer`:

* `po.lines` from `call_off.lines`, with `contract_id`, `price_agreement_line_id`,
  `agreed_unit_price`, `price_variance_pct` and `variance_state` snapshotted on each line;
* `po.contract_id`, `po.call_off_id`, `po.rfq_id = None`;
* `award_approval_id` from the call-off's approval when there is one, so the cancellation authority
  still resolves to the person who committed the money;
* the same `po.issued` audit row, buyer notification and budget hardening. `_harden_budget` currently
  reads the requisition through `rfq.pr_id` (`po.py:85`); it must be split so it takes a
  requisition, and the call-off path passes the one from `call_off.pr_id`;
* `render_po_html` must take the call-off and the contract and print the contract reference, the
  incoterm and the payment terms from the contract's `terms` where there is no RFQ. This is the crash
  at `po.py:181-186`, and it happens while writing `document_html`, so it fails the create, not the
  print.

### The one gate: an approval subject, resolved once

The crash at `approval.py:413` is not a null check to add in one place. `decide()` is the only place
authority is enforced, and it currently hands an `RFQ` to `authority()`, `split_problems()`,
`award_commitment()` and `finalize_award()`. Passing `None` through would move the failure rather
than fix it.

So: one resolver, one subject, one gate.

```python
@dataclass(frozen=True)
class ApprovalSubject:
    kind: str            # "award" | "call_off" | "amendment"
    code: str            # RFQ, call-off or contract code, for messages and the audit row
    currency: str
    requester_id: str | None   # who asked for this: pr.requested_by, call_off.requested_by, ...
    buyer_id: str | None       # who is doing the buying: rfq.buyer_id, call_off.created_by, ...
    category_code: str | None
    rfq: RFQ | None
    call_off: ContractCallOff | None
    contract: Contract | None
    amendment: ContractAmendment | None

async def resolve_subject(session, tenant, approval) -> ApprovalSubject: ...
async def authority(session, tenant, approval, subject, user, *, committing=True) -> dict: ...
```

* `decide()` resolves the subject once and passes it down. `authority()` reads `requester_id` and
  `buyer_id` off the subject, so segregation of duties is enforced identically for an award, a
  release and an amendment. The gate stays in one function.
* The award-only branches (split award, `finalize_award`, offer selection) refuse with
  `APPROVAL_NOT_AN_AWARD` when `subject.kind != "award"`. A release has no split; saying so is
  better than a stack trace.
* `po_cancel.cancel_authority` calls the same resolver, which is what fixes `po_cancel.py:145`: with
  a call-off subject the excluded pair is the call-off's `requested_by` and `created_by`, so the
  buyer who raised it cannot cancel it either.
* The exclusions are the subject's requester and buyer, not `contract.owner_id`. The owner is the
  person accountable for the agreement, usually the procurement manager who is supposed to approve
  releases; excluding the owner would make a contract unapprovable whenever the owner holds the
  approver role. If the owner happens to have raised the release, they are excluded as its requester,
  which is the rule that matters.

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
| `approve` (default) | the order is held until a named person with the variance authority records a decision; the decision, actor, reason and both prices go into the audit chain | the general case |

`approve` is the default because the other two fail in opposite directions: `block` stops a
legitimate purchase at the worst moment, `warn` records a number nobody reads. `approve` keeps the
purchase moving and leaves a name against the decision.

The variance decision is its own permission (`contract:variance`), held by `procurement_manager` and
`finance_approver`, and it is refused to the person who raised the call-off, on the same segregation
rule `authority()` applies.

## 7. The ceiling

Remaining value is never stored on the contract:

```
remaining = contract.value - (sum(release) - sum(unrelease))
```

computed from `contract_ledger`, for the same reason `budget.py` derives its state from
`budget_ledger_entry`: a number on a row and the rows that justify it drift, and the drift is always
discovered by someone else.

**`remaining` is committed, not spent.** It measures how much of the agreement can still be drawn on.
A value that becomes known after the order is issued, the invoice total, the receipt, a price
correction, releases nothing, because the ceiling is exhausted by being drawn on and not by being
paid. A CFO who reads remaining as headroom against spend will read it wrong, and the screen has to
label it "available to commit", not "budget left".

**The line link is enforced for quantities, and only for quantities.** `contract_ledger.contract_line_id`
is nullable, because a release against a value-only agreement has no line to point at.
`ck_contract_ledger_quantity_line` refuses a movement that carries a `quantity` without a
`contract_line_id`, so a quantity movement can never count against no ceiling. What the database does
**not** enforce is that a line-based contract's release names a line: that is service-enforced, and a
bug there produces a release that counts against the value ceiling but no quantity ceiling. It is
called out here rather than left to be discovered, because idempotency got a unique key and this
guarantee did not.

**One release and one unrelease per document, and that is the end of it.** `uq_contract_ledger_movement`
allows exactly one of each kind per `(contract, ref_type, ref_id)`, so a document that has been
unreleased can never be released again. That is not a gap to work around: cancelling a purchase order
is terminal in this product (DECISIONS 139), so re-issuing the same order is not a legitimate
operation. A correction is a new call-off and a new order, which is a new document with its own
approval and its own audit row. The constraint makes that structural rather than a convention
someone has to remember.

The successor carries the trail: `contract_call_off.supersedes_call_off_id` points at the document it
replaces, and the `unrelease` reason names the successor's code. Without both, the ledger reads as a
release, an unrelease and an unrelated call-off, and the person reconstructing the purchase has to
guess which document took over.

### One write point

**A release is written when the order is issued, and nowhere else.** Not at call-off creation, and
not at approval. The earlier draft said both, which is a bug either way:

* releasing at creation leaks ceiling for every call-off that is rejected or abandoned, and the
  call-off lifecycle has no state that would ever give it back;
* checking at creation and releasing at issue leaves the check outside the lock that protects the
  release, so N pending call-offs each pass their own check and then all issue.

So: `check_release` is a read that answers "what is available right now", shown to the buyer and
labelled as such, with nothing reserved. `commit_release` is the write, and it runs inside
`lock_for_update(contract)` at issue time. If two approved call-offs compete for the last 100,000,
the second one fails at issue with `CONTRACT_VALUE_EXHAUSTED`, the shortfall named, and the call-off
returns to `approved` with the refusal recorded. That is the honest outcome: the ceiling is enforced,
and the buyer learns at the moment of commitment rather than by discovering a negative balance later.

No hold rows, no reservation expiry sweep, no new states. The price of that simplicity is that a
buyer can be approved and then lose the race; the alternative is a reservation ledger with its own
lifecycle, and it is not worth it for a control that only bites when a contract is nearly exhausted.

`commit_release` is idempotent twice over: the service checks `_existing(kind, ref_type, ref_id)` the
way `budget.py` does, and `uq_contract_ledger_movement` refuses a second row for the same document
even if that check is ever bypassed.

### What changes the ceiling

Only an amendment. `contract.value` is the ceiling of record, and an amendment that raises it writes
`before`/`after`, an approval, an audit row, and updates the header. There is **no `adjust` ledger
kind**: a third kind would either double count against a header that already holds the current value,
or need a negative row, which `CHECK (amount > 0)` and the budget ledger's own rule both refuse.

### Quantity ceilings

The same `release` rows carry `quantity` against `contract_line_id`, and `price_agreement_line`
points at the contract line it prices, so a release can be attributed to a line without guessing.
Refusal is `CONTRACT_QUANTITY_EXHAUSTED`, with `over_release_pct` as the only tolerance and 0 as the
default.

### Refusal codes

`CONTRACT_NOT_ACTIVE`, `CONTRACT_EXPIRED`, `CONTRACT_SUPPLIER_MISMATCH`, `CONTRACT_SCOPE_MISMATCH`,
`CONTRACT_VALUE_EXHAUSTED`, `CONTRACT_QUANTITY_EXHAUSTED`, `CONTRACT_PRICE_BREACH`,
`CONTRACT_CALL_OFF_NOT_ALLOWED`, `PRICE_AGREEMENT_NONE`, `PRICE_AGREEMENT_AMBIGUOUS`,
`UOM_NOT_CONVERTIBLE`, `APPROVAL_NOT_AN_AWARD`.

`CONTRACT_VALUE_EXHAUSTED` names the shortfall and the contract's remaining value, in the tenant's
currency, and offers the two legitimate routes: an amendment, or a purchase outside the contract.

## 8. Expiry, renewal and the worker job

`procureai.contract_alerts`, a daily beat entry (`crontab(minute=15, hour=6)`), written as a thin
wrapper over `services.contracts.run_alert_sweep` in the shape `rfq_reminders` already uses: iterate
`active_tenant_ids()`, open a `tenant_session` per tenant, call the service, commit.

| check | threshold | who hears |
|---|---|---|
| expiry notice | `end_date - notice_days` | `owner_id`, and the `procurement_manager` role |
| expiry reached | `end_date` passed | owner; status moves to `expired` |
| value nearly spent | 80 percent and 100 percent released | owner |
| quantity nearly spent | same, per `contract_line` | owner |
| price agreement lapsing before its contract | 30 days before `valid_to`, while the contract still runs | owner |
| dead contract | `end_date` within 60 days and no release ever recorded | `procurement_manager` |

Every alert writes a `contract_alert_log` row first and only notifies if the insert succeeds, so the
unique constraint is what makes the job idempotent rather than a `last_run` timestamp somebody
forgets to set. On PostgreSQL the constraint is the guard; on SQLite the service checks for an
existing row, because `NULLS NOT DISTINCT` is a PostgreSQL feature.

**The job never renews anything.** `renewal_mode = "auto_renew"` does not extend a contract; it
changes what the alert says and raises a decision task instead of a notice. Extending an agreement is
a commitment, and `policy_engine.py` already refuses the agent the verbs that commit money. The job
proposes; a human activates the renewal, which is a new contract row with `renewed_from_id` set.

Status transitions inside the sweep: `active` to `expiring` inside the notice window, `expiring` to
`expired` past the end date. Both write audit rows, with `actor_type = "system"` and
`actor_label = "contract-alert-sweep"`.

## 9. How this meets the rest of the system

### The approval chain

No new chain type. Contract compliance is a precondition on the existing one, and the gate is the one
`resolve_subject` / `authority` pair in section 5.

* `request_approval` gains a contract path: when the requisition carries a contract and the award is
  a call-off, the amount is checked against the contract's remaining value under the same lock, and
  `Approval.contract_id` / `call_off_id` are written with `rfq_id` null.
* A ceiling raise writes `Approval.amendment_id` instead, with the amount being the increase.
* `award_over_approval` and `award_commitment` are unchanged: they compare an award against the
  approved amount. What changes is that the amount approved may be bounded by a contract.
* `resolve_chain` is untouched. Bands are still bands. A call-off approval uses the same bands as an
  award of the same size, which is the point of putting it in the chain.
* `pending_steps` must be scoped by the subject, not by `rfq_id`. It currently filters
  `Approval.rfq_id == approval.rfq_id`, which for a standalone call-off approval compiles to
  `IS NULL` and matches every standalone call-off approval in the tenant: the function can mark
  another contract's queued step pending and return a next step instead of completing. With a
  subject it filters on `call_off_id`, `amendment_id` or `rfq_id`, whichever the approval carries.
* The approvals inbox (`api/v1/approvals.py`) groups by `rfq_id` and must group by the subject's
  code and title, or every call-off approval is an unlabelled row in one bucket.

### Three-way matching

`compute_match` compares invoice against PO against confirmed receipts, with a 0.5 percent default
price tolerance. The contract adds a third price, and it matters because a PO raised above the agreed
price matches its own invoice perfectly: the gap is between the agreement and the order, and today
nothing looks there.

* Each PO line from a call-off carries `agreed_unit_price`, so the check needs no join at match time.
* New issue code `CONTRACT_PRICE_VARIANCE`: invoice unit price against the agreed price, beside
  `PRICE_VARIANCE` rather than replacing it, because they answer different questions and an auditor
  will ask both.
* A PO with `contract_id` and a line with no `agreed_unit_price` is a defect, not a pass:
  `CONTRACT_SNAPSHOT_MISSING` blocks invoice approval and names the line. Silent passes are how the
  sanctions-clear bug happened.

### Accounting

No change to postings. A contract is not a financial document: it accrues nothing, and treating the
ceiling as a liability would put an unaudited number in the books. Spend by contract is derived from
purchase orders that carry `contract_id`.

The trade-off is stated: PO-derived spend includes orders not yet received, so a contract's spend
figure and the posted ledger can differ by what is in flight. The alternative, carrying `contract_id`
onto `cost_allocation` at posting time, is cleaner and needs a column plus a backfill; it is deferred
rather than dismissed.

### Analytics

`analytics.py` must learn the contract path, or the feature reports the wrong numbers on its first
day. Two specific places:

* `spend_breakdown` (`analytics.py:148`) resolves the requisition through `rfq.pr_id`, so a contract
  order has no category or plant and lands in `Uncategorised` / `Unassigned`. It must resolve through
  `call_off.pr_id`, and through the contract's own plant where there is no requisition.
* `savings_by_buyer` (`analytics.py:251`) skips orders with no RFQ entirely, so contract spend
  disappears from the buyer report. It must attribute the order to the call-off's `created_by`.

### The audit chain

Every state change writes through `services.audit.audit`, which puts it inside
`sha256(prev_hash + canonical payload)`:

`contract.created`, `contract.activated`, `contract.amended`, `contract.terminated`,
`contract.renewed`, `contract.release`, `contract.unrelease`, `contract.release_refused`,
`contract.price_variance_approved`, `contract.price_variance_refused`, `contract.price_match_selected`,
`contract.alert_raised`.

The `after` payload of `contract.activated` carries `document_hash`, so the chain covers the identity
of the signed file and not only the row. An attacker who edits the PDF changes the file's hash without
changing the audit row, and `contract_document.sha256` no longer matches: a detectable state rather
than a silent one.

`audit_package` gains the contract as a component (code, supplier, period, value, remaining, document
hash), so the auditor's sealed bundle proves which agreement a purchase was made under. It must also
read approvals by `po.call_off_id`, or a contract order's bundle has no approvals at all.

### The purchase-to-pay rail

The rail is derived from documents (`p2p.derive_stage`), and a contract order has no RFQ, so today it
would show `rfq_sent`, `offers_received` and `under_approval` as reached and `record_stage` would
write them: a competition that never happened, rendered as history. That is the same fiction the
schema change exists to avoid, so it gets fixed in the read path too.

* `p2p.evidence` resolves the call-off and the contract, and reads the requisition from
  `call_off.pr_id`.
* `derive_stage` for a contract order never sets `rfq_sent` or `offers_received`. The rail is the
  same list minus those two, with `under_approval` reached from the call-off's approval.
* `record_stage` writes only stages `derive_stage` reports as reached, so a stage row cannot exist
  without evidence behind it.
* The frontend rail renders `stages()` per order rather than one global list.

## 10. API surface and permissions

```
GET    /contracts                         list, filter by status, supplier, expiring, owner
POST   /contracts                         create (draft)
GET    /contracts/{id}                    header, lines, compliance, ledger summary
PATCH  /contracts/{id}                    edit a draft only
POST   /contracts/{id}/documents          upload the signed paper
POST   /contracts/{id}/activate           human activation, requires a document hash
POST   /contracts/{id}/amend              a signed change (approval when it commits exposure)
POST   /contracts/{id}/terminate          reason mandatory
POST   /contracts/{id}/renew              creates the successor
GET    /contracts/{id}/ledger             the release history
GET    /contracts/{id}/call-offs
POST   /contracts/{id}/call-offs          raise a release (advisory ceiling check)
POST   /call-offs/{id}/approve            the DoA path, by default
POST   /call-offs/{id}/order              issues the purchase order and writes the release
POST   /call-offs/{id}/cancel             withdraws; nothing to unrelease until it was ordered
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
| `finance_approver` | read, variance decision, amendment approval |
| `auditor` | read only, including the ledger and documents |
| `admin` | no contract permission it does not hold through a business role. There is no administrator bypass, the rule `authority()` already states |

`contract:amend` drafts an amendment. It does not commit one: an amendment that raises the ceiling,
extends the period or widens the scope is a commitment and goes through the chain like everything
else.

## 11. Screens

| screen | what it must show |
|---|---|
| Contracts list | status, supplier, period, value, remaining, days to expiry, owner. Default sort: expiring first |
| Contract detail | header and frozen party names; lines with released against target; price agreements; call-offs and their orders; documents with hashes; the ledger; amendments with their approvals; the compliance panel; the audit trail for this contract |
| Price agreements | standalone rate cards, with the resolve tool: "what does this supplier charge for this item on this date" |
| Requisition | a contract picker showing the agreed price per line as it resolves, and, when a covered item does not match, the candidate picker from section 15 with "use this line" and "off contract with a reason" |
| Purchase order detail | a contract badge, the agreed price per line, the variance state, and a rail with no fabricated RFQ stages |
| Call-off detail | the ceiling check as it stood when raised, labelled "available now, not reserved", and the approval or the setting that skipped it |
| Approvals inbox | grouped by subject, so a call-off approval shows its contract and call-off codes and its own chain, not one unlabelled bucket shared with every other call-off in the tenant |
| Analytics | contract coverage: share of spend placed under an agreement, and off-contract spend by category. The number a procurement head opens with, and unlike the 12.5 percent column it is computable from documents |

Arabic labels go in `services/documents.py:LABELS` for anything printed, and in `src/i18n` for
screens, following the existing rule that a missing Arabic label is a visible gap in a test rather
than a silent English word in an Arabic document.

## 12. Migration, rollout, rollback

**Migration.** `0040_contracts`. Additive: nine tables, six nullable columns on three tables, one
backfilled column on `price_history`, two CHECK constraints, two partial or unique indexes. Nine new
RLS policies through the loop migration 0031 established; `contract_ledger`, `contract_amendment` and
`contract_alert_log` also lose UPDATE and DELETE for `procureai_app`, as `journal_line` and
`audit_log` did.

The one backfill is `price_history.item_key_norm`, and it exists because the alternative is a
comparison that silently returns nothing (section 15). `item_key` itself is untouched: it is the
observed string, and rewriting history is not this revision's job.

**Numbering.** This revision is 0040 because the pre-demo fixes take 0039 and land first. Its
`down_revision` literal still names `0038_audit_chain_unique` and is marked provisional; when the
fixes' revision id lands, one literal changes. Until then the two are siblings, and
`tests/test_migrations_graph.py` fails loudly on two heads rather than letting the collision reach a
merge.

**Row-level security count.** There are 79 tenant-scoped tables before this revision and 88 after.
The migrations contain 67 `CREATE POLICY` statements before this one and 68 after, because several
are created in loops over a table list. `tests/test_rls_policies.py` asserts at least 79, so the
catalogue sweep passes without touching the test, and every new table has a policy.

**Rollout.** Behind a flag, like accounting: `CONTRACTS_ENABLED` in `settings` plus a `contracts`
entry in `features.FEATURES`, router included conditionally in `build_api_router`. A pilot tenant that
does not use contracts must not see an empty module in the sidebar.

**Rollback.** `downgrade()` refuses when any purchase order carries `call_off_id`, because dropping
the columns would delete the only record of what those orders were bought under. The refusal is
deliberate and printed.

**Demo data.** Not in this revision. It needs two contracts (one framework with two call-offs, one
standalone rate card), one contract expiring inside its notice window, and one price agreement
lapsing before its contract. Seeding is a separate commit against `services/seed.py`.

## 13. What this design does not do

* **No signatures.** No e-signature integration, no signing flow. A human uploads the signed paper
  and records the reference.
* **No reverse auction, sealed envelopes or bidding rounds.** The next gap in the review, and it
  shares `offer` and `rfq` with this work.
* **No catalogue or punch-out.** A price agreement is not a catalogue: no browse screen, no images,
  no punch-out session. A catalogue item can later reference a `price_agreement_line`.
* **No index repricing.** `index_linked` records the reference and the base value; nothing
  recalculates.
* **No supplier scorecard input.** OTIF and invoice accuracy are the supplier-loop branch's work. The
  contract gives it one input it does not have today: promised against actual dates on a contracted
  line.
* **No multi-entity buying.** `buyer_entity` is a snapshot string, not a legal-entity table.
* **No item master.** Section 15 is what the design does instead, and it is a mitigation rather than
  a substitute.

## 14. The four decisions, as taken

Mo answered all four on 17 December: go with the Egyptian market default. Three assumptions held, one
flipped.

1. **Contract value is net of VAT.** Egyptian contracts are quoted net and VAT is applied on the
   invoice, so a net ceiling cannot have VAT silently consume remaining value. Consequence for the
   UI: every remaining-value figure states that it is net, next to the number, not in a footnote.
2. **A call-off goes through the delegation of authority, by default.** This flipped from the first
   draft. The buyer who can release against an agreement with no approval at all is the first control
   a CFO asks about. It stays configurable, because a group buying consumables at volume will want a
   release limit that skips the chain: `contract_calloff_auto_approve_below`, default 0.
3. **No automatic index repricing.** The field stays as a record of what a price was tied to.
4. **An expired contract lets an open order stand.** Only new releases are refused. Stopping a
   delivery mid-way to punish a date is the worse failure.

Still open, and smaller:

* **The value of the auto-approve threshold**, per tenant. 0 is the conservative reading and the one
  to ship.
* **Whether only one contract may be live per supplier per category.** Default: many, with
  `PRICE_AGREEMENT_AMBIGUOUS` refusing at resolution time. A hard rule would be a partial unique
  index.

## 15. When the item is covered and the match still fails

Section 4 can fail three ways, and each has a different right answer in the UI. This is where the
feature either earns trust or loses it: a buyer told "off contract" while looking at a contract that
plainly covers the item learns to distrust the module, and goes back to buying outside the system.

| outcome | what the system knows | what the buyer sees | what is recorded |
|---|---|---|---|
| matched on the item | the agreement has a line whose `item_key_norm` equals this line's | the agreed price, the agreement code and its expiry, no friction | `price_agreement_line_id`, `match_basis = item_exact` |
| matched on the category | no item line, but the agreement prices this category | the price, labelled a category rate, with the item key the agreement was actually struck on | `match_basis = category` |
| no match | nothing in the agreement covers this item or its category | a picker: the live agreements for this supplier and the nearest lines by name, each with unit price, uom and validity | a decision, either a chosen line or off-contract with a reason |

**The rule that makes it trustworthy: the system never converts "I could not match" into "off
contract" by itself.** Off-contract is a statement a human makes, it carries a reason, and it appears
on the compliance panel as off-contract spend. A silent fallback would be the same class of defect as
the hardcoded 12.5 percent savings column: a plausible number with nothing behind it.

### The key has to be the same key on both sides

The first draft assumed a normalised contract key would meet `price_history.item_key` in the middle.
The exact reason it did not, and the only version of it that survives a probe: `price_history` is
written from the first RFQ line's description truncated to 120 characters
(`services/extraction.py:646`) and compared by exact equality, so for a description of 120 characters
or fewer both orders compute from the identical string and always agree, punctuation or not. They
disagree only when the raw description is longer than 120 and normalising its first 120 characters
collapses it below 120, which pulls characters from beyond the cut under one order and not the other.
A doubled space shortens the text, so it can only matter past the cap; a unit written against the
number lengthens it, so it makes agreement more likely. Measured: a 178-character comma-separated
specification did not match before this change and does now, while a 125-character description and its
120-character prefix already agreed. Truncating first removes the disagreeing case.

The comparison returning empty reads as "no samples" rather than as an error, which is why the
failure would have been invisible.

So the key is normalised on both sides, and stored:

* `normalise_item_key` **lives in `services/numbers.py`, beside `normalize_uom`**, because it is the
  same kind of function and because it has to call `normalize_digits` first. It truncates the raw
  string to 120 characters, maps Arabic-Indic and Persian numerals to ASCII, casefolds, collapses
  every run of non-word characters to one space, splits a digit run from a letter run (so `12mm` and
  `12 mm` are the same key, and `B420D` and `b 420 d` are), then trims. **The numerals are not
  optional**: this product's default locale is `ar` and its whole parse path already accepts
  Arabic-Indic digits, so without that step `حديد ١٢ مم` and `حديد 12 مم` are different keys, and the
  miss is the same silent no-samples failure this section exists to fix, in the one place an Arabic
  buyer would hit first. The order of the rest matters only past the cap: for a description of 120 characters or fewer the two orders compute from
  the identical string and always agree. They disagree only when the raw description is longer than
  120 and normalising its first 120 characters collapses it below 120, which pulls characters from
  beyond the cut under one order and not the other;
* `price_history.item_key_norm` is added and backfilled in migration 0040;
* `contract_line` and `price_agreement_line` store `item_key_norm` and the unique tier constraint is
  on it;
* `services/extraction.py` writes `item_key_norm` when it writes `price_history` from now on, and
  `services/seed.py:_make_price_history` does too. The seed is not optional housekeeping: the demo
  tenant's rows are written by it, so without the change every contract price comparison on the demo
  data shows nothing, and the feature looks broken in front of the person who asked for it;
* `benchmark_price` keeps the raw key and is compared by exact equality. It is not part of this
  comparison: it is a market series, not a contract price. The design says so rather than implying
  one key shape covers all three tables;
* the build must add three tests: the migration's normaliser and the service's agree, a digits test,
  and a capped key never reported as `item_exact`. None exists yet: these are requirements on the
  build, not facts about the current head. **The digits test must not be a single Arabic pair.** One
  pair passes while the Persian range diverges, so the test compares the migration's translation
  table against `numbers.ARABIC_DIGITS` followed by `numbers.PERSIAN_DIGITS` over all twenty code
  points of both ranges, or feeds every character of both scripts through both normalisers. A test
  that checks one numeral checks one numeral.

`item_key` itself is kept everywhere as the string that was actually written. The normalised form is
a matching key, not a correction of what someone typed.

### The 120-character cap is now a matching rule, so it has to be handled

The three rules below are rows 16 to 18 of the register in section 4; the layer and the proving test
live there.

The cap predates this design: `price_history` truncates the description to 120 characters when it
writes it. What is new is what the cap now decides. Two hose assemblies identical to character 120,
one ending `grade 75` and one `grade 90`, produce the same normalised key. Under a naive design the
second cannot be stored on the rate card at the same tier, and whichever one is stored is applied to
the other as `item_exact`, with no human in the loop. That is a silent wrong price, which is the
defect class this whole document exists to prevent, and the first revision had no row for it in its
risk table.

Two mechanisms, both structural:

* `item_key_capped` (on `contract_line` and `price_agreement_line`; not on `price_history`, for the
  reason in the last bullet) records that the raw key was longer than the cap, so its normalised form
  is a truncation. **A capped key never
  produces `item_exact`.** It always goes to the picker as a candidate, whatever the similarity
  score, because a key that is a truncation is not an identifier.
* `raw_key_digest` (a digest of the **raw** string, on `price_agreement_line`, named so nobody
  computes it from the norm) is part of `uq_price_agreement_line_tier`, **and it is empty unless the
  key is capped**. Two descriptions that
  share a truncated key can therefore both exist, and resolution sees two candidates with different
  prices, which is `PRICE_AGREEMENT_AMBIGUOUS` and a pick. The condition is what keeps the duplicate
  protection the normaliser exists for: an unconditional digest would let `Rebar 12mm B420D` and
  `rebar, 12 mm b420d` normalise to one key, carry two digests, and both be stored, so the same item
  could enter a rate card twice from two replies or two imports at two prices. Empty unless capped
  gives both properties: truncated keys differ, everything else collides and is refused.
* **The cap is computed on the incoming description as well as read off the candidate.** A
  requisition line stores no key and no flag, so a long description whose first 120 characters equal a
  short agreement line's key would otherwise resolve as `item_exact` even though the input is a
  truncation. Resolution computes `item_key_capped(incoming)` and treats a capped input as a candidate
  for the picker whatever the stored row says.
* **`price_history` has no capped flag**, because it cannot have a true one: its `item_key` is already
  truncated to 120 characters when it is written, so the flag would be false for every historical row
  and the column would claim a capability it does not have. That table makes no exact-match decision,
  so nothing is lost.

What this costs: a rate card can hold two lines that look identical on screen up to 120 characters,
so the screen shows the full description and the tier, and the picker shows both candidates. What it
buys: the cap can never misprice without a human, and a rate card can describe two genuinely
different specifications that happen to share a prefix.

### What the picker shows

For a requisition line "Rebar 12mm B420D, 40 tons", when the item key does not match exactly:

* the live agreement, by name, with its expiry and its remaining value;
* candidate lines, best first, each with the item key as the agreement spells it, the unit price, the
  uom, the quantity tier and the validity window;
* for each candidate, the price this line would carry under it, including the tier the quantity
  falls into;
* two actions: **use this line**, or **mark off contract** with a mandatory reason.

Similarity uses trigram matching on `item_key_norm`. The extension and the index pattern already
exist for supplier name search (`ix_supplier_name_trgm`, migration 0011); on SQLite, where `pg_trgm`
does not exist, the fallback is a prefix match on the first two tokens. Candidates are suggestions,
never selections: the buyer picks, and the pick is audited (`contract.price_match_selected`) with the
candidate list, the chosen line and the actor. That audit row is the record an auditor asks for when a
contract price was applied to an item the contract does not literally name.

### The unit trap, and why the obvious answer is wrong

The second way a covered item fails: the agreement is priced per ton and the requisition is in
kilograms. The obvious answer is to convert through the factor table. That table is not what it
looks like. `numbers.unit_factor` reads a hardcoded `UNIT_TABLE` in which `pcs`, `box`, `set`, `bag`,
`roll` and `drum` are all 1, and `unit_conversion`, the table that looks like it holds real factors,
is seeded by bootstrap and read by nothing. So `drum` against `pcs`, `bag` against `box` and `set`
against `roll` all return 1.0 rather than `None`, and a comparison between them runs one to one with
no flag at all. Mass is the one dimension where the factors are real, which is exactly why the ton and
kilogram example looks safe and the box and drum case is not.

So resolution uses `numbers.unit_factor`, and then applies a plausibility rule: a factor of exactly 1
between two different units is not a conversion unless `unit_conversion` says so explicitly for that
pair. Where it does not, the line is `UOM_NOT_CONVERTIBLE` and both units are shown side by side
rather than compared. Where a factor exists and is plausible, the comparison runs and the converted
quantity is shown with its factor. `unit_conversion` is the override of record, and this design is
the first thing that reads it.

### What this does to the coverage number

A buyer's selection counts as on-contract, because a human asserted the price applies. An off-contract
mark is excluded from coverage and reported, with its reason and its buyer. Coverage is therefore a
statement about decisions people made, not about how well a string matched, which is the only version
of that number a procurement head can defend.
