import { describe, expect, it, afterEach } from "vitest";
import { ApiError, errorMessage, setErrorTranslator } from "./api";
import ar from "@/i18n/ar";
import en from "@/i18n/en";

function lookup(locale: Record<string, unknown>, key: string): string {
  const value = key.split(".").reduce<unknown>((node, part) => {
    if (node && typeof node === "object" && part in (node as Record<string, unknown>)) {
      return (node as Record<string, unknown>)[part];
    }
    return undefined;
  }, locale);
  return typeof value === "string" ? value : key;
}

afterEach(() => setErrorTranslator(null));

describe("errorMessage", () => {
  it("answers a known API code in Arabic, not the server's English detail", () => {
    setErrorTranslator((key) => lookup(ar as unknown as Record<string, unknown>, key));
    const error = new ApiError(401, { code: "unauthorized", detail: "Invalid email or password." } as never);
    const message = errorMessage(error);
    expect(message).toBe(ar.errors.codes.unauthorized);
    expect(message).not.toContain("Invalid email");
  });

  it("answers the same code in English for the English reader", () => {
    setErrorTranslator((key) => lookup(en as unknown as Record<string, unknown>, key));
    const error = new ApiError(403, { code: "forbidden", detail: "Missing permission" } as never);
    expect(errorMessage(error)).toBe(en.errors.codes.forbidden);
  });

  it("translates a failed fetch, which never reaches the server", () => {
    setErrorTranslator((key) => lookup(ar as unknown as Record<string, unknown>, key));
    expect(errorMessage(new TypeError("Failed to fetch"))).toBe(ar.errors.codes.network);
  });

  it("falls back to the server's own words for a code it does not know", () => {
    setErrorTranslator((key) => lookup(ar as unknown as Record<string, unknown>, key));
    const error = new ApiError(409, { code: "some_new_code", detail: "A specific reason." } as never);
    expect(errorMessage(error)).toBe("A specific reason.");
  });

  it("keeps its old behaviour when no translator is registered", () => {
    const error = new ApiError(401, { code: "unauthorized", detail: "Invalid email or password." } as never);
    expect(errorMessage(error)).toBe("Invalid email or password.");
  });
});
