import fs from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import i18n from "./index";

/**
 * Every literal translation key used in the app must exist in both catalogues.
 *
 * The parity test in `i18n.test.ts` compares the two catalogues with each other, so a key that is
 * missing from *both* passes it and then renders as `COMMON.NOTES` on a live screen. That is exactly
 * what the payment drawer did. This test walks the source instead, so a key that nothing defines
 * fails here rather than in front of a user.
 */
function walk(dir: string, out: string[] = []): string[] {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) walk(full, out);
    else if (/\.tsx?$/.test(entry.name) && !/\.test\./.test(entry.name)) out.push(full);
  }
  return out;
}

const ROOT = path.resolve(__dirname, "..");

function usedKeys(): Map<string, string[]> {
  const found = new Map<string, string[]>();
  for (const file of walk(ROOT)) {
    if (file.startsWith(path.join(ROOT, "i18n"))) continue;
    const source = fs.readFileSync(file, "utf8");
    const pattern = /\bt\(\s*["'`]([A-Za-z0-9_.]+)["'`]/g;
    let match: RegExpExecArray | null;
    while ((match = pattern.exec(source))) {
      const key = match[1] as string;
      found.set(key, [...(found.get(key) ?? []), path.relative(ROOT, file)]);
    }
  }
  return found;
}

describe("translation keys used by the app", () => {
  it("are defined in both Arabic and English", () => {
    const missing: string[] = [];
    for (const [key, files] of usedKeys()) {
      for (const lng of ["en", "ar"] as const) {
        if (!i18n.exists(key, { lng })) missing.push(`${lng}: ${key} (${[...new Set(files)].join(", ")})`);
      }
    }
    expect(missing).toEqual([]);
  });
});
