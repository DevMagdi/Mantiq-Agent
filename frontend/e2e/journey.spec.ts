import { expect, test } from "@playwright/test";

import { DEMO, login, useLanguage } from "./support/auth";

/**
 * One continuous journey through the interface, the way a person would do it.
 *
 * This spec covers the first leg: the requester's side, from a plain-language need to a requisition
 * that is coded, clarified and ready to source. The sourcing leg (RFQ, offers, award, approval,
 * purchase order, invoice, payment, and the dashboard totals that must agree with them) is the next
 * one and does not exist yet - see docs/E2E.md.
 *
 * The other specs each prove one screen mounts. This one proves the screens hand work to each other:
 * a request typed in by a requester becomes a requisition, is submitted, waits for a human decision,
 * and the decision moves it on. Every step is a click in the product, not a call to the API, so a
 * screen that posts the wrong body or reads the wrong field fails here and nowhere else.
 *
 * The journey runs in English so the assertions name what a person reads rather than an i18n key.
 */

const REQUEST_TEXT =
  "We need 40 tonnes of reinforcing steel bar, 12mm, delivered to the 6th of October plant " +
  "before the end of the month. Grade B500B. Last order was from Nile Steel Works.";


/** The requester's leg, up to a requisition that is ready to source. Returns its code. */
async function createReadyRequisition(page: import("@playwright/test").Page): Promise<string> {
  await login(page, DEMO.requester);
  await useLanguage(page, "en");
  await page.goto("/requests");
  await page.getByRole("button", { name: "New request" }).first().click();
  await page.locator("#intake-text").fill(REQUEST_TEXT);
  await page.getByRole("button", { name: /Analyse request/i }).click();

  const detail = page.locator("[role='dialog']").first();
  await expect(detail).toContainText(/PR-\d{4}-\d+/, { timeout: 30_000 });
  const code = (await detail.getByRole("heading", { level: 2 }).first().innerText()).trim();

  await page.getByRole("combobox", { name: "Cost centre" }).selectOption({ index: 1 });
  await page.getByRole("combobox", { name: "Category" }).selectOption({ label: "Steel & Rebar" });
  await page.getByRole("button", { name: "Save coding" }).click();

  for (let guard = 0; guard < 5; guard += 1) {
    const answer = page.getByPlaceholder(/Answer|answer/).first();
    if ((await answer.count()) === 0) break;
    await answer.fill("40 t, 12 mm, grade B500B, needed by the 28th");
    await page.getByRole("button", { name: "Save", exact: true }).first().click();
    await page.waitForTimeout(250);
  }
  const submit = page.getByRole("button", { name: /Submit to create RFQ/i });
  if ((await submit.count()) > 0 && (await submit.isEnabled())) await submit.click();
  await expect(page.getByRole("button", { name: "New RFQ" })).toBeVisible({ timeout: 20_000 });
  return code;
}

test.describe("procurement journey", () => {
  test("a requester turns a typed need into a requisition ready to source", async ({ page }) => {
    test.setTimeout(100_000);
    const consoleErrors: string[] = [];
    page.on("console", (message) => {
      if (message.type() === "error") consoleErrors.push(message.text());
    });

    await login(page, DEMO.requester);
    await useLanguage(page, "en");

    // 1. The requester types what they need; the platform reads it into lines.
    await page.goto("/requests");
    await page.getByRole("button", { name: "New request" }).first().click();
    await page.locator("#intake-text").fill(REQUEST_TEXT);
    await page.getByRole("button", { name: /Analyse request/i }).click();

    // The drawer closes and the new requisition is selected: a code of its own, and a total.
    const detail = page.locator("main, [role='main']").first();
    await expect(detail).toContainText(/REQ-|PR-/, { timeout: 30_000 });
    await expect(detail).not.toContainText(/Something went wrong|حدث خطأ/i);

    // 2. Budget coding: the screen says a request that is not coded is never checked against a
    //    budget, so a person codes it before submitting.
    await page.getByRole("combobox", { name: "Cost centre" }).selectOption({ index: 1 });
    await page.getByRole("combobox", { name: "Category" }).selectOption({ label: "Steel & Rebar" });
    await page.getByRole("button", { name: "Save coding" }).click();

    // 3. Answer the clarifications the way a requester would, then submit.
    for (let guard = 0; guard < 5; guard += 1) {
      const answer = page.getByPlaceholder(/Answer|answer/).first();
      if ((await answer.count()) === 0) break;
      await answer.fill("40 t, 12 mm, grade B500B, needed by the 28th");
      await page.getByRole("button", { name: "Save", exact: true }).first().click();
      await page.waitForTimeout(250);
    }

    const submit = page.getByRole("button", { name: /Submit to create RFQ/i });
    if ((await submit.count()) > 0 && (await submit.isEnabled())) {
      await submit.click();
      await expect(page.getByText(/Request submitted/i)).toBeVisible({ timeout: 20_000 });
    }
    // Whether it submitted on the last answer or on the button, it must now be ready to source.
    await expect(page.getByRole("button", { name: "New RFQ" })).toBeVisible({ timeout: 20_000 });

    expect(consoleErrors, "console errors during the journey").toEqual([]);
  });

  // Unfinished, and deliberately not pretending otherwise: the drawer opens and the supplier list
  // renders (docs/E2E.md records its fields), but this spec has not yet been driven to a saved RFQ
  // against the real stack, so it would be an assertion written from reading code rather than from
  // watching the product. It stays skipped until it has been run and seen green.
  test.fixme("the requisition becomes an RFQ sent to suppliers", async ({ page }) => {
    test.setTimeout(100_000);
    await createReadyRequisition(page);

    // The RFQ drawer wants a deadline, a negotiation mode and at least one supplier before it will save.
    await page.getByRole("button", { name: "New RFQ" }).click();
    const drawer = page.locator("[role='dialog']").filter({ hasText: "New RFQ" }).first();
    await expect(drawer).toBeVisible({ timeout: 15_000 });
    await drawer.getByRole("checkbox").first().check();
    const save = drawer.getByRole("button", { name: "Save", exact: true });
    await expect(save).toBeEnabled({ timeout: 10_000 });
    await save.click();

    // The board now holds an RFQ in Draft with a code of its own.
    await expect(page.getByText(/RFQ-\d{4}-\d+/).first()).toBeVisible({ timeout: 20_000 });
  });
});
