import { expect, test, type Page } from "@playwright/test";

import { DEMO, login, trackConsoleErrors } from "./support/auth";

/**
 * The Integrations screen, as an operator uses it.
 *
 * These specs never invent credentials: the "save" cases use a deliberately incomplete
 * configuration, because the assertion that matters is that the screen reports the truth
 * (`Error` + the missing field names) instead of a green badge. A run against a stack that has real
 * vendor credentials can extend the same helpers to assert `Live` after a successful probe.
 */
async function openIntegrations(page: Page): Promise<void> {
  await page.goto("/settings");
  await page.getByRole("tab", { name: /Integrations|التكاملات/ }).click();
  await expect(page.getByText(/Language model|نموذج اللغة/).first()).toBeVisible();
}

async function apiToken(page: Page): Promise<string> {
  const token = await page.evaluate(() => sessionStorage.getItem("procureai.access"));
  expect(token, "the access token should be in sessionStorage after login").toBeTruthy();
  return token as string;
}

test.describe("integrations", () => {
  test("lists every provider with real fields instead of an empty JSON box", async ({ page }) => {
    const errors = trackConsoleErrors(page);
    await login(page, DEMO.admin);
    await openIntegrations(page);

    // Catalogue-driven inputs: a secret field is a password input with a label, not a textarea.
    const apiKey = page.getByLabel(/API key|مفتاح الـ API/).first();
    await expect(apiKey).toBeVisible();
    await expect(apiKey).toHaveAttribute("type", "password");
    await expect(page.getByLabel(/Model|النموذج/).first()).toBeVisible();
    await expect(page.getByText(/Config \(JSON\)/)).toHaveCount(0);

    // Every card states one of the four honest statuses.
    await expect(
      page.getByText(/^(Live|Sandbox|Not configured|Error|Disabled|يعمل فعليًا|بيئة تجريبية|غير مضبوط|خطأ|معطّل)$/).first(),
    ).toBeVisible();
    // Email is not a card here any more: it is one mailbox, configured once on the admin screen.
    await expect(page.getByText(/^Email$|^البريد الإلكتروني$/)).toHaveCount(0);
    expect(errors, "console errors on the integrations screen").toEqual([]);
  });

  test("an incomplete configuration is reported as an error with its missing fields", async ({ page }) => {
    await login(page, DEMO.admin);
    await openIntegrations(page);
    const token = await apiToken(page);

    // Start from a clean slate, then save Brave without a key — through the UI.
    await page.request.delete("/api/v1/integrations/search", {
      headers: { authorization: `Bearer ${token}` },
    });
    await page.reload();
    await page.getByRole("tab", { name: /Integrations|التكاملات/ }).click();

    const card = page.locator("section.card").filter({ hasText: /Supplier discovery|استكشاف الموردين/ });
    await card.getByLabel(/Provider|المزوّد/).selectOption("brave");
    await card.getByRole("button", { name: /^Save$|^حفظ$/ }).click();

    await expect(page.getByText(/Missing required fields|حقول مطلوبة ناقصة/).first()).toBeVisible();
    await expect(card.getByText(/api_key/).first()).toBeVisible();

    await page.request.delete("/api/v1/integrations/search", {
      headers: { authorization: `Bearer ${token}` },
    });
  });
});

/**
 * The mailbox, on the screen that now owns it.
 *
 * This case used to live on the Integrations tab and toggle an `email` card there. Email stopped being
 * an integrations kind on purpose — a second SMTP form beside the tenant's real sender is what let a
 * tenant believe mail was configured when it was not — so the same behaviour is asserted where the
 * mailbox actually lives: Admin → Outgoing email. That screen has no Disable/Enable buttons; the
 * switch is the "Sending enabled" checkbox saved with the form, and the badge is the screen's own
 * status text, so the spec drives the control the product has.
 */
test.describe("outgoing email", () => {
  test("disabling the sender stops mail and the badge changes", async ({ page }) => {
    await login(page, DEMO.admin);
    const token = await apiToken(page);

    // A complete-but-unreachable mailbox straight through the API: the screen needs a saved sender to
    // toggle, and nothing here asserts reachability.
    await page.request.put("/api/v1/admin/email-config", {
      headers: { authorization: `Bearer ${token}` },
      data: {
        host: "127.0.0.1",
        port: 1,
        from_address: "rfq@nile.example.com",
        from_name: "شركة النيل",
        username: "",
        auth_type: "password",
        secret: "",
        use_tls: false,
        enabled: true,
      },
    });

    await page.goto("/admin");
    await page.getByRole("tab", { name: /Outgoing email|البريد الصادر/ }).click();

    const panel = page.locator("section.card").filter({ hasText: /Outgoing email|البريد الصادر/ }).first();
    const sending = panel.getByLabel(/Sending enabled|الإرسال مفعّل/);
    await expect(panel.getByText(/Sender ready|المرسل جاهز/)).toBeVisible();
    await expect(sending).toBeChecked();

    // Off: the badge says sending is disabled, and the API agrees — traffic has nothing to leave with.
    await sending.uncheck();
    await panel.getByRole("button", { name: /^Save$|^حفظ$/ }).click();
    await expect(
      panel.getByText(/Sender saved, sending disabled|المرسل محفوظ لكن الإرسال معطّل/),
    ).toBeVisible();
    const off = await page.request.get("/api/v1/admin/email-config", {
      headers: { authorization: `Bearer ${token}` },
    });
    expect((await off.json()).enabled, "the saved sender must be disabled").toBe(false);

    // On again: the same badge returns to ready, so the switch is real in both directions.
    await sending.check();
    await panel.getByRole("button", { name: /^Save$|^حفظ$/ }).click();
    await expect(panel.getByText(/Sender ready|المرسل جاهز/)).toBeVisible();
    const on = await page.request.get("/api/v1/admin/email-config", {
      headers: { authorization: `Bearer ${token}` },
    });
    expect((await on.json()).enabled, "the saved sender must be enabled again").toBe(true);

    // Leave the demo tenant with the sender switched off: this suite shares one tenant, and a live
    // mailbox pointed at a closed port would make every later spec's send attempt wait for it.
    await page.request.put("/api/v1/admin/email-config", {
      headers: { authorization: `Bearer ${token}` },
      data: {
        host: "127.0.0.1",
        port: 1,
        from_address: "rfq@nile.example.com",
        from_name: "شركة النيل",
        username: "",
        auth_type: "password",
        secret: "",
        use_tls: false,
        enabled: false,
      },
    });
  });
});
