import { expect, type Page } from "@playwright/test";

import { DEMO, login, openLanguage } from "./auth";

/**
 * A requisition created the way a requester creates one: typed in plain language, coded against a
 * budget, its clarifications answered, and submitted.
 *
 * Shared by the journey specs so each of them starts from a real requisition without repeating the
 * intake screen. Returns the requisition code so a caller can follow the same document through the
 * rest of its life.
 */

export const REQUEST_TEXT =
  "We need 40 tonnes of reinforcing steel bar, 12mm, delivered to the 6th of October plant " +
  "before the end of the month. Grade B500B. Last order was from Nile Steel Works.";

export async function createReadyRequisition(page: Page): Promise<string> {
  await login(page, DEMO.requester);
  await openLanguage(page, "en");
  await page.goto("/requests");
  await page.getByRole("button", { name: "New request" }).first().click();
  await page.locator("#intake-text").fill(REQUEST_TEXT);
  await page.getByRole("button", { name: /Analyse request/i }).click();

  const detail = page.locator("[role='dialog']").first();
  await expect(detail).toContainText(/PR-\d{4}-\d+/, { timeout: 30_000 });
  const code = (await detail.getByRole("heading", { level: 2 }).first().innerText()).trim();

  // The screen says a request that is not coded is never checked against a budget, so a person
  // codes it before submitting.
  await page.getByRole("combobox", { name: "Cost centre" }).selectOption({ index: 1 });
  await page.getByRole("combobox", { name: "Category" }).selectOption({ label: "Steel & Rebar" });
  await page.getByRole("button", { name: "Save coding" }).click();

  // Answer the clarifications. Waiving the last open question is what makes the requisition ready:
  // the submit button disappears and the footer offers "New RFQ" instead.
  for (let guard = 0; guard < 5; guard += 1) {
    const answer = page.getByPlaceholder(/Answer|answer/).first();
    if ((await answer.count()) === 0) break;
    await answer.fill("40 t, 12 mm, grade B500B, needed by the 28th");
    await page.getByRole("button", { name: "Save", exact: true }).first().click();
    await page.waitForTimeout(250);
  }
  const submit = page.getByRole("button", { name: /Submit to create RFQ/i });
  if ((await submit.count()) > 0 && (await submit.isEnabled())) await submit.click();
  // Ready to source. The requester does not get the RFQ action - sourcing belongs to procurement -
  // so the state is what this asserts, not the button.
  await expect(detail).toContainText(/Ready/i, { timeout: 20_000 });
  return code;
}
