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
});
