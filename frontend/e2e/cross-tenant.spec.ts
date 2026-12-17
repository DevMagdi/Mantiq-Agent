import { expect, test } from "@playwright/test";

import { DEMO, PASSWORD, login, openLanguage } from "./support/auth";

/**
 * One tenant cannot see another's documents, from a browser.
 *
 * The API proves this 35 ways already, and that is not the same thing: the UI is where a wrong
 * tenant id gets passed, where a cached query serves the previous tenant's rows, and where a 404 is
 * rendered as an empty screen rather than an error. This signs in as a second tenant's manager and
 * asks for a first tenant's RFQ by its id - the exact URL a leaked link would produce.
 *
 * Needs the second tenant to exist and be seeded (the CI job and scripts/local_e2e.sh do that).
 */

const SECOND_TENANT_EMAIL = "manager@e2e-two.example.com";

test.describe("tenant isolation in the browser", () => {
  test("a second tenant cannot open the first tenant's RFQ", async ({ page, request }) => {
    test.setTimeout(90_000);

    // A first-tenant RFQ: its id, and the code that must never appear on the second tenant's screen.
    const nileLogin = await request.post("/api/v1/auth/login", {
      data: { email: DEMO.buyer, password: PASSWORD },
    });
    expect(nileLogin.ok()).toBeTruthy();
    const nileToken = (await nileLogin.json()).access_token as string;
    const list = await request.get("/api/v1/rfqs?page_size=1", {
      headers: { authorization: `Bearer ${nileToken}` },
    });
    expect(list.ok()).toBeTruthy();
    const foreign = (await list.json()).items[0] as { id: string; code: string };
    expect(foreign?.id).toBeTruthy();

    // The second tenant's manager signs in through the real form.
    await login(page, SECOND_TENANT_EMAIL);
    await openLanguage(page, "en");

    const consoleErrors: string[] = [];
    page.on("console", (message) => {
      if (message.type() === "error") consoleErrors.push(message.text());
    });

    await page.goto(`/rfqs/${foreign.id}`);
    await expect(page.locator("main, [role='main']").first()).toBeVisible();

    // The document is refused: its code never appears, and the screen says it is not found rather
    // than rendering an empty shell that looks like a slow load.
    await expect(page.getByText(foreign.code, { exact: false })).toHaveCount(0);
    await expect(page.getByText(/not found|no longer|لا يوجد|غير موجود/i).first())
      .toBeVisible({ timeout: 15_000 });

    // And the second tenant's own RFQ list does not contain it either. The row's address is what
    // proves that, not its code: codes are allocated per tenant (next_code counts rows for one
    // tenant), so the second tenant has an RFQ-2026-00001 of its own and a text match on the code
    // cannot tell the two apart. This assertion passed for months on luck - whichever code the
    // first tenant's list happened to return first.
    await page.goto("/rfqs");
    await expect(page.locator(`a[href*="${foreign.id}"]`)).toHaveCount(0);
  });
});
