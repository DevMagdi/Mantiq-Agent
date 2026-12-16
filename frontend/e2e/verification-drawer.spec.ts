import { expect, test } from "@playwright/test";
import { readFileSync } from "node:fs";

import { DEMO, login, trackConsoleErrors, useLanguage } from "./support/auth";

/**
 * The verification drawer must let a buyer finish a reply the pipeline refused to turn into an offer.
 *
 * Fixture: `backend/scripts/seed_drawer_fixture.py` replays a mixed-currency reply ("Unit price USD
 * 430 per ton (about 21,000 EGP at today's rate)") so the extraction is CURRENCY_AMBIGUOUS with no
 * offer. The buyer then sets the price AND the currency in one action, and the offer appears.
 *
 * The Arabic test runs first, while the extraction is still undecided, because this is an RTL-first
 * product and the decision UI is the screen that has to read correctly mirrored.
 */
const seeded = JSON.parse(
  readFileSync(new URL("./.seeded-rfq.json", import.meta.url), "utf8"),
) as { rfq_id: string; extraction_id: string };

async function openDrawer(page: import("@playwright/test").Page): Promise<void> {
  await page.goto(`/rfqs/${seeded.rfq_id}`);
  await page.getByRole("tab", { name: /human verification|مراجعة بشرية/i }).click();
  await page.getByRole("button", { name: /confirm|تأكيد/i }).first().click();
  await expect(page.getByRole("dialog")).toBeVisible();
}

test("the drawer renders right-to-left in Arabic with the currency undecided", async ({ page }) => {
  const errors = trackConsoleErrors(page);
  await login(page, DEMO.buyer);
  await useLanguage(page, "ar");
  await openDrawer(page);

  await expect(page.locator("html")).toHaveAttribute("dir", "rtl");
  const drawer = page.getByRole("dialog");
  // The drawer is anchored to the inline-end edge, which in RTL is the left of the viewport.
  const box = await drawer.boundingBox();
  expect(box, "the drawer has a box").toBeTruthy();
  expect(box!.x).toBeLessThan(200);

  // Field labels are translated by the drawer itself, so the Arabic screen has no English rows.
  const priceRow = drawer.locator("tr").filter({ has: page.getByLabel("سعر الوحدة") });
  await expect(priceRow).toBeVisible();
  await expect(priceRow.getByLabel("العملة")).toBeVisible();
  await expect(priceRow.getByRole("button", { name: /تأكيد/ })).toBeDisabled();
  await expect(drawer).toContainText("العملات المذكورة");

  await page.screenshot({ path: "/downloads/drawer-ar.png", fullPage: true });
  expect(errors, "console errors on the Arabic drawer").toEqual([]);
});

test("the drawer sets price and currency in one action", async ({ page }) => {
  const errors = trackConsoleErrors(page);
  await login(page, DEMO.buyer);
  await useLanguage(page, "en");
  await openDrawer(page);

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

  // A toast must never touch the drawer at all: it used to sit on the footer's Confirm, and the
  // close button is the other thing a bottom/top-end placement covers.
  const toast = page.locator('[role="status"] > div').first();
  await expect(toast).toBeVisible();
  const toastBox = await toast.boundingBox();
  const drawerBox = await page.getByRole("dialog").boundingBox();
  expect(toastBox && drawerBox).toBeTruthy();
  const overlaps = !(
    toastBox!.x + toastBox!.width <= drawerBox!.x ||
    drawerBox!.x + drawerBox!.width <= toastBox!.x ||
    toastBox!.y + toastBox!.height <= drawerBox!.y ||
    drawerBox!.y + drawerBox!.height <= toastBox!.y
  );
  expect(overlaps, "a toast must never overlap the drawer").toBe(false);

  // Once confirmed the currency is settled: no live select, the decision is shown as text.
  await expect(priceRow.getByLabel("Currency")).toHaveCount(0);
  await expect(priceRow).toContainText("USD");
  await expect(page.getByRole("dialog")).not.toContainText("CURRENCY_AMBIGUOUS");

  await page.screenshot({ path: "/downloads/drawer-after.png", fullPage: true });
  expect(errors, "console errors in the drawer flow").toEqual([]);
});
