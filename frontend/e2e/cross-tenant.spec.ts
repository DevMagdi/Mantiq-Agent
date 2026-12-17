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
    const list = await request.get("/api/v1/rfqs?page_size=100", {
      headers: { authorization: `Bearer ${nileToken}` },
    });
    expect(list.ok()).toBeTruthy();
    const foreignRows = (await list.json()).items as { id: string; code: string }[];
    const foreign = foreignRows[0] as { id: string; code: string };
    expect(foreign?.id).toBeTruthy();
    const foreignCodes = foreignRows.map((row) => row.code);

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
    const own = (await (await listResponse).json()) as {
      items: { id: string; code: string }[];
      total: number;
      page_size?: number;
    };

    // Not vacuous: the list has rows, and one of them carries the very code the old assertion
    // looked for. The collision is proven here rather than assumed, and the foreign id is not
    // among them.
    const ownCodes = own.items.map((item) => item.code);
    const ownCode = ownCodes[0];
    if (!ownCode) throw new Error("the second tenant's own RFQ list came back empty, so this proves nothing");
    // The collision is computed, not assumed. It used to assert that the second tenant owns the
    // first tenant's newest code, which is only true while the two tenants' sequences happen to
    // line up: nile accumulates RFQs from the other specs in the same serial run while e2e-two has
    // only its seeded rows. That is green today and breaks on a seed-size or spec-order change, and
    // when it breaks it reads like a tenant leak when it is not one.
    const shared = ownCodes.filter((code) => foreignCodes.includes(code));
    expect(
      shared,
      `the two tenants share no document code, so the assertion below proves nothing: ` +
        `nile has ${JSON.stringify(foreignCodes.slice(0, 4))}, e2e-two has ${JSON.stringify(ownCodes.slice(0, 4))}`,
    ).not.toHaveLength(0);
    expect(own.items.map((item) => item.id)).not.toContain(foreign.id);

    // The board is the view this page actually opens, and it loads its own endpoint: the row ids
    // are in that payload too, so a leak there is checked the same way rather than assumed absent.
    const board = (await (await boardResponse).json()) as { columns: Record<string, { id: string }[]> };
    const boardIds = Object.values(board.columns).flat().map((row) => row.id);
    expect(boardIds.length).toBeGreaterThan(0);
    expect(boardIds).not.toContain(foreign.id);

    // And the screen shows that list, not an empty shell: the second tenant's own row is on it.
    await expect(page.getByText(ownCode, { exact: false }).first()).toBeVisible();

    // The payload is not the screen. Every rendered row carries its own id (data-rfq-id), so the
    // absence can be asked of the DOM as well - which is the only thing that catches a row that
    // reaches the component without passing through this response: a cached query from the
    // previous tenant, a store keyed wrongly, a list merged from somewhere else. Every rendered
    // id must belong to the second tenant, and the foreign one must not be among them.
    const ownIds = own.items.map((item) => item.id);
    // The render checks below need the tenant to own at least one RFQ, or they would fail for the
    // wrong reason instead of proving anything; the seed and the CI job both create them.
    expect(ownIds.length).toBeGreaterThan(0);

    // `Page<RFQSummary>` carries a total beside the page, and every check above looks at ids: a
    // total that counted another tenant's rows would tell the buyer there is more than exists and
    // pass all of them. One page holds up to 100 rows, so a tenant that fits in one page must have
    // a total exactly equal to the rows it was given.
    const pageSize = own.page_size ?? 100;
    if (own.items.length >= pageSize) {
      throw new Error("the tenant's RFQ list fills a page, so its total cannot be compared to it");
    }
    expect(own.total).toBe(own.items.length);

    const renderedIds = async (selector: string) =>
      await page.locator(selector).evaluateAll((nodes) =>
        nodes.map((node) => node.getAttribute("data-rfq-id") ?? ""),
      );

    const boardRendered = await renderedIds("[data-rfq-id]");
    expect(boardRendered.length).toBeGreaterThan(0);
    expect(boardRendered).not.toContain(foreign.id);
    expect(boardRendered.filter((id) => !ownIds.includes(id))).toEqual([]);

    // The list view is a second render path - a table, not cards - and this spec never opened it.
    await page.getByRole("button", { name: "List view" }).click();
    await expect(page.locator("tbody tr[data-rfq-id]").first()).toBeVisible({ timeout: 15_000 });
    const tableRendered = await renderedIds("tbody tr[data-rfq-id]");
    expect(tableRendered.length).toBeGreaterThan(0);
    expect(tableRendered).not.toContain(foreign.id);
    expect(tableRendered.filter((id) => !ownIds.includes(id))).toEqual([]);

    // The New RFQ drawer loads two more tenant-owned lists. Neither carries an RFQ, so every check
    // above passes while a foreign requisition or supplier sits in that drawer.
    const requestsResponse = page.waitForResponse(
      (response) =>
        response.request().method() === "GET" && new URL(response.url()).pathname === "/api/v1/requests",
      { timeout: 30_000 },
    );
    const suppliersResponse = page.waitForResponse(
      (response) =>
        response.request().method() === "GET" && new URL(response.url()).pathname === "/api/v1/suppliers",
      { timeout: 30_000 },
    );
    await page.getByRole("button", { name: "New RFQ" }).click();
    await expect(page.getByRole("dialog")).toBeVisible();

    const ownRequests = (await (await requestsResponse).json()) as {
      items: { id: string; status: string }[];
    };
    const ownSuppliers = (await (await suppliersResponse).json()) as { items: { id: string }[] };
    expect(ownRequests.items.length).toBeGreaterThan(0);
    expect(ownSuppliers.items.length).toBeGreaterThan(0);
    const ownRequestIds = ownRequests.items.map((row) => row.id);
    const ownSupplierIds = ownSuppliers.items.map((row) => row.id);

    // What the first tenant owns, so "foreign" is a set and not one id that has to be guessed.
    const foreignRequests = (await (
      await request.get("/api/v1/requests?page_size=100", { headers: { authorization: `Bearer ${nileToken}` } })
    ).json()) as { items: { id: string }[] };
    const foreignSuppliers = (await (
      await request.get("/api/v1/suppliers?page_size=100", { headers: { authorization: `Bearer ${nileToken}` } })
    ).json()) as { items: { id: string }[] };
    const foreignRequestIds = foreignRequests.items.map((row) => row.id);
    const foreignSupplierIds = foreignSuppliers.items.map((row) => row.id);
    expect(foreignRequestIds.length).toBeGreaterThan(0);
    expect(foreignSupplierIds.length).toBeGreaterThan(0);
    expect(ownRequestIds.filter((id) => foreignRequestIds.includes(id))).toEqual([]);
    expect(ownSupplierIds.filter((id) => foreignSupplierIds.includes(id))).toEqual([]);

    // And the drawer renders those lists rather than an empty shell. The requisition picker shows
    // only requisitions in the ready state, so its rendered options are compared with that subset
    // of the payload, not with the whole of it; the supplier list renders every supplier it got.
    const readyCount = ownRequests.items.filter((row) => row.status === "ready").length;
    // Without a ready requisition the picker renders only its placeholder and the comparison below
    // is satisfied by an empty control. Fail loudly rather than pass vacuously.
    expect(
      readyCount,
      "the second tenant has no ready requisition, so the picker comparison proves nothing",
    ).toBeGreaterThan(0);
    const renderedRequests = await page.locator("#pr option").evaluateAll((nodes) =>
      nodes.map((node) => (node as HTMLOptionElement).value).filter((value) => value !== ""),
    );
    expect(renderedRequests.length).toBe(readyCount);
    expect(renderedRequests.filter((id) => !ownRequestIds.includes(id))).toEqual([]);

    const renderedSuppliers = await page.locator("[data-supplier-id]").evaluateAll((nodes) =>
      nodes.map((node) => node.getAttribute("data-supplier-id") ?? ""),
    );
    expect(renderedSuppliers.length).toBe(ownSupplierIds.length);
    expect(renderedSuppliers.filter((id) => !ownSupplierIds.includes(id))).toEqual([]);
  });
});
