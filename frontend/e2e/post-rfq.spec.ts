import { mkdirSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { expect, test, type APIRequestContext, type Page } from "@playwright/test";

import { DEMO, PASSWORD, login, openLanguage } from "./support/auth";
import { createReadyRequisition } from "./support/requisition";

// The settled state of the payment, captured on every run rather than only when something fails.
// A green run that leaves nothing to look at is a run nobody can review.
const SHOTS = new URL("../test-results/screens/", import.meta.url);
mkdirSync(SHOTS, { recursive: true });
const shot = (name: string): string => fileURLToPath(new URL(name, SHOTS));

/**
 * The chain after the RFQ: comparison -> approval chain -> purchase order.
 *
 * Everything a person clicks is clicked here. The one step that is not is the supplier's reply: there
 * is no control in the interface that invents an answer from a supplier, because replies arrive from
 * outside. The spec injects that one through the API and says so, rather than pretending the buyer
 * clicked something.
 *
 * The approval chain is decided by each role that holds its step, through the screen, which is the
 * handover `tests/test_approval_chain_roles.py` proves at the API level.
 *
 * It runs on to the money: finance approves the invoice for payment, records the payment, and the
 * supplier's balance drops by the invoice where it stands - no reload, no trip to another screen and
 * back. Two figures are asserted against each other at the end, and they mean different things:
 * spend moves when the order is placed (by the order's amount, which is what
 * tests/test_dashboard_totals_delta.py proves) and does not move when the money is paid. A ledger
 * that credited the payment to the wrong side would move one and not the other.
 *
 * The whole chain lives in one spec because every step needs the order the step before it produced.
 * A separate payment spec has to find a payable invoice in the seed, and once one run has paid it,
 * the next run finds none.
 */

async function signOut(page: Page): Promise<void> {
  await page.evaluate(() => {
    window.localStorage.clear();
    window.sessionStorage.clear();
  });
  await page.context().clearCookies();
}

/** The tenant's spend total as the dashboard reports it, in minor units of the printed figure. */
async function dashboardTotal(page: Page): Promise<number> {
  await page.goto("/");
  const kpi = page.locator("main, [role='main']").first();
  await expect(kpi).toBeVisible();
  // The dashboard paints its shell before the payload lands, so the card is waited for by name.
  await expect(kpi).toContainText(/Spend by category|الإنفاق حسب الفئة/, { timeout: 20_000 });
  const text = await kpi.innerText();
  // The tenant's spend total is the figure in that card's header, and the figure now carries its own
  // label: "Committed" ("ملتزم به"), because the number is committed spend rather than cash out. Read
  // it from that label. Reading the first number after the card's title stopped working when the
  // header gained a period subtitle: the first number there is the period ("Last 90 days"), not money.
  const match = text.match(/(?:Committed|ملتزم به)[^\d]*([\d,]+(?:\.\d+)?)/i);
  expect(match, `no spend figure on the dashboard; it reads: ${text.slice(0, 400)}`).not.toBeNull();
  return Number(((match as RegExpMatchArray)[1] ?? "").replace(/,/g, ""));
}

/**
 * One figure from the supplier balance card, by its own label.
 *
 * The label is its own paragraph and the figure is the next one, so the value is read as the
 * label's next sibling. Reading the whole page and taking the first number after the word
 * "Outstanding" finds any other panel that happens to use the word first.
 */
async function balanceFigure(page: Page, label: string): Promise<number> {
  const value = page
    .locator("main p, [role='main'] p")
    .filter({ hasText: new RegExp(`^${label}$`) })
    .first()
    .locator("xpath=following-sibling::p[1]");
  await expect(value, `no "${label}" figure on the screen`).toBeVisible({ timeout: 20_000 });
  const text = await value.innerText();
  const match = text.match(/([\d,]+\.?\d*)/);
  expect(match, `"${label}" reads "${text}", which has no figure in it`).not.toBeNull();
  return Number(((match as RegExpMatchArray)[1] ?? "").replace(/,/g, ""));
}

/** A bearer token for the demo buyer, for the two steps the interface cannot do. */
async function buyerHeaders(request: APIRequestContext): Promise<{ authorization: string }> {
  const auth = await request.post("/api/v1/auth/login", {
    data: { email: DEMO.buyer, password: PASSWORD },
  });
  const token = (await auth.json()).access_token as string;
  return { authorization: `Bearer ${token}` };
}

/** The buyer turns a requisition into an RFQ through the drawer and opens it. Returns its id. */
async function newRfqFrom(page: Page, requisition: string): Promise<string> {
  await page.goto("/requests");
  await page.getByRole("cell", { name: requisition }).first().click();
  // The toast from the last clarification sits over the footer and swallows the click.
  await expect(page.getByRole("status")).toBeHidden({ timeout: 15_000 }).catch(() => undefined);
  await page.getByRole("button", { name: "New RFQ" }).click({ timeout: 15_000 });
  const drawer = page.locator("[role='dialog']").filter({ hasText: "New RFQ" }).first();
  await expect(drawer).toBeVisible({ timeout: 15_000 });
  await drawer.getByRole("checkbox").first().check();
  await drawer.getByRole("button", { name: "Save", exact: true }).click();
  await expect(page.getByText(/RFQ-\d{4}-\d+/).first()).toBeVisible({ timeout: 20_000 });
  await page.getByText(/RFQ-\d{4}-\d+/).first().click();
  await expect(page).toHaveURL(/\/rfqs\/[^/]+/);
  const rfqId = (page.url().split("/rfqs/")[1] ?? "").split(/[?#]/)[0] ?? "";
  expect(rfqId, "the new RFQ has no id in its address").toBeTruthy();
  return rfqId;
}

/**
 * A supplier answers. This is the one step the interface cannot do, so it is done where it can be:
 * replies arrive from outside, and there is no control that invents one.
 */
async function supplierAnswers(request: APIRequestContext, rfqId: string): Promise<void> {
  const headers = await buyerHeaders(request);
  const detail = await request.get(`/api/v1/rfqs/${rfqId}`, { headers });
  const suppliers = ((await detail.json()).suppliers ?? []) as Array<{ supplier_id: string }>;
  const supplierId = suppliers[0]?.supplier_id;
  if (!supplierId) throw new Error(`RFQ ${rfqId} has no invited supplier to answer`);
  const answered = await request.post(`/api/v1/rfqs/${rfqId}/simulate-reply`, {
    headers,
    data: { supplier_id: supplierId, unit_price: "20500", lead_time_days: 14 },
  });
  expect(answered.ok(), `the reply was not accepted: ${answered.status()}`).toBeTruthy();
}

test.describe("post-RFQ chain", () => {
  test("an RFQ becomes a paid purchase order through the screens", async ({ page, request }) => {
    // CI measured 150s as too tight for this chain on a hosted runner: the first attempt ran out of
    // budget inside the receipt drawer. 260s covers the requisition and RFQ legs this spec now
    // builds for itself as well.
    test.setTimeout(260_000);

    // 0. This spec builds its own requisition and its own RFQ. It used to answer whichever seeded
    //    RFQ was still open, which made a retry unsafe: the first attempt consumed the only open
    //    RFQ, so the retry found no approval to decide and failed on a button that was not there.
    //    On a fresh database the first attempt is the only attempt, so the spec has to own its data.
    const requisition = await createReadyRequisition(page);
    await signOut(page);

    // 1. The buyer turns that requisition into an RFQ.
    await login(page, DEMO.buyer);
    await openLanguage(page, "en");
    const spendBefore = await dashboardTotal(page);
    const rfqId = await newRfqFrom(page, requisition);

    // Nothing has been quoted yet, so the screen must not say the request is ready to award. The
    // comparison tab's own count is the proof that the payload landed before the absence is read.
    await expect(page.getByRole("tab", { name: /Comparison matrix \(0\)/ })).toBeVisible({ timeout: 20_000 });
    await expect(page.getByRole("button", { name: "Ready to award" })).toHaveCount(0);

    await supplierAnswers(request, rfqId);

    // 2. The buyer reaches the award from the Details screen. The action is a claim about this RFQ
    //    and a move to the comparison - it starts no approval chain of its own.
    await page.goto(`/rfqs/${rfqId}`);
    const ready = page.getByRole("button", { name: "Ready to award" });
    await expect(ready).toBeVisible({ timeout: 20_000 });
    await ready.click();
    await expect(page.getByRole("tab", { name: /Comparison matrix/i })).toHaveAttribute(
      "aria-selected", "true",
    );
    // The chain itself is still the comparison's own Request approval: the platform never awards by
    // itself, and the new action did not become a second way to ask.
    await page.getByRole("button", { name: "Request approval" }).click();
    await expect(page).toHaveURL(/\/approvals/);
    await expect(page.getByText(/procurement_manager|procurement manager/i).first()).toBeVisible();

    // 2. The manager decides the first step through the screen.
    await signOut(page);
    await login(page, DEMO.manager);
    await openLanguage(page, "en");
    await page.goto("/approvals");
    const approve = page.getByRole("button", { name: "Approve", exact: true }).first();
    await expect(approve).toBeEnabled({ timeout: 20_000 });
    await approve.click();
    await expect(page.getByText(/decided|recorded/i).first()).toBeVisible({ timeout: 20_000 });

    // 3. The finance approver decides the second, and the order exists.
    await signOut(page);
    await login(page, DEMO.finance);
    await openLanguage(page, "en");
    await page.goto("/approvals");
    const approveFinance = page.getByRole("button", { name: "Approve", exact: true }).first();
    await expect(approveFinance).toBeEnabled({ timeout: 20_000 });
    await approveFinance.click();
    await expect(page.getByText(/decided|recorded/i).first()).toBeVisible({ timeout: 20_000 });

    // 4. The warehouse receives a short delivery and says so honestly: 40 arrived, 32 accepted,
    //    nothing rejected. That is a valid receipt - the pair tests/test_services_receiving.py
    //    proves at the service level - and it is the warehouse's own signature on it.
    await signOut(page);
    await login(page, DEMO.storekeeper);
    await openLanguage(page, "en");
    await page.goto("/purchase-orders");
    // The rest of the run follows this order by its own address. "The first row" is the newest order
    // in the list, which is not necessarily the one this run just approved.
    const poHref = await page.getByRole("link", { name: /PO-\d{4}-\d+/ }).first().getAttribute("href");
    expect(poHref, "the approved order is not in the list").toBeTruthy();
    await page.goto(poHref as string);
    await page.getByRole("button", { name: "Record receipt" }).click();
    const receipt = page.locator("[role='dialog']").filter({ hasText: "Record a goods receipt" }).first();
    await expect(receipt).toBeVisible();
    await receipt.getByRole("textbox", { name: /accepted$/i }).first().fill("32");
    await receipt.getByRole("textbox", { name: /Warehouse/i }).fill("Sadat stores");
    await receipt.getByRole("button", { name: "Record receipt" }).click();
    await expect(page.getByText(/received by warehouse/i).first()).toBeVisible({ timeout: 20_000 });

    // 5. The requester signs the delivery off - the warehouse cannot do it for them.
    await signOut(page);
    await login(page, DEMO.requester);
    await openLanguage(page, "en");
    await page.goto(poHref as string);
    const openConfirm = page.getByRole("button", { name: /confirm delivery/i }).first();
    await expect(openConfirm).toBeEnabled({ timeout: 20_000 });
    await openConfirm.click();
    const confirmDialog = page.locator("[role='dialog']").filter({ hasText: /Confirm delivery/i }).first();
    await expect(confirmDialog).toBeVisible({ timeout: 15_000 });
    await confirmDialog.getByRole("button", { name: "Confirm delivery" }).click();
    await expect(page.getByText(/confirmed/i).first()).toBeVisible({ timeout: 20_000 });

    // 6. Only now does the invoice drawer offer to record anything.
    await signOut(page);
    await login(page, DEMO.buyer);
    await openLanguage(page, "en");
    // The request has been awarded and is closed, so the claim it carried is no longer true: the
    // same buyer who saw "Ready to award" an hour ago must not see it on a finished RFQ.
    await page.goto(`/rfqs/${rfqId}`);
    await expect(page.getByRole("tab", { name: /Comparison matrix/i })).toBeVisible({ timeout: 20_000 });
    await expect(page.getByRole("button", { name: "Ready to award" })).toHaveCount(0);
    await page.goto(poHref as string);
    await page.getByRole("button", { name: "Record invoice" }).click();
    const invoice = page.locator("[role='dialog']").filter({ hasText: "Record a supplier invoice" }).first();
    await expect(invoice.getByText(/No invoice recorded/i)).toHaveCount(0, { timeout: 20_000 });
    // The drawer bills what was accepted, not what was ordered: 32, the figure the warehouse accepted.
    await invoice.getByRole("textbox", { name: /Invoice no/i }).fill(`INV-E2E-${Date.now()}`);
    await invoice.getByRole("textbox", { name: /Due/i }).fill("2027-01-31");
    await invoice.getByRole("button", { name: "Record and match" }).click();
    await expect(page.getByText(/matched|mismatch/i).first()).toBeVisible({ timeout: 25_000 });

    // Spend is committed when the order is placed, so the total moves here - by the order's own
    // amount - and stays put when the money is later paid.
    const spendAfterOrder = await dashboardTotal(page);
    expect(spendAfterOrder - spendBefore, "placing the order did not move the spend total")
      .toBeGreaterThan(0);

    // 7. Finance authorises the transfer and then records it. The approval authorises a future
    //    transfer; it moves no money, and the payment is a separate booking against the invoice.
    await signOut(page);
    await login(page, DEMO.finance);
    await openLanguage(page, "en");
    await page.goto(poHref as string);
    // The ledger debit is posted when the invoice is approved for payment, not when it is recorded,
    // so the debt this payment settles only exists from here on.
    await page.getByRole("button", { name: "Approve for payment" }).click();
    const approveForPayment = page.locator("[role='dialog']").filter({ hasText: /Approve invoice for payment/i }).first();
    await expect(approveForPayment).toContainText(/never pays|authorises a future transfer/i);
    await approveForPayment.getByRole("button", { name: "Approve for payment" }).click();
    await expect(page.getByText(/approved for payment/i).first()).toBeVisible({ timeout: 25_000 });
    const outstandingApproved = await balanceFigure(page, "Outstanding");
    expect(outstandingApproved, "the approved invoice did not appear in the supplier's balance")
      .toBeGreaterThan(0);

    const payButton = page.getByRole("button", { name: /Record payment/i }).first();
    await expect(payButton).toBeEnabled({ timeout: 20_000 });
    await payButton.click();
    const payDialog = page.locator("[role='dialog']").filter({ hasText: /payment/i }).first();
    await expect(payDialog).toBeVisible({ timeout: 15_000 });
    await payDialog.getByRole("textbox", { name: /reference/i }).fill(`E2E-PAY-${Date.now()}`);
    await payDialog.getByRole("button", { name: /Record payment/i }).click();
    await expect(page.getByText(/payment recorded/i).first()).toBeVisible({ timeout: 25_000 });

    // 8. The balance panel is the purchase-order query, which the payment's onDone invalidates. It
    //    has to show the new figure where it stands: no reload, no trip to another screen and back.
    //    A balance that needs a manual refresh is stale data after a mutation, and the person
    //    reading it is reading yesterday's debt.
    await page.screenshot({ path: shot("payment-recorded.png"), fullPage: true });
    const outstandingAfter = await balanceFigure(page, "Outstanding");
    expect(outstandingAfter, `outstanding ${outstandingApproved} -> ${outstandingAfter}`)
      .toBeLessThan(outstandingApproved);
    expect(outstandingAfter, "a payment of the whole invoice left a balance behind").toBe(0);

    // 9. Spend does not move when the money is paid. It was committed when the order was placed,
    //    which is what tests/test_dashboard_totals_delta.py proves at the API. A payment that moved
    //    it would count the same money twice, so the two figures are asserted against each other.
    expect(await dashboardTotal(page), "recording the payment moved the spend total").toBe(spendAfterOrder);
  });

  /**
   * The other entry path, on its own request: the comparison tab and the Request approval on it.
   *
   * The new Details action was added in front of this, and a shortcut that quietly replaced the
   * surface underneath it would be worse than no shortcut: the comparison is where the evidence the
   * approver reads lives, and this is the path that has always led there. It gets its own RFQ so a
   * failure here cannot be the award above having already closed the request it ran on.
   */
  test("the comparison tab's own Request approval still starts the chain", async ({ page, request }) => {
    test.setTimeout(200_000);

    const requisition = await createReadyRequisition(page);
    await signOut(page);

    await login(page, DEMO.buyer);
    await openLanguage(page, "en");
    const rfqId = await newRfqFrom(page, requisition);
    await supplierAnswers(request, rfqId);

    await page.goto(`/rfqs/${rfqId}`);
    await expect(page.getByRole("button", { name: "Ready to award" })).toBeVisible({ timeout: 20_000 });

    // The path that existed before the shortcut: the tab, then the tab's own button.
    await page.getByRole("tab", { name: /Comparison matrix/i }).click();
    await expect(page.getByRole("tab", { name: /Comparison matrix/i })).toHaveAttribute(
      "aria-selected", "true",
    );
    await page.getByRole("button", { name: "Request approval" }).click();
    await expect(page).toHaveURL(/\/approvals/);
    await expect(page.getByText(/procurement_manager|procurement manager/i).first()).toBeVisible();
  });
});
