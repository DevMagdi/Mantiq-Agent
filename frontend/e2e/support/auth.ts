import { expect, type Page } from "@playwright/test";

/** Demo accounts seeded by `procureai bootstrap --demo` (see docs/RUNBOOK.md). */
export const PASSWORD = "Demo!Pilot2026";

export const DEMO = {
  admin: "admin@pilot.procureai",
  manager: "manager@nile.example.com",
  buyer: "buyer@nile.example.com",
  requester: "requester@nile.example.com",
  finance: "finance@nile.example.com",
  storekeeper: "storekeeper@nile.example.com",
  controller: "controller@nile.example.com",
  auditor: "auditor@nile.example.com",
} as const;

/**
 * Sign in through the real form (no token injection: the login screen is part of what we test).
 *
 * A failed sign-in is reported with what the login request actually returned. Fourteen polls of the
 * URL with no status is a test that says it failed and nothing else; a 429 (this job runs with the
 * Redis rate limiter), a 401 and a 200 that did not set the cookie are three different bugs.
 */
export async function login(page: Page, email: string, password: string = PASSWORD): Promise<void> {
  await page.goto("/login");
  await page.locator("#email").fill(email);
  await page.locator("#password").fill(password);

  const loginResponse = page
    .waitForResponse((response) => response.url().includes("/api/v1/auth/login"), { timeout: 20_000 })
    .catch(() => null);
  await page.locator('form button[type="submit"]').click();
  const response = await loginResponse;

  const describe = async (): Promise<string> => {
    if (!response) return "no login request was observed";
    const status = response.status();
    let body = "";
    try {
      body = (await response.text()).slice(0, 400);
    } catch {
      body = "<body unreadable>";
    }
    const cookies = (await page.context().cookies()).map((cookie) => cookie.name).join(", ") || "none";
    return `HTTP ${status} ${body || "<empty body>"} (cookies: ${cookies})`;
  };

  try {
    await expect(page).not.toHaveURL(/\/login/, { timeout: 15_000 });
  } catch {
    throw new Error(`login as ${email} stayed on ${page.url()}: ${await describe()}`);
  }
  if (response && !response.ok()) {
    throw new Error(`login as ${email} answered ${await describe()} but left the login screen`);
  }
  await expect(page.locator("html")).toHaveAttribute("lang", /ar|en/);
}

/** Switch the interface language the way the shell does, then reload. */
export async function openLanguage(page: Page, lang: "ar" | "en"): Promise<void> {
  await page.addInitScript((value) => {
    window.localStorage.setItem("procureai.lang", value as string);
  }, lang);
  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("dir", lang === "ar" ? "rtl" : "ltr");
}

/** Collect the browser console errors that must not happen on a healthy screen. */
export function trackConsoleErrors(page: Page): string[] {
  const errors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") errors.push(message.text());
  });
  page.on("pageerror", (error) => errors.push(error.message));
  return errors;
}
