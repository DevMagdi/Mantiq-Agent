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

    // And the second tenant's own RFQ list does not contain it either. Its code cannot prove that:
    // codes are allocated per tenant (app/services/common.py's next_code counts rows for one
    // tenant), so the second tenant owns an RFQ-2026-00003 of its own, with its own title and its
    // own id, and a text match on the code cannot tell the two rows apart - which is why the old
    // assertion here passed or failed on whichever code the first tenant's list returned first.
    // The id is what is unique across tenants, and this screen never renders it: the board is a
    // stack of buttons and the list view is a table of clickable rows, both navigating on click,
    // so no anchor carries a row's address. The proof is therefore the list this page's own
    // session received - which is also exactly what a cached query or a wrong tenant id would have
    // to get wrong in order to leak the row.
    const boardResponse = page.waitForResponse(
      (response) =>
        response.request().method() === "GET" && new URL(response.url()).pathname === "/api/v1/rfqs/board",
      { timeout: 30_000 },
    );
    const listResponse = page.waitForResponse(
      (response) =>
        response.request().method() === "GET" && new URL(response.url()).pathname === "/api/v1/rfqs",
      { timeout: 30_000 },
    );
    await page.goto("/rfqs");
    const own = (await (await listResponse).json()) as { items: { id: string; code: string }[] };

    // Not vacuous: the list has rows, and one of them carries the very code the old assertion
    // looked for. The collision is proven here rather than assumed, and the foreign id is not
    // among them.
    const ownCodes = own.items.map((item) => item.code);
    const ownCode = ownCodes[0];
    if (!ownCode) throw new Error("the second tenant's own RFQ list came back empty, so this proves nothing");
    expect(ownCodes).toContain(foreign.code);
    expect(own.items.map((item) => item.id)).not.toContain(foreign.id);

    // The board is the view this page actually opens, and it loads its own endpoint: the row ids
    // are in that payload too, so a leak there is checked the same way rather than assumed absent.
    const board = (await (await boardResponse).json()) as { columns: Record<string, { id: string }[]> };
    const boardIds = Object.values(board.columns).flat().map((row) => row.id);
    expect(boardIds.length).toBeGreaterThan(0);
    expect(boardIds).not.toContain(foreign.id);

    // And the screen shows that list, not an empty shell: the second tenant's own row is on it.
    await expect(page.getByText(ownCode, { exact: false }).first()).toBeVisible();
  });
});
