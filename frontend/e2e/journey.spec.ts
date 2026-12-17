import { expect, test } from "@playwright/test";

import { createReadyRequisition } from "./support/requisition";

/**
 * One continuous journey through the interface, the way a person would do it.
 *
 * This spec covers the first leg: the requester's side, from a plain-language need to a requisition
 * that is coded, clarified and ready to source. The legs after it have their own specs -
 * `sourcing.spec.ts` takes a ready requisition to an RFQ, and `post-rfq.spec.ts` carries it through
 * the award, the approval chain, the order, the receipt, the invoice and the payment - see
 * docs/E2E.md.
 *
 * The other specs each prove one screen mounts. This one proves the screens hand work to each other:
 * a request typed in by a requester becomes a requisition, is submitted, waits for a human decision,
 * and the decision moves it on. Every step is a click in the product, not a call to the API, so a
 * screen that posts the wrong body or reads the wrong field fails here and nowhere else.
 *
 * The journey runs in English so the assertions name what a person reads rather than an i18n key.
 */


test.describe("procurement journey", () => {
  test("a requester turns a typed need into a requisition ready to source", async ({ page }) => {
    test.setTimeout(100_000);
    const consoleErrors: string[] = [];
    page.on("console", (message) => {
      if (message.type() === "error") consoleErrors.push(message.text());
    });

    // The shared helper is the requester's leg: intake, budget coding, clarifications, submit, and
    // the requisition is Ready. It is the same flow the sourcing spec starts from, so there is one
    // copy of it and a change in the product only has to be followed once.
    const code = await createReadyRequisition(page);
    expect(code).toMatch(/^PR-\d{4}-\d+$/);

    // A requester cannot source: rfq:create is not theirs, so the action is not offered. The
    // sourcing spec proves the buyer can take it from here.
    await expect(page.getByRole("button", { name: "New RFQ" })).toHaveCount(0);

    expect(consoleErrors, "console errors during the journey").toEqual([]);
  });

});
