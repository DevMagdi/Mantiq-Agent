# Supplier performance: what each number means

This is the plain-words companion to `backend/app/services/supplier_performance.py`. It exists because
a procurement head will ask "how is this computed?" in the first five minutes of a demo, and because a
supplier will eventually dispute a score. Both questions are answered from this page and from the audit
chain, not from memory.

## What was broken

Supplier quality was a field somebody typed. Nothing in the system moved it when a delivery went
wrong: the requester could reject a delivery at inspection and the supplier's quality score did not
change, while the receipt that recorded the rejection sat in the database. On-time delivery and
invoice accuracy were not measured at all, and a supplier's score was a running average that never
forgot a bad year.

The data was always there — goods receipts with received, accepted and rejected quantities; purchase
orders with amounts and dates; invoices with a recorded three-way match. What was missing was the
arithmetic and the period.

## The three measured metrics

Every figure is computed from stored rows. No model output, no estimate, no typed-in number reaches a
score.

### 1. Quality — acceptance rate

> Accepted quantity ÷ delivered quantity, over every goods receipt in the period that the requesting
> team confirmed or rejected.

* A receipt **rejected at inspection** counts its whole delivered quantity as *not accepted*, because
  the goods went back to the supplier. It is not enough to know the warehouse booked them in.
* It is **quantity weighted**. Rejecting 1 unit out of 1,000 is a 99.9% delivery; rejecting 1 out of 1
  is 0%. Averaging the two receipts as percentages would report 50% for both events, which is why the
  average is taken over quantities and not over receipts.
* A receipt still waiting for the requester's confirmation is **not** counted: nothing has been
  judged yet.

Worked example: 100 units delivered and accepted, then 50 delivered of which 40 accepted and 10
rejected → (100 + 40) ÷ (100 + 50) = **93.33**.

### 2. OTIF — on time in full

Measured per purchase order, over the orders whose **promised date** falls in the period:

* **In full**: the accepted quantity covers the ordered quantity on every line. A delivery of 60 of
  100 units is not in full even if it arrived early.
* **On time**: the receipt that *completed* the order arrived on or before the promised date plus the
  grace period (default **0 days**).
* OTIF = orders that were both ÷ orders measured.

Where the promised date comes from:

1. the **offer's lead time** at the moment the order was issued (the commitment the order was placed
   on), or
2. the **ETA recorded at dispatch** when the buyer was told the goods shipped, if no lead time was
   quoted.

An order with **no promised date is reported as unmeasured**, never assumed on time. Counting it as a
miss would punish the buyer for a missing date; counting it as on time would invent a promise nobody
made. The scorecard shows that count separately.

A partially delivered order that is still short past its promise counts as a miss.

**Which orders belong to the period.** An order is measured when its promised date falls inside the
period *or* it was completed inside it. The second half matters: an order promised for next week that
arrived complete today has been delivered, and leaving it out would show a buyer "0 orders measured"
while the delivery sat in the same period. The three combinations behave like this:

| Promise | Completed | Counted as |
| --- | --- | --- |
| inside the period | inside the period, by the promise | on time, in full |
| inside the period | not by the promise (or not at all) | a miss — late, or not in full |
| outside the period (already passed) | inside the period | **late**, not unmeasured: the promise was missed and the evidence is here |
| outside the period (in the future) | inside the period, before the promise | **on time**: an early complete delivery is not a failure |

An order completed and promised both outside the period is not in this period's figures at all.

### 3. Invoice accuracy

> Invoices whose three-way match (purchase order ↔ confirmed receipt ↔ invoice) came out clean ÷
> invoices measured, for the supplier's invoices dated in the period.

A mismatch is any of: a unit price beyond the tenant's tolerance (0.5% by default), an invoiced
quantity beyond what was confirmed received, a currency or total mismatch, or billing before anything
was confirmed received. The scorecard counts the issue codes, so a buyer sees *how* the supplier was
wrong, not just that it was.

An invoice that was never matched is excluded and counted separately: it is not evidence either way.

### 4. The composite score

> The weighted mean of the metrics that have data, renormalised over those metrics.

Default weights: **quality 0.40, OTIF 0.40, invoice accuracy 0.20**.

Renormalising matters: a supplier with no invoices yet is scored on quality and OTIF alone rather than
being treated as if it had failed every invoice. With no data at all the composite is **null**, not
zero — "we have not bought from them yet" is not the same statement as "they are terrible".

Worked example: quality 90, OTIF 100, no invoices → (90 × 0.4 + 100 × 0.4) ÷ 0.8 = **95**.

## Configuration

Per tenant, in `tenant.settings["supplier_performance"]`:

| Key | Default | Meaning |
| --- | --- | --- |
| `weights.quality` | `0.40` | Weight of quality in the composite |
| `weights.otif` | `0.40` | Weight of OTIF in the composite |
| `weights.invoice_accuracy` | `0.20` | Weight of invoice accuracy in the composite |
| `on_time_grace_days` | `0` | Days of lateness still counted as on time |
| `live_window_days` | `365` | Trailing window for the live quality rating |
| `report_window_days` | `180` | Default period when a scorecard is opened without one |

A weight that is not a positive number is ignored and the default applies: dropping a metric out of
the composite is a decision an administrator makes explicitly, not something a typo should do.

## The loop: what moves the number

When the requester confirms or rejects a delivery, the supplier's measured quality is recomputed over
the trailing window and written into the rating that supplier selection reads. The change is recorded
in the audit hash chain as `supplier.performance.recomputed`, with the receipt count, the accepted and
delivered quantities, and the quality before and after.

So the chain of evidence for any number is: the receipt the warehouse booked, the confirmation or
rejection the requester signed, the recompute the audit row records.

## Periodic review

A review judges a **period**, not a lifetime. Recording one stores the metric snapshot the reviewer
saw (so the record still explains itself when newer receipts arrive), the reviewer, the decision
(`approved`, `watch`, `probation`, `suspended`, `no_change`) and the notes. The period's quality figure
is applied to the supplier at the same time, and `supplier.review.recorded` goes into the audit chain.

One review per supplier per period: a second attempt for the same period is refused and names the
existing review, so two buyers cannot quietly record different verdicts for the same quarter.

A review never changes a supplier's status. Suspending or blacklisting a supplier stays a separate,
named human action — a performance number is evidence, not an automatic penalty.

## The manual override

A buyer can still put a human judgement in front of the measured figure, because there are facts the
data does not hold: a certified line that has since restarted, a one-off failure already remedied.

The override is **not** a silent replacement:

* it needs a reason of at least 8 characters;
* it is stored beside the measured value (`rating_quality_override` next to `rating_quality_derived`)
  with the actor, the reason and the timestamp;
* it is written to the audit chain as `supplier.quality.overridden`, and clearing it as
  `supplier.quality.override_cleared`;
* the scorecard reports which number is in force and where it came from (`override`, `receipts` or
  `manual`), and keeps showing the measured figure next to it.

A measured delivery never overwrites an override in force; it updates the measured value, which stays
visible for comparison.

## What this deliberately does not do

* **It does not score price or responsiveness.** Those come from the quote stage (`rate_from_outcomes`)
  and are blended separately; quality is a delivery fact and mixing the two is how the original defect
  hid.
* **It does not change supplier status.** No automatic blacklisting from a score.
* **It does not include a supplier-facing dispute workflow.** The audit chain and the scorecard's
  evidence counts are the record a buyer shows a supplier today.
* **It does not backfill history.** A period before the feature shipped shows what the stored receipts
  support; there is no invented data.

## Where to look in the code

| Concern | Location |
| --- | --- |
| Metric arithmetic, scorecard, review, override | `backend/app/services/supplier_performance.py` |
| The loop (recompute on confirmation/rejection) | `backend/app/services/receiving.py` (`confirm_receipt`) |
| Promised date at issue | `backend/app/services/po.py` (`create_po_for_offer`) |
| Promised date at dispatch | `backend/app/services/receiving.py` (`mark_in_transit`) |
| API | `backend/app/api/v1/intake.py` (`/suppliers/{id}/scorecard`, `/reviews`, `/quality-override`) |
| Storage | migration `0041_supplier_performance`, parented on `0040_contracts` |
| Screen | `frontend/src/components/SupplierPerformancePanel.tsx` |

## What an independent review changed

Six defects were found against the first head, and all six are fixed here. They are recorded because
each one is a way the number could have been quoted wrongly.

1. **A score is only presented when the period supports it.** One receipt of one unit used to read as a
   confident 100 — and a new supplier is exactly a supplier with one receipt. The composite is now
   withheld below a stated floor (default **3 measured orders and 2 receipts**), returns null with the
   counts, and every scorecard carries an `evidence` block: per metric the event count, the period, and
   a sentence a procurement head can read ("Based on 3 orders, 2 receipts and 1 invoice over 90 days").
   The counts are the answer below the floor, not a percentage.
1b. **The floor applies to the live rating too.** The rating a buyer sees on the supplier card, the
   list sort and agent ranking is computed by the same module, so it obeys the same floor: a single
   accepted delivery no longer writes 100 there while the scorecard withholds it. The floor is a count
   floor and it is a low one — three small orders clear it — but three orders is a record, and one bolt
   is not.
1c. **Billed before confirmation is reported, not punished.** The normal order of events is goods,
   invoice, then the requester's confirmation days later. An invoice whose *first* match was
   "incomplete" is counted as `invoices_billed_before_confirmation` and left out of the accuracy figure,
   because a supplier being prompt is not a supplier being wrong.
2. **OTIF's blind spot is visible.** Orders in the period with no promised date are reported as missing
   data in the evidence block and in the sentence, not renormalised away: a missing promise is
   something the buyer can fix by recording one at issue. The promise itself now cannot be moved after
   a partial receipt — a fresh ETA on a partly delivered order is refused, because it would turn a late
   order into an on-time one — and an ETA that becomes the baseline is written to the audit chain as
   `po.promise.recorded`.
3. **A periodic review does not overwrite the live measured rating.** It records the period's figure
   and the arithmetic behind it; applying a period figure to the live rating goes through the override,
   which needs a name and a reason. A review over a period with no evidence is refused outright: a
   verdict over nothing is the cheapest way to bury a bad quarter.
4. **Clearing an override cannot leave the cleared number in force.** It falls back to the measured
   value, else the last rating that was not an override, else zero.
5. **Invoice accuracy reads the first match, not the latest run.** The outcome of the first three-way
   match is stored once, in the same transaction that produced it (`supplier_invoice.first_match_status`),
   so approval re-running the match cannot erase "billed before anything was received".
6. **Voided invoices are excluded** and counted separately — unless the invoice was *mismatched when it
   arrived*. Bill wrong, get it voided, reissue correctly, and the metric still sees the error: a void is
   administrative, not an eraser. The ETA rule has the same shape: an ETA recorded at dispatch is the
   promise only when nothing has been booked against the order yet, and that write is audited
   (`po.promise.recorded`) so the defence for the one legitimate case is on the record.

Two residuals accepted on the record, so nobody reads them as oversights: the issue breakdown is read
from the latest match run while the outcome comes from the first, which only drifts if a tenant's price
tolerance changes between runs; and **below the floor the live quality does not move at all**, so a
supplier whose only evidence is one rejected delivery keeps its previous rating rather than dropping.
That is deliberate — one delivery is not a rating — but it means an unchanged score beside a rejection
is "not enough evidence to move it", not "nothing happened".

Two smaller notes: the review decision (`approved`, `watch`, `probation`, `suspended`) is recorded and
shown but read by nothing — it does not suspend a supplier, which stays a separate named action — and
`POST /suppliers/{id}/ratings` now returns 422 for a quality value without a reason, which is a
deliberate tightening of that endpoint's contract.
