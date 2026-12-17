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
 * The login endpoint is rate limited (the CI job runs the Redis limiter), and this suite signs in
 * seventeen times in a row inside a couple of minutes, so a later test can arrive inside the window
 * and get a 429 that has nothing to do with what it is testing. Rather than exempting the suite from
 * the limit, or sleeping between tests in the one file that trips it today, this waits exactly as
 * long as the API asks and tries once more - what a person would do. A second 429 fails with the
 * status; there is no loop.
 *
 * Failures are reported with what the login request actually returned: fourteen polls of the URL
 * with no status is a test that says it failed and nothing else, and a 429, a 401 and a 200 that did
 * not set the cookie are three different bugs.
 */
async function submitLogin(page: Page, email: string, password: string) {
  await page.goto("/login");
  await page.locator("#email").fill(email);
  await page.locator("#password").fill(password);
  const pending = page
    .waitForResponse((response) => response.url().includes("/api/v1/auth/login"), { timeout: 20_000 })
    .catch(() => null);
  await page.locator('form button[type="submit"]').click();
  return pending;
}

/** The wait the API asked for, from the problem body or the header, clamped to something sane. */
function retryAfterSeconds(body: string, header: string | null): number {
  let seconds = Number.NaN;
  try {
    const parsed = JSON.parse(body) as { retry_after_seconds?: number };
    if (typeof parsed.retry_after_seconds === "number") seconds = parsed.retry_after_seconds;
  } catch {
    /* not a problem+json body; fall through to the header */
  }
  if (!Number.isFinite(seconds) && header) seconds = Number(header);
  if (!Number.isFinite(seconds) || seconds <= 0) seconds = 5;
  return Math.min(Math.max(seconds, 1), 30);
}

export async function login(page: Page, email: string, password: string = PASSWORD): Promise<void> {
  let response = await submitLogin(page, email, password);
  let body = "";
  if (response) {
    try {
      body = await response.text();
    } catch {
      body = "<body unreadable>";
    }
  }

  if (response?.status() === 429) {
    const wait = retryAfterSeconds(body, response.headers()["retry-after"] ?? null);
    console.warn(`login as ${email} was rate limited; waiting ${wait}s as the API asked, then retrying once`);
    await page.waitForTimeout(wait * 1000);
    response = await submitLogin(page, email, password);
    body = "";
    if (response) {
      try {
        body = await response.text();
      } catch {
        body = "<body unreadable>";
      }
    }
  }

  const describe = async (): Promise<string> => {
    if (!response) return "no login request was observed";
    const cookies = (await page.context().cookies()).map((cookie) => cookie.name).join(", ") || "none";
    return `HTTP ${response.status()} ${body.slice(0, 400) || "<empty body>"} (cookies: ${cookies})`;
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
