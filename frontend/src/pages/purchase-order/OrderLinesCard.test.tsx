import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import "../../i18n";
import { OrderLinesCard } from "./OrderLinesCard";
import type { PurchaseOrderDetail } from "@/lib/types";

/**
 * The line card's subtitle counts units, not money.
 *
 * `ordered_total` and `received_total` are sums of quantities, so printing them through `money()`
 * put a currency on a count and read as a spend figure. The test pins the two halves of that:
 * the quantities carry no currency, and a price the caller is not allowed to see stays a dash.
 */
const po = {
  id: "po1",
  code: "PO-2026-00009",
  currency: "EGP",
  amount: "20058600.0000",
  lines: [],
  discrepancy: {
    ordered_total: "700.0000",
    received_total: "700.0000",
    short_delivery: false,
    lines: [
      {
        line_no: 1,
        description: "Rebar 12mm",
        uom: "t",
        ordered_qty: "500.0000",
        received_qty: "500.0000",
        outstanding_qty: "0.0000",
        status: "matched",
      },
      {
        line_no: 2,
        description: "Binding wire",
        uom: "roll",
        ordered_qty: "200.0000",
        received_qty: "200.0000",
        outstanding_qty: "0.0000",
        status: "matched",
      },
    ],
  },
} as unknown as PurchaseOrderDetail;

describe("OrderLinesCard", () => {
  it("counts units without a currency, and dashes a hidden price", () => {
    render(<OrderLinesCard po={po} />);
    const subtitle = screen.getByText(/700\.00/);
    expect(subtitle.textContent).not.toMatch(/EGP/);
    // Two rows, two price cells each, all hidden because the fixture carries no priced lines.
    expect(screen.getAllByText("—")).toHaveLength(4);
  });
});
