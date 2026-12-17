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
  it("are defined in both Arabic and English, including the dynamic ones", () => {
    const missing: string[] = [];
    for (const [key, files] of usedKeys()) {
      for (const lng of ["en", "ar"] as const) {
        if (!i18n.exists(key, { lng })) missing.push(`${lng}: ${key} (${[...new Set(files)].join(", ")})`);
      }
    }
    expect(missing).toEqual([]);
  });

  /**
   * Template keys - t(`statuses.${status}`) - cannot be resolved by reading the source, so the
   * prefix is checked instead: the namespace must exist in both catalogues. A prefix that resolves
   * to nothing renders its defaultValue, which is how an English word reaches an Arabic screen with
   * every other test green.
   */
  it("resolve their namespace in both languages", () => {
    const prefixes = new Set<string>();
    for (const file of walk(ROOT)) {
      if (file.startsWith(path.join(ROOT, "i18n"))) continue;
      const source = fs.readFileSync(file, "utf8");
      const pattern = /\bt\(\s*`([A-Za-z0-9_.]*)\$\{/g;
      let match: RegExpExecArray | null;
      while ((match = pattern.exec(source))) prefixes.add(match[1] as string);
    }
    expect(prefixes.size).toBeGreaterThan(0);
    const unresolved: string[] = [];
    for (const prefix of prefixes) {
      const namespace = prefix.replace(/\.$/, "");
      for (const lng of ["en", "ar"] as const) {
        const bundle = i18n.getResourceBundle(lng, "translation") as Record<string, unknown> | undefined;
        const node = namespace
          .split(".")
          .reduce<unknown>((acc, part) => (acc && typeof acc === "object" ? (acc as Record<string, unknown>)[part] : undefined), bundle);
        if (!node || typeof node !== "object" || Object.keys(node as object).length === 0) {
          unresolved.push(`${lng}: ${namespace}`);
        }
      }
    }
    expect(unresolved).toEqual([]);
  });

  /**
   * The one that matters most: a status the chip can render must have a word in both languages.
   * The chip falls back to a defaultValue, so a missing translation shows English inside the Arabic
   * interface and nothing goes red.
   */
  it("translate every status the chip can show", () => {
    const source = fs.readFileSync(path.join(ROOT, "components", "ui.tsx"), "utf8");
    const toneBlock = source.slice(source.indexOf("const STATUS_TONE"), source.indexOf("};", source.indexOf("const STATUS_TONE")));
    const statuses = [...toneBlock.matchAll(/^\s{2}([a-z_]+):/gm)].map((match) => match[1] as string);
    expect(statuses.length).toBeGreaterThan(20);

    const missing: string[] = [];
    for (const status of statuses) {
      for (const lng of ["en", "ar"] as const) {
        if (!i18n.exists(`statuses.${status}`, { lng })) missing.push(`${lng}: statuses.${status}`);
      }
    }
    expect(missing).toEqual([]);
  });
});
