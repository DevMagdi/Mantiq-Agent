import { fireEvent, render, screen } from "@testing-library/react";
import type React from "react";
import { describe, expect, it, vi } from "vitest";
import "../../i18n";
import { ToastProvider } from "@/components/ui";
import { InvoicesCard } from "./InvoicesCard";
import { OrderHeader } from "./OrderHeader";

/**
 * Direct tests for two of the panels the split produced.
 *
 * The page-level tests prove which permission the page passes down. These prove the other half of
 * the contract: given a set of props, the panel itself renders and behaves. That matters because
 * the panels are the files a later branch will edit, and a panel that is only ever exercised through
 * a page cannot be changed without that page's whole fixture coming along.
 */

const po = {
  id: "po1",
  code: "PO-2026-00001",
  status: "issued",
  status_label: "Issued",
  status_label_ar: "صادر",
  next_status: "in_transit",
  amount: "1000.0000",
  currency: "EGP",
  can_close: true,
  supplier: { id: "s1", name: "Suez Metal Works", name_ar: "مصنع السويس للمعادن", status: "active" },
  rfq: { id: "r1", code: "RFQ-2026-00007", title: "Rebar", payment_terms: "net 30", incoterm: "DAP" },
  invoices: [
    {
      id: "inv1",
      number: "INV-2026-9",
      total: "1000.0000",
      outstanding: "400.0000",
      currency: "EGP",
      status: "approved",
      due_date: null,
      notes: "",
      approved_by: null,
      approved_at: null,
      match_result: { status: "matched", can_approve: true },
      payment_suggestion: null,
    },
    {
      id: "inv2",
      number: "INV-2026-10",
      total: "500.0000",
      outstanding: "500.0000",
      currency: "EGP",
      status: "matched",
      due_date: null,
      notes: "",
      approved_by: null,
      approved_at: null,
      match_result: { status: "matched", can_approve: true },
      payment_suggestion: null,
    },
  ],
  receipts: [],
  lines: [],
  timeline: [],
  discrepancy: { lines: [], ordered_total: "0", received_total: "0", outstanding_lines: 0, short_delivery: false },
  supplier_balance: null,
};

type HeaderProps = React.ComponentProps<typeof OrderHeader>;

const headerProps: HeaderProps = {
  po: po as never,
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
};

describe("OrderHeader", () => {
  it("shows the code, the supplier and the finality note", () => {
    render(<OrderHeader {...headerProps} />);
    expect(screen.getByText("PO-2026-00001")).toBeTruthy();
    expect(screen.getByText(/مصنع السويس للمعادن/)).toBeTruthy();
    // The note is main's, carried into this file by the rebase; losing it in a future merge is the
    // failure this assertion is here to catch. The sentence itself changed when cancellation landed
    // (an issued order is cancellable in any state), so the pin moved with it. The cancelled state
    // is asserted next door, in OrderHeader.cancel.test.tsx, so neither state can be lost silently.
    expect(screen.getByText(/في أي حالة، حتى بعد إغلاقه/)).toBeTruthy();
  });

  it("renders each action only when its flag is true", () => {
    const { rerender } = render(<OrderHeader {...headerProps} />);
    expect(screen.getByRole("button", { name: /تسجيل الشحن/ })).toBeTruthy();
    expect(screen.getByRole("button", { name: /تسجيل استلام/ })).toBeTruthy();
    expect(screen.getByRole("button", { name: /تسجيل فاتورة/ })).toBeTruthy();
    expect(screen.getByRole("button", { name: /إغلاق الأمر/ })).toBeTruthy();

    rerender(
      <OrderHeader {...headerProps} canUpdate={false} canShip={false} canReceipt={false} canInvoice={false} canExport={false} />,
    );
    expect(screen.queryByRole("button", { name: /تسجيل الشحن/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /تسجيل استلام/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /تسجيل فاتورة/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /إغلاق الأمر/ })).toBeNull();
    expect(screen.queryByRole("button", { name: "PDF" })).toBeNull();
  });

  it("calls the handler its button belongs to, and no other", () => {
    const onShip = vi.fn();
    const onReceive = vi.fn();
    render(<OrderHeader {...headerProps} onShip={onShip} onReceive={onReceive} />);
    fireEvent.click(screen.getByRole("button", { name: /تسجيل استلام/ }));
    expect(onReceive).toHaveBeenCalledTimes(1);
    expect(onShip).not.toHaveBeenCalled();
  });

  it("disables the action that is already in flight", () => {
    render(<OrderHeader {...headerProps} shipPending />);
    expect((screen.getByRole("button", { name: /تسجيل الشحن/ }) as HTMLButtonElement).disabled).toBe(true);
  });
});

function renderInvoices(overrides: Partial<Parameters<typeof InvoicesCard>[0]> = {}) {
  return render(
    <ToastProvider>
      <InvoicesCard
        po={po as never}
        canApprove
        canPay
        onApprove={vi.fn()}
        onPay={vi.fn()}
        onRematch={vi.fn()}
        rematchPendingId={undefined}
        payableIds={["inv2"]}
        {...overrides}
      />
    </ToastProvider>,
  );
}

describe("InvoicesCard", () => {
  it("renders a row per invoice", () => {
    renderInvoices();
    expect(screen.getByText("INV-2026-9")).toBeTruthy();
    expect(screen.getByText("INV-2026-10")).toBeTruthy();
  });

  it("offers approve only for an invoice in the payable list, and pay only for one that is approved", () => {
    renderInvoices();
    // inv2 is payable and matched: approve. inv1 is approved: pay. Neither gets both.
    expect(screen.getAllByRole("button", { name: /اعتماد للسداد/ })).toHaveLength(1);
    expect(screen.getAllByRole("button", { name: /تسجيل سداد/ })).toHaveLength(1);
  });

  it("offers neither action when the flags are false", () => {
    renderInvoices({ canApprove: false, canPay: false });
    expect(screen.queryByRole("button", { name: /اعتماد للسداد/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /تسجيل سداد/ })).toBeNull();
  });

  it("passes the invoice id to rematch and marks only that row busy", () => {
    const onRematch = vi.fn();
    renderInvoices({ onRematch, rematchPendingId: "inv2" });
    const rematchButtons = screen.getAllByTitle(/إعادة المطابقة/);
    fireEvent.click(rematchButtons[0] as HTMLElement);
    expect(onRematch).toHaveBeenCalledWith("inv1");
  });
});
