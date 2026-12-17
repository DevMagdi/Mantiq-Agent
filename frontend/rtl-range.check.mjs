/**
 * The one thing a string assertion cannot see: whether a numeric range renders in the right order.
 *
 * In an Arabic paragraph a neutral dash between two numbers resolves R, so "30–3650" paints as
 * "3650–30". This measures the glyph boxes of the two numbers inside the rendered text and asserts
 * the lower bound sits to the RIGHT of the upper, which is what reading order means here.
 *
 *   node rtl-range.check.mjs            (expects a dev server on 5199)
 */
import { chromium } from "playwright-core";
import sparticuz from "@sparticuz/chromium";

const BASE = process.env.BASE_URL ?? "http://127.0.0.1:5199";
const executablePath = await sparticuz.executablePath();

const user = {
  id: "u1", email: "admin@nile.example.com", full_name: "Admin", full_name_ar: "مدير",
  roles: ["admin"], permissions: ["*"], tenant: { name: "Nile Trading", slug: "nile", plan: "growth" },
};
const payload = (path) => {
  const p = path.split("?")[0];
  if (p.endsWith("/auth/me")) return user;
  if (p.endsWith("/notifications")) return { items: [], unread: 0 };
  if (p.endsWith("/retention")) return { items: [], defaults: { procurement_records_days: 365, purge_after_request_days: 30 } };
  return { items: [], features: [] };
};

const browser = await chromium.launch({ executablePath, args: sparticuz.args, headless: true });
const ctx = await browser.newContext({ viewport: { width: 1440, height: 950 }, locale: "ar-EG" });
await ctx.addInitScript(() => sessionStorage.setItem("procureai.access", "token"));
const page = await ctx.newPage();
await page.route("**/api/v1/**", (route) => {
  const url = new URL(route.request().url());
  route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(payload(url.pathname)) });
});

await page.goto(`${BASE}/settings`, { waitUntil: "networkidle" });
await page.getByRole("tab", { name: "سياسة الاحتفاظ" }).click();
await page.waitForTimeout(400);

const measured = await page.evaluate(() => {
  const rangeOf = (node, from, to) => {
    const r = document.createRange();
    r.setStart(node, from);
    r.setEnd(node, to);
    const box = r.getBoundingClientRect();
    return { x: Math.round(box.x), width: Math.round(box.width) };
  };

  // The real element on the page.
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  let node;
  let real = null;
  while ((node = walker.nextNode())) {
    if (!node.nodeValue || !node.nodeValue.includes("\u2066")) continue;
    const text = node.nodeValue;
    const start = text.indexOf("\u2066");
    const dash = text.indexOf("\u2013", start);
    const end = text.indexOf("\u2069", dash);
    if (dash === -1 || end === -1) continue;
    real = {
      text: text.slice(start, end + 1),
      lower: rangeOf(node, start + 1, dash),
      upper: rangeOf(node, dash + 1, end),
      dir: getComputedStyle(node.parentElement).direction,
    };
    break;
  }

  // The control: the same pair, unisolated, in the same RTL paragraph. If this one is NOT reversed
  // then the paragraph is not RTL and the real measurement proves nothing.
  const probe = document.createElement("div");
  probe.setAttribute("dir", "rtl");
  probe.style.position = "absolute";
  probe.style.insetInlineStart = "0";
  probe.style.top = "0";
  const span = document.createElement("span");
  span.textContent = "30\u20133650";
  probe.appendChild(span);
  document.body.appendChild(probe);
  const control = {
    lower: rangeOf(span.firstChild, 0, 2),
    upper: rangeOf(span.firstChild, 3, 7),
  };
  probe.remove();

  return real ? { real, control } : null;
});

await browser.close();

if (!measured) {
  console.error("FAIL: no isolated range found on the retention panel");
  process.exit(1);
}
const { real, control } = measured;
// Inside the isolate the pair is laid out left-to-right and the whole run is placed in the RTL line
// as one unit, so the lower bound must be the LEFT of the two. The control, unisolated, must come
// out the other way round - that is the bug this guard exists for.
const inOrder = real.dir === "rtl" && real.lower.x < real.upper.x;
const controlReversed = control.lower.x > control.upper.x;
console.log(JSON.stringify(measured, null, 2));
console.log(inOrder ? "PASS: the isolated range keeps 30 before 3650" : "FAIL: the isolated range is out of order");
console.log(controlReversed ? "PASS: the unisolated control reverses, so the isolate is what fixes it" : "FAIL: the control did not reverse, so this paragraph is not RTL");
process.exit(inOrder && controlReversed ? 0 : 1);
