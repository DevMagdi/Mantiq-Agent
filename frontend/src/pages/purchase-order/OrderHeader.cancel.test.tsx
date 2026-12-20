import { render, screen } from "@testing-library/react";
import { fireEvent } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import "../../i18n";
import { OrderHeader } from "./OrderHeader";

/**
 * Cancellation, asserted at the component the split put it in.
 *
 * The page-level test could see the button only because the page rendered it inline; once the order
 * screen is composed from these components, the action bar is the only place that decides whether an
 * order can be cancelled, so that is where the rule is held. The rule: the button follows what the
 * server said (`can_cancel`), never the other way round, and a cancelled order offers none of the
 * actions that assume it is still live.
 */

const po = {
  id: "po1",
  code: "PO-2026-00001",
  rfq_id: "rfq1",
  supplier_id: "s1",
  amount: "1000.0000",
  currency: "EGP",
  status: "issued",
  status_label: "Issued",
  status_label_ar: "صادر",
  issued_at: "2026-12-01T00:00:00Z",
  closed_at: null,
  erp_status: "not_exported",
  lines: [],
  supplier: { id: "s1", name: "Suez Metal Works", name_ar: "مصنع السويس للمعادن", status: "active" },
  rfq: { id: "rfq1", code: "RFQ-2026-00007", title: "Rebar", payment_terms: "net 30", incoterm: "DAP" },
  document_html: "",
  timeline: [],
  receipts: [],
  invoices: [],
  discrepancy: {
    lines: [],
    ordered_total: "1000.0000",
    received_total: "0.0000",
    outstanding_lines: 0,
    short_delivery: false,
  },
  supplier_balance: null,
  can_cancel: true,
  cancel_blocked_reason: "",
  cancellation_obligations: {
    route: "nothing_to_unwind",
    goods_returns: [],
    invoice_credits: [],
    goods_return_value: "0.0000",
    invoice_credit_value: "0.0000",
    currency: "EGP",
    open_commitment: "1000.0000",
    open_commitment_currency: "EGP",
    budgeted: true,
    nothing_to_unwind: true,
  },
  next_status: "in_transit",
  can_close: false,
} as unknown as Parameters<typeof OrderHeader>[0]["po"];

function renderHeader(overrides: Record<string, unknown> = {}) {
  const props = {
    po,
    canUpdate: true,
    canShip: true,
    canReceipt: true,
    canInvoice: true,
    canExport: true,
    canCancel: true,
    shipPending: false,
    closePending: false,
    cancelPending: false,
    onShip: vi.fn(),
    onReceive: vi.fn(),
    onInvoice: vi.fn(),
    onClose: vi.fn(),
    onCancel: vi.fn(),
    download: vi.fn(),
    ...overrides,
  };
  render(<OrderHeader {...(props as unknown as Parameters<typeof OrderHeader>[0])} />);
  return props;
}

describe("order header cancellation", () => {
  it("offers cancel to the award's authority and hands the decision to the page", () => {
    const props = renderHeader();
    const button = screen.getByRole("button", { name: "إلغاء الأمر" });
    fireEvent.click(button);
    expect(props.onCancel).toHaveBeenCalledTimes(1);
    // The header opens the confirmation; it never cancels by itself.
    expect(props.onShip).not.toHaveBeenCalled();
  });

  it("hides the button when the server says this caller cannot cancel", () => {
    renderHeader({ canCancel: false });
    expect(screen.queryByRole("button", { name: "إلغاء الأمر" })).toBeNull();
    // The rest of the bar is untouched: not being able to cancel does not freeze the order.
    expect(screen.getByRole("button", { name: "تسجيل الشحن" })).toBeTruthy();
  });

  it("shows the server's reason when the caller holds po:cancel and the order still refuses", () => {
    // A caller with the permission and no button, and no sentence, reads this as the feature being
    // missing. The reason is the server's own, because only the server knows it: the award's
    // authority, the limit, or an order whose approving step was never recorded.
    const reason =
      "This order does not record which approval authorised it, so the authority to cancel it " +
      "cannot be established.";
    renderHeader({ po: { ...po, can_cancel: false, cancel_blocked_reason: reason } });
    expect(screen.queryByRole("button", { name: "إلغاء الأمر" })).toBeNull();
    expect(screen.getByTestId("cancel-blocked-reason").textContent).toBe(reason);
  });

  it("says nothing extra when the order is cancellable", () => {
    renderHeader();
    expect(screen.queryByTestId("cancel-blocked-reason")).toBeNull();
  });

  it("says the order is final while it is live, and says it was cancelled when it is not", () => {
    // The finality sentence is the one thing a merge has already lost silently once, so both states
    // are pinned and neither is allowed to leak into the other.
    const { unmount } = render(
      <OrderHeader
        {...({
          po,
          canUpdate: true,
    canShip: true,
          canReceipt: true,
          canInvoice: true,
          canExport: true,
          canCancel: true,
          shipPending: false,
          closePending: false,
          cancelPending: false,
          onShip: vi.fn(),
          onReceive: vi.fn(),
          onInvoice: vi.fn(),
          onClose: vi.fn(),
          onCancel: vi.fn(),
          download: vi.fn(),
        } as unknown as Parameters<typeof OrderHeader>[0])}
      />,
    );
    expect(screen.getByText(/في أي حالة، حتى بعد إغلاقه/)).toBeTruthy();
    // The scope clause is one half of the sentence; who may cancel is the other, and it is the
    // half a reader acts on. Pinned separately so neither can drift alone.
    expect(screen.getByText(/بمعرفة الجهة التي اعتمدت الترسية/)).toBeTruthy();
    expect(screen.queryByText(/هذا الأمر نهائي/)).toBeNull();
    unmount();

    renderHeader({
      po: {
        ...po,
        status: "cancelled",
        status_label: "Cancelled",
        status_label_ar: "ملغى",
        can_cancel: false,
        can_close: false,
        next_status: null,
      },
    });
    expect(screen.getByText(/الإلغاء متاح لمن اعتمد الترسية/)).toBeTruthy();
    expect(screen.getByText(/لمن اعتمد الترسية/)).toBeTruthy();
    expect(screen.queryByText(/في أي حالة، حتى بعد إغلاقه/)).toBeNull();
    expect(screen.queryByText(/هذا الأمر نهائي/)).toBeNull();
  });

  it("drops every live action once the order is cancelled", () => {
    renderHeader({
      po: {
        ...po,
        status: "cancelled",
        status_label: "Cancelled",
        status_label_ar: "ملغى",
        can_cancel: false,
        can_close: false,
        next_status: null,
      },
    });
    expect(screen.queryByRole("button", { name: "إلغاء الأمر" })).toBeNull();
    expect(screen.queryByRole("button", { name: "تسجيل الشحن" })).toBeNull();
    expect(screen.queryByRole("button", { name: "تسجيل استلام" })).toBeNull();
    expect(screen.queryByRole("button", { name: "تسجيل فاتورة" })).toBeNull();
    expect(screen.queryByRole("button", { name: "إغلاق الأمر" })).toBeNull();
  });
});
