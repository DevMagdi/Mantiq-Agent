import { expect, test } from "@playwright/test";

import { DEMO, login, openLanguage } from "./support/auth";
import { createReadyRequisition } from "./support/requisition";

/**
 * The sourcing leg: a requisition that is ready to source becomes an RFQ.
 *
 * Separate from journey.spec.ts because a single test has to finish inside one bash call here, and
 * the requester's leg alone is half of that budget. Both specs drive the product through the
 * interface; neither posts to the API.
 */

test.describe("sourcing", () => {
  // This fits its budget in CI: the whole four-spec browser job runs in about 3m40s on a hosted
  // runner with one worker, and this spec is one of the four. It was written when the suite ran
  // against a long-lived local database, where list screens carry every row from every earlier run
  // and the requisition lookup is slow enough to eat the spec's 100s - that is a property of the
  // machine, not of the flow, and it is why the deployed-stack job is the gate that counts.
  test("a ready requisition becomes an RFQ", async ({ page }) => {
    test.setTimeout(100_000);
    const consoleErrors: string[] = [];
    const refused: string[] = [];
    page.on("console", (message) => {
      if (message.type() === "error") consoleErrors.push(message.text());
    });
    // Name the request behind any refusal, so a 403 is a finding with an endpoint attached rather
    // than a console line.
    page.on("response", (response) => {
      if (response.status() === 403 || response.status() === 401) {
        refused.push(`${response.status()} ${response.request().method()} ${response.url()}`);
      }
    });

    const requisition = await createReadyRequisition(page);

    // A requester cannot source: the RFQ action is not offered to them, because they hold pr:create
    // and rfq:read but not rfq:create. Sourcing belongs to procurement, so the buyer takes over.
    await expect(page.getByRole("button", { name: "New RFQ" })).toHaveCount(0);
    await page.evaluate(() => {
      window.localStorage.clear();
      window.sessionStorage.clear();
    });
    await page.context().clearCookies();
    await login(page, DEMO.buyer);
    await openLanguage(page, "en");
    await page.goto("/requests");
    await page.getByRole("cell", { name: requisition }).first().click();

    // The toast from the last clarification sits over the footer for a few seconds and swallows the
    // click. A person waits for it to go, so does the test.
    await expect(page.getByRole("status")).toBeHidden({ timeout: 15_000 }).catch(() => undefined);

    // The drawer arrives with the requisition already chosen - the person is on its screen.
    await page.getByRole("button", { name: "New RFQ" }).click({ timeout: 15_000 });
    const drawer = page.locator("[role='dialog']").filter({ hasText: "New RFQ" }).first();
    await expect(drawer).toBeVisible({ timeout: 15_000 });

    const save = drawer.getByRole("button", { name: "Save", exact: true });
    // Save is disabled until the RFQ is valid: at least one supplier has to be chosen.
    await expect(save).toBeDisabled();
    await drawer.getByRole("checkbox").first().check();
    await expect(save).toBeEnabled({ timeout: 10_000 });
    await save.click();

    // The RFQ exists with a code of its own, and the drawer closes onto the board.
    await expect(page.getByText(/RFQ-\d{4}-\d+/).first()).toBeVisible({ timeout: 20_000 });
    expect(requisition).toMatch(/^PR-\d{4}-\d+$/);

    expect(consoleErrors, `console errors during sourcing; refused requests: ${refused.join(" | ")}`)
      .toEqual([]);
  });
});
