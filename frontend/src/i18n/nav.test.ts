import { describe, expect, it } from "vitest";
import ar from "./ar";
import en from "./en";
import { NAV_GROUPS } from "@/lib/nav";

/**
 * Every sidebar entry must have a label in both languages.
 *
 * The Admin entry shipped with the raw key `nav.admin` rendered in the sidebar - in English and in
 * Arabic - because the key was never added. A missing translation is invisible to typecheck and to
 * the i18n parity test (both files were equally missing it), so it is asserted here against the
 * navigation definition itself.
 */
function resolve(resource: Record<string, unknown>, path: string): unknown {
  return path.split(".").reduce<unknown>((node, part) => {
    if (node && typeof node === "object" && part in (node as Record<string, unknown>)) {
      return (node as Record<string, unknown>)[part];
    }
    return undefined;
  }, resource);
}

describe("sidebar labels", () => {
  const keys = NAV_GROUPS.flatMap((group) => [group.labelKey, ...group.items.map((item) => `nav.${item.key}`)]);

  it.each(["en", "ar"] as const)("resolves every navigation key in %s", (locale) => {
    const resource = (locale === "en" ? en : ar) as unknown as Record<string, unknown>;
    const missing = keys.filter((key) => typeof resolve(resource, key) !== "string");
    expect(missing).toEqual([]);
  });
});
