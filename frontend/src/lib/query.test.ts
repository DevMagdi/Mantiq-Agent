import { describe, expect, it } from "vitest";
import { ApiError } from "./api";
import { queryClient } from "./query";

/**
 * A write must never be retried by the client.
 *
 * A retried mutation is a second request the user did not ask for: a second payment, a second
 * decision, a second revocation. Queries may retry; mutations may not.
 */
describe("query client defaults", () => {
  it("never retries a mutation", () => {
    expect(queryClient.getDefaultOptions().mutations?.retry).toBe(0);
  });

  it("does not retry a query that was refused on purpose", () => {
    const retry = queryClient.getDefaultOptions().queries?.retry;
    expect(typeof retry).toBe("function");
    const decide = retry as (count: number, error: unknown) => boolean;
    for (const status of [400, 401, 403, 404, 409, 422]) {
      expect(decide(0, new ApiError(status, { detail: "refused" }))).toBe(false);
    }
  });
});
