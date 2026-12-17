import { expect, test } from "@playwright/test";
import { DEMO, login, openLanguage } from "./support/auth";

test("probe: the RFQ detail screen", async ({ page }) => {
  test.setTimeout(80_000);
  await login(page, DEMO.buyer);
  await openLanguage(page, "en");
  await page.goto("/rfqs");
  await page.waitForTimeout(2500);
  const first = page.locator("[role='dialog']").first();
  await page.getByText(/RFQ-\d{4}-\d+/).first().click().catch(() => undefined);
  await page.waitForTimeout(2500);
  await expect(page.locator("#probe-not-here")).toBeVisible({ timeout: 1500 });
});
