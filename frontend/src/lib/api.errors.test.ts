import { describe, expect, it, afterEach } from "vitest";
import { ApiError, errorMessage, setErrorTranslator } from "./api";
import ar from "@/i18n/ar";
import en from "@/i18n/en";

function lookup(locale: Record<string, unknown>, key: string, options?: Record<string, unknown>): string {
  const value = key.split(".").reduce<unknown>((node, part) => {
    if (node && typeof node === "object" && part in (node as Record<string, unknown>)) {
      return (node as Record<string, unknown>)[part];
    }
    return undefined;
  }, locale);
  if (typeof value !== "string") return key;
  if (!options) return value;
  return value.replace(/{{(\w+)}}/g, (_, name: string) => String(options[name] ?? ""));
}

afterEach(() => setErrorTranslator(null));

const arabic = () => setErrorTranslator((key, options) => lookup(ar as unknown as Record<string, unknown>, key, options));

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

  it("names the field a payload refusal is about, in Arabic", () => {
    arabic();
    const error = new ApiError(422, {
      code: "validation_failed",
      detail: "Request payload failed validation.",
      errors: [{ field: "body.name", message: "Field required" }],
    } as never);
    expect(errorMessage(error)).toBe("«الاسم»: مطلوب.");
  });

  it("turns pydantic's length and format messages into sentences", () => {
    arabic();
    const error = new ApiError(422, {
      code: "validation_failed",
      errors: [
        { field: "body.email", message: "value is not a valid email address: An email address must have an @-sign." },
        { field: "body.name", message: "String should have at most 240 characters" },
      ],
    } as never);
    expect(errorMessage(error)).toBe("«البريد الإلكتروني»: صيغة البريد غير صحيحة. · «الاسم»: أقصى طول 240 حرف.");
  });

  it("answers a receipt refusal with the line and the numbers, not the server's English", () => {
    arabic();
    const error = new ApiError(422, {
      code: "validation_failed",
      detail: "Line 1: accepted 10 exceeds the 0 still outstanding on an order of 500 (500 already received).",
      issues: [{ code: "OVER_RECEIPT", line_no: 1,
                 params: { accepted: "10", remaining: "0", ordered: "500", booked: "500" } }],
    } as never);
    const message = errorMessage(error);
    expect(message).toContain("السطر 1");
    expect(message).toContain("10");
    expect(message).not.toContain("exceeds");
  });

  it("answers a code that used to reach the screen in English", () => {
    arabic();
    const error = new ApiError(409, {
      code: "rfq_already_open",
      detail: "Requisition PR-2026-00004 already has an open RFQ (RFQ-2026-00004).",
    } as never);
    expect(errorMessage(error)).toBe(ar.errors.codes.rfqAlreadyOpen);
  });

  it("puts the field label in front of a refusal that names one", () => {
    arabic();
    const error = new ApiError(422, { code: "invalid_email", detail: "Enter a valid email address.", field: "email" } as never);
    expect(errorMessage(error)).toBe("«البريد الإلكتروني»: " + ar.errors.codes.invalidEmail);
  });
});
