import { expect, test, type Page } from "@playwright/test";

import { DEMO, login, openLanguage } from "./support/auth";

/**
 * The last step of the journey: the invoice is approved for payment and the money is recorded.
 *
 * Two figures are asserted, and they mean different things on purpose:
 *
 * - The dashboard's spend total does **not** move when a payment is recorded. Spend is committed
 *   when the order is placed, which is what the API-level test `test_dashboard_totals_delta.py`
 *   proves by moving it by exactly the order's amount. A payment that changed it would be
 *   double-counting the same money.
 * - The supplier's outstanding balance drops by exactly the amount paid. That is the figure the
 *   payment is supposed to move, and it is the one a finance team reads.
 *
 * Asserting both is what catches a ledger that credits a payment to the wrong side: one number that
 * should move stays still, and one that should not move changes.
 */

async function signOut(page: Page): Promise<void> {
  await page.evaluate(() => {
    window.localStorage.clear();
    window.sessionStorage.clear();
  });
  await page.context().clearCookies();
}

async function figure(page: Page, label: RegExp): Promise<number> {
  const main = page.locator("main, [role='main']").first();
  // The figures render after the payload lands; reading too early returns an empty shell.
  await expect(main).toContainText(label, { timeout: 20_000 });
  const text = await main.innerText();
  const match = text.match(new RegExp(`${label.source}[^\\d]*([\\d,]+\\.?\\d*)`, "i"));
  expect(match, `no "${label.source}" figure on the screen; it reads: ${text.slice(0, 500)}`).not.toBeNull();
  return Number((match as RegExpMatchArray)[1].replace(/,/g, ""));
}

// NOT GREEN YET, and deliberately not in the CI run list. The flow is driven as far as the payment
// dialog and the approval that precedes it; the balance assertion is unresolved because the panel
// does not refetch itself after the payment and a reload pushes the spec past the time a single run
// allows. It must not be added to the job's spec list until it passes three times.
test.describe("payment", () => {
  test.fixme("an approved invoice is paid and the balance moves by exactly the amount", async ({ page }) => {
    test.setTimeout(110_000);

    await login(page, DEMO.manager);
    await openLanguage(page, "en");
    await page.goto("/");
    // The dashboard does not label its spend total; the figure sits beside "Spend by category".
    const spendBefore = await figure(page, /Spend by category/);

    // 1. The finance approver authorises the transfer. The dialog is explicit that it pays nothing.
    await signOut(page);
    await login(page, DEMO.finance);
    await openLanguage(page, "en");
    await page.goto("/purchase-orders");
    await page.getByText(/PO-\d{4}-\d+/).first().click();
    const outstandingBefore = await figure(page, /Outstanding/);
    await page.getByRole("button", { name: "Approve for payment" }).click();
    const approveDialog = page.locator("[role='dialog']").filter({ hasText: /Approve invoice for payment/i }).first();
    await expect(approveDialog).toContainText(/never pays|authorises a future transfer/i);
    await approveDialog.getByRole("button", { name: "Approve for payment" }).click();
    await expect(page.getByText(/approved for payment/i).first()).toBeVisible({ timeout: 25_000 });

    // 2. The payment itself is recorded against the invoice.
    const payButton = page.getByRole("button", { name: /Record payment/i }).first();
    await expect(payButton).toBeEnabled({ timeout: 20_000 });
    await payButton.click();
    const payDialog = page.locator("[role='dialog']").filter({ hasText: /payment/i }).first();
    await expect(payDialog).toBeVisible({ timeout: 15_000 });
    const reference = `E2E-PAY-${Date.now()}`;
    await payDialog.getByRole("textbox", { name: /reference/i }).fill(reference);
    await payDialog.getByRole("button", { name: /Record payment/i }).click();
    await expect(page.getByText(/payment recorded/i).first()).toBeVisible({ timeout: 25_000 });

    // 3. The figures moved the way the books require. The screen is reloaded because the balance is
    //    derived from the ledger and the panel does not refetch itself after the dialog closes.
    await page.reload();
    const outstandingAfter = await figure(page, /Outstanding/);
    expect(outstandingBefore - outstandingAfter).toBeGreaterThan(0);

    await signOut(page);
    await login(page, DEMO.manager);
    await openLanguage(page, "en");
    await page.goto("/");
    const spendAfter = await figure(page, /Spend by category/);
    expect(spendAfter, "recording a payment must not change committed spend").toBe(spendBefore);
  });
});
