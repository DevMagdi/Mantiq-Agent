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
  test("a ready requisition becomes an RFQ", async ({ page }) => {
    test.setTimeout(50_000);
    const consoleErrors: string[] = [];
    page.on("console", (message) => {
      if (message.type() === "error") consoleErrors.push(message.text());
    });

    const requisition = await createReadyRequisition(page);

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

    expect(consoleErrors, "console errors during sourcing").toEqual([]);
  });
});
