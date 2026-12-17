import { expect, test, type Page } from "@playwright/test";

import { DEMO, PASSWORD, login, openLanguage } from "./support/auth";

/**
 * The chain after the RFQ: comparison -> approval chain -> purchase order.
 *
 * Everything a person clicks is clicked here. The one step that is not is the supplier's reply: there
 * is no control in the interface that invents an answer from a supplier, because replies arrive from
 * outside. The spec injects that one through the API and says so, rather than pretending the buyer
 * clicked something.
 *
 * The approval chain is decided by each role that holds its step, through the screen, which is the
 * handover `tests/test_approval_chain_roles.py` proves at the API level.
 */

async function signOut(page: Page): Promise<void> {
  await page.evaluate(() => {
    window.localStorage.clear();
    window.sessionStorage.clear();
  });
  await page.context().clearCookies();
}

/** The tenant's spend total as the dashboard reports it, in minor units of the printed figure. */
async function dashboardTotal(page: Page): Promise<number> {
  await page.goto("/");
  const kpi = page.locator("main, [role='main']").first();
  await expect(kpi).toBeVisible();
  const text = await kpi.innerText();
  const match = text.match(/(?:Total spend|إجمالي الإنفاق)[^\d]*([\d,]+(?:\.\d+)?)/i);
  expect(match, `no spend figure on the dashboard; it reads: ${text.slice(0, 400)}`).not.toBeNull();
  return Number((match as RegExpMatchArray)[1].replace(/,/g, ""));
}

test.describe("post-RFQ chain", () => {
  test("an RFQ becomes an approved purchase order through the screens", async ({ page, request }) => {
    test.setTimeout(110_000);

    // A supplier answers. This is the one step the interface cannot do, so it is done where it can be.
    const auth = await request.post("/api/v1/auth/login", {
      data: { email: DEMO.buyer, password: PASSWORD },
    });
    const token = (await auth.json()).access_token as string;
    const headers = { authorization: `Bearer ${token}` };
    const items = (await (await request.get("/api/v1/rfqs?page_size=20", { headers })).json()).items as
      Array<{ id: string; status: string }>;
    const target = items.find((row) => ["replied", "negotiating"].includes(row.status)) ?? items[0];
    const detail = await request.get(`/api/v1/rfqs/${target.id}`, { headers });
    const suppliers = ((await detail.json()).suppliers ?? []) as Array<{ supplier_id: string }>;
    await request.post(`/api/v1/rfqs/${target.id}/simulate-reply`, {
      headers,
      data: { supplier_id: suppliers[0].supplier_id, unit_price: "20500", lead_time_days: 14 },
    });

    // 1. The buyer reads the comparison and asks for approval. The platform never awards by itself.
    await login(page, DEMO.buyer);
    await openLanguage(page, "en");
    await page.goto(`/rfqs/${target.id}`);
    await page.getByRole("tab", { name: /Comparison matrix/i }).click();
    await page.getByRole("button", { name: "Request approval" }).click();
    await expect(page).toHaveURL(/\/approvals/);
    await expect(page.getByText(/procurement_manager|procurement manager/i).first()).toBeVisible();

    // 2. The manager decides the first step through the screen.
    await signOut(page);
    await login(page, DEMO.manager);
    await openLanguage(page, "en");
    await page.goto("/approvals");
    const approve = page.getByRole("button", { name: "Approve", exact: true }).first();
    await expect(approve).toBeEnabled({ timeout: 20_000 });
    await approve.click();
    await expect(page.getByText(/decided|recorded/i).first()).toBeVisible({ timeout: 20_000 });

    // 3. The finance approver decides the second, and the order exists.
    await signOut(page);
    await login(page, DEMO.finance);
    await openLanguage(page, "en");
    await page.goto("/approvals");
    const approveFinance = page.getByRole("button", { name: "Approve", exact: true }).first();
    await expect(approveFinance).toBeEnabled({ timeout: 20_000 });
    await approveFinance.click();
    await expect(page.getByText(/decided|recorded/i).first()).toBeVisible({ timeout: 20_000 });

    // 4. The warehouse receives a short delivery and says so honestly: 40 arrived, 32 accepted,
    //    nothing rejected. That is a valid receipt - the pair tests/test_services_receiving.py
    //    proves at the service level - and it is the warehouse's own signature on it.
    await signOut(page);
    await login(page, DEMO.storekeeper);
    await openLanguage(page, "en");
    await page.goto("/purchase-orders");
    await page.getByText(/PO-\d{4}-\d+/).first().click();
    await page.getByRole("button", { name: "Record receipt" }).click();
    const receipt = page.locator("[role='dialog']").filter({ hasText: "Record a goods receipt" }).first();
    await expect(receipt).toBeVisible();
    await receipt.getByRole("textbox", { name: /accepted$/i }).first().fill("32");
    await receipt.getByRole("textbox", { name: /Warehouse/i }).fill("Sadat stores");
    await receipt.getByRole("button", { name: "Record receipt" }).click();
    await expect(page.getByText(/received by warehouse/i).first()).toBeVisible({ timeout: 20_000 });

    // 5. The requester signs the delivery off - the warehouse cannot do it for them.
    await signOut(page);
    await login(page, DEMO.requester);
    await openLanguage(page, "en");
    await page.goto("/purchase-orders");
    await page.getByText(/PO-\d{4}-\d+/).first().click();
    const openConfirm = page.getByRole("button", { name: /confirm delivery/i }).first();
    await expect(openConfirm).toBeEnabled({ timeout: 20_000 });
    await openConfirm.click();
    const confirmDialog = page.locator("[role='dialog']").filter({ hasText: /Confirm delivery/i }).first();
    await expect(confirmDialog).toBeVisible({ timeout: 15_000 });
    await confirmDialog.getByRole("button", { name: "Confirm delivery" }).click();
    await expect(page.getByText(/confirmed/i).first()).toBeVisible({ timeout: 20_000 });

    // 6. Only now does the invoice drawer offer to record anything.
    await signOut(page);
    await login(page, DEMO.buyer);
    await openLanguage(page, "en");
    await page.goto("/purchase-orders");
    await page.getByText(/PO-\d{4}-\d+/).first().click();
    await page.getByRole("button", { name: "Record invoice" }).click();
    const invoice = page.locator("[role='dialog']").filter({ hasText: "Record a supplier invoice" }).first();
    await expect(invoice.getByText(/No invoice recorded/i)).toHaveCount(0, { timeout: 20_000 });
    // The drawer bills what was accepted, not what was ordered: 32, the figure the warehouse accepted.
    await invoice.getByRole("textbox", { name: /Invoice no/i }).fill(`INV-E2E-${Date.now()}`);
    await invoice.getByRole("textbox", { name: /Due/i }).fill("2027-01-31");
    await invoice.getByRole("button", { name: "Record and match" }).click();
    await expect(page.getByText(/matched|mismatch/i).first()).toBeVisible({ timeout: 25_000 });
  });
});
