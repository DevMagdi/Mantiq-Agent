import { expect, test } from "@playwright/test";
import { readFileSync } from "node:fs";

import { DEMO, login, trackConsoleErrors, useLanguage } from "./support/auth";

/**
 * The verification drawer must let a buyer finish a reply the pipeline refused to turn into an offer.
 *
 * Fixture: `scripts/seed_drawer_fixture.py` replays a mixed-currency reply ("Unit price USD 430 per
 * ton (about 21,000 EGP at today's rate)") so the extraction is CURRENCY_AMBIGUOUS with no offer.
 * The buyer then sets the price AND the currency in one action, and the offer appears.
 */
const seeded = JSON.parse(
  readFileSync(new URL("./.seeded-rfq.json", import.meta.url), "utf8"),
) as { rfq_id: string; extraction_id: string };

test("the drawer sets price and currency in one action", async ({ page }) => {
  const errors = trackConsoleErrors(page);
  await login(page, DEMO.buyer);
  await useLanguage(page, "en");
  await page.goto(`/rfqs/${seeded.rfq_id}`);

  await page.getByRole("tab", { name: /human verification/i }).click();
  await page.getByRole("button", { name: /^confirm$/i }).first().click();

  const priceRow = page.locator("tr").filter({ has: page.getByLabel("Unit price", { exact: true }) });
  await expect(priceRow).toBeVisible();

  // The currency choice sits on the price row: one action sets both numbers.
  const currencySelect = priceRow.getByLabel("Currency");
  await expect(currencySelect).toBeVisible();
  // The parser's guess is what was ambiguous, so nothing is preselected.
  await expect(currencySelect).toHaveValue("");
  await expect(currencySelect.locator("option")).toHaveText(["—", "USD", "EGP"]);
  // And the row cannot be confirmed until the human chooses.
  await expect(priceRow.getByRole("button", { name: /^confirm$/i })).toBeDisabled();

  await page.screenshot({ path: "/downloads/drawer-before.png", fullPage: true });

  await currencySelect.selectOption("USD");
  await priceRow.getByLabel("Unit price", { exact: true }).fill("430");

  const [response] = await Promise.all([
    page.waitForResponse((r) => /\/fields\/[^/]+\/verify$/.test(r.url()) && r.request().method() === "POST"),
    priceRow.getByRole("button", { name: /^confirm$/i }).click(),
  ]);
  expect(response.status()).toBe(200);
  const body = (await response.json()) as { offer_id: string | null; value: string };
  expect(body.value).toBe("430");
  expect(body.offer_id, "verifying the price must create the offer").toBeTruthy();

  await page.screenshot({ path: "/downloads/drawer-after.png", fullPage: true });

  // The drawer shows the human's decision: the currency is theirs, verified, and the ambiguity
  // block is gone. The offer row itself (currency, subtotal, created_by) is asserted by the backend
  // suite; `offer_id` above is the server saying the offer exists.
  const drawer = page.getByRole("dialog");
  await expect(drawer).not.toContainText("CURRENCY_AMBIGUOUS");
  await expect(drawer.locator("tr").filter({ hasText: "USD" }).first()).toBeVisible();

  expect(errors, "console errors in the drawer flow").toEqual([]);
});
