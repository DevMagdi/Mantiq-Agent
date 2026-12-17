import { expect, test } from "@playwright/test";
import { readFileSync } from "node:fs";

import { DEMO, login, trackConsoleErrors, openLanguage } from "./support/auth";

/**
 * The verification drawer must let a buyer finish a reply the pipeline refused to turn into an offer.
 *
 * Fixtures: `backend/scripts/seed_drawer_fixture.py` replays a mixed-currency reply ("Unit price USD
 * 430 per ton (about 21,000 EGP at today's rate)") twice, so each test starts from an extraction
 * that is CURRENCY_AMBIGUOUS with no offer. This is an RTL-first product, so every state of the
 * drawer is checked in Arabic as well as English.
 */
const seeded = JSON.parse(
  readFileSync(new URL("./.seeded-rfq.json", import.meta.url), "utf8"),
) as { fixtures: Array<{ rfq_id: string; extraction_id: string }> };
const fixtures = seeded.fixtures;
if (fixtures.length < 2) throw new Error("seed_drawer_fixture.py must write two fixtures");
const [arabicFixture, englishFixture] = fixtures as [
  { rfq_id: string; extraction_id: string },
  { rfq_id: string; extraction_id: string },
];

/** No raw API code may reach a buyer: every issue renders as a sentence, in both languages. */
const SCREAMING_SNAKE = /\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b/;

async function openDrawer(page: import("@playwright/test").Page, rfqId: string): Promise<void> {
  await page.goto(`/rfqs/${rfqId}`);
  await page.getByRole("tab", { name: /human verification|مراجعة بشرية/i }).click();
  await page.getByRole("button", { name: /confirm|تأكيد/i }).first().click();
  await expect(page.getByRole("dialog")).toBeVisible();
}

/** The app shell must not scroll sideways, in either direction. */
async function expectNoHorizontalOverflow(page: import("@playwright/test").Page): Promise<void> {
  const overflow = await page.evaluate(() => ({
    scroll: document.documentElement.scrollWidth,
    client: document.documentElement.clientWidth,
  }));
  expect(overflow.scroll, `horizontal overflow: ${overflow.scroll} > ${overflow.client}`)
    .toBeLessThanOrEqual(overflow.client);
}

test("the drawer renders right-to-left in Arabic with the currency undecided", async ({ page }) => {
  const errors = trackConsoleErrors(page);
  await login(page, DEMO.buyer);
  await openLanguage(page, "ar");
  await openDrawer(page, arabicFixture.rfq_id);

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

  // The issues read as sentences, not as API codes, and the shell does not scroll sideways.
  await expect(drawer).not.toContainText(SCREAMING_SNAKE);
  await expect(drawer).toContainText("أكثر من عملة في نفس الرد");
  await expectNoHorizontalOverflow(page);

  await page.screenshot({ path: "/downloads/drawer-ar.png", fullPage: true });
  expect(errors, "console errors on the Arabic drawer").toEqual([]);
});

test("the drawer sets price and currency in one action", async ({ page }) => {
  const errors = trackConsoleErrors(page);
  await login(page, DEMO.buyer);
  await openLanguage(page, "en");
  await openDrawer(page, englishFixture.rfq_id);

  const drawer = page.getByRole("dialog");
  const priceRow = page.locator("tr").filter({ has: page.getByLabel("Unit price", { exact: true }) });
  await expect(priceRow).toBeVisible();
  await expect(drawer).not.toContainText(SCREAMING_SNAKE);
  await expectNoHorizontalOverflow(page);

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
  const drawerBox = await drawer.boundingBox();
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
  await expect(drawer).not.toContainText("CURRENCY_AMBIGUOUS");
  await expect(drawer).not.toContainText(SCREAMING_SNAKE);

  await page.screenshot({ path: "/downloads/drawer-after.png", fullPage: true });
  expect(errors, "console errors in the drawer flow").toEqual([]);
});

test("the settled drawer reads correctly in Arabic too", async ({ page }) => {
  const errors = trackConsoleErrors(page);
  await login(page, DEMO.buyer);
  await openLanguage(page, "ar");
  // Same extraction the previous test just confirmed: price 430 USD, currency decided by a human.
  await openDrawer(page, englishFixture.rfq_id);

  const drawer = page.getByRole("dialog");
  const priceRow = drawer.locator("tr").filter({ has: page.getByLabel("سعر الوحدة") });
  await expect(priceRow).toBeVisible();
  await expect(priceRow).toContainText("USD");
  await expect(priceRow.getByLabel("العملة")).toHaveCount(0);
  await expect(drawer).not.toContainText(SCREAMING_SNAKE);
  await expectNoHorizontalOverflow(page);

  await page.screenshot({ path: "/downloads/drawer-ar-settled.png", fullPage: true });
  expect(errors, "console errors on the settled Arabic drawer").toEqual([]);
});
