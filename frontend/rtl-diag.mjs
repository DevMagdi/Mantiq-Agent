import { chromium } from "playwright-core";
import sparticuz from "@sparticuz/chromium";
const BASE = process.env.BASE_URL ?? "http://127.0.0.1:5199";
const executablePath = await sparticuz.executablePath();
const user = { id: "u1", email: "a@n.e", full_name: "A", full_name_ar: "أ", roles: ["admin"], permissions: ["*"], tenant: { name: "Nile", slug: "nile", plan: "growth" } };
const payload = (p0) => { const p = p0.split("?")[0];
  if (p.endsWith("/auth/me")) return user;
  if (p.endsWith("/notifications")) return { items: [], unread: 0 };
  if (p.endsWith("/retention")) return { items: [], defaults: { procurement_records_days: 365, purge_after_request_days: 30 } };
  return { items: [], features: [] }; };
const browser = await chromium.launch({ executablePath, args: sparticuz.args, headless: true });
const ctx = await browser.newContext({ viewport: { width: 1440, height: 950 }, locale: "ar-EG", deviceScaleFactor: 2 });
await ctx.addInitScript(() => sessionStorage.setItem("procureai.access", "token"));
const page = await ctx.newPage();
await page.route("**/api/v1/**", (r) => { const u = new URL(r.request().url()); r.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(payload(u.pathname)) }); });
await page.goto(`${BASE}/settings`, { waitUntil: "networkidle" });
await page.getByRole("tab", { name: "سياسة الاحتفاظ" }).click();
await page.waitForTimeout(500);
console.log(await page.evaluate(() => {
  const el = [...document.querySelectorAll("span")].find((s) => s.textContent && s.textContent.includes("\u2066"));
  const chain = [];
  let n = el;
  while (n && n !== document.documentElement) { chain.push(`${n.tagName.toLowerCase()}[dir=${n.getAttribute("dir") ?? "-"}] direction=${getComputedStyle(n).direction}`); n = n.parentElement; }
  return JSON.stringify({ htmlDir: document.documentElement.dir, bodyDir: getComputedStyle(document.body).direction, lang: document.documentElement.lang, chain }, null, 1);
}));
const box = await page.locator("span", { hasText: "\u2066" }).first().boundingBox();
await page.screenshot({ path: "/downloads/diag-range.png", clip: { x: 0, y: Math.max(0, (box?.y ?? 0) - 40), width: 900, height: 120 } });
await browser.close();
