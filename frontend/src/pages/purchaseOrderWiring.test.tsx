import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import "../i18n";

const { apiMock, allowed } = vi.hoisted(() => ({
  apiMock: { get: vi.fn(), post: vi.fn(), put: vi.fn(), patch: vi.fn(), delete: vi.fn(), download: vi.fn() },
  allowed: new Set<string>(),
}));

vi.mock("@/lib/api", () => ({
  api: apiMock,
  errorMessage: (error: unknown) => (error instanceof Error ? error.message : "error"),
  session: { get: () => null, set: () => undefined, clear: () => undefined },
}));

vi.mock("@/lib/session", async () => {
  const actual = await vi.importActual<typeof import("@/lib/session")>("@/lib/session");
  return {
    ...actual,
    useAuth: () => ({
      user: { id: "u1", email: "buyer@nile.example.com", roles: ["buyer"], permissions: [...allowed], tenant: { name: "Nile", slug: "nile" } },
      status: "authenticated",
      challenge: null,
      login: vi.fn(),
      verifyMfa: vi.fn(),
      logout: vi.fn(),
      refreshUser: vi.fn(),
      can: (permission: string) => allowed.has(permission),
    }),
  };
});

import { ToastProvider } from "@/components/ui";
import PurchaseOrderDetailPage from "./PurchaseOrderDetailPage";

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
  supplier: { name: "Suez Metal Works", name_ar: "مصنع السويس للمعادن" },
  supplier_balance: null,
  rfq: { code: "RFQ-2026-00007", title: "Rebar" },
  lines: [{ line_no: 1, description: "Rebar 12mm", uom: "ton", unit_price: "100.0000", line_total: "1000.0000" }],
  receipts: [
    {
      id: "gr1",
      code: "GR-2026-00003",
      status: "received",
      received_at: "2026-11-05T08:30:00Z",
      warehouse: "6th of October",
      carrier: "Suez Logistics",
      delivery_note_ref: "DN-77",
      confirmation_comment: "",
      lines: [{ line_no: 1, accepted_qty: "4.0000", ordered_qty: "10.0000", uom: "ton" }],
    },
  ],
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
  timeline: [],
  discrepancy: {
    lines: [
      {
        line_no: 1,
        description: "Rebar 12mm",
        uom: "ton",
        ordered_qty: "10.0000",
        received_qty: "4.0000",
        confirmed_qty: "4.0000",
        outstanding_qty: "10.0000",
        status: "outstanding",
      },
    ],
    ordered_total: "1000.0000",
    received_total: "0.0000",
    outstanding_lines: 1,
    short_delivery: false,
  },
};

const ALL = [
  "po:read",
  "po:update",
  "po:export",
  "receipt:create",
  "receipt:confirm",
  "invoice:create",
  "invoice:approve",
  "payment:record",
  "accounting:read",
  "audit_package:read",
  "ledger:read",
];

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 }, mutations: { retry: 0 } } });
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <MemoryRouter initialEntries={["/purchase-orders/po1"]}>
          <Routes>
            <Route path="/purchase-orders/:id" element={<PurchaseOrderDetailPage />} />
          </Routes>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

/**
 * The page decides which permission each panel acts on. The panels themselves take plain booleans,
 * so a test that mounts a panel with a hand-made `true` proves nothing about the wiring; these
 * mount the page and take permissions away one at a time.
 */
describe("the order screen hands each panel the permission it acts on", () => {
  beforeEach(() => {
    apiMock.get.mockReset();
    apiMock.post.mockReset();
    allowed.clear();
    for (const permission of ALL) allowed.add(permission);
    apiMock.get.mockImplementation((path: string) => {
      const target = String(path);
      if (target.endsWith("/lifecycle")) return Promise.reject(new Error("accounting disabled"));
      if (target.startsWith("/api/v1/purchase-orders/po1/accounting")) return Promise.resolve({ entries: [], draft_count: 0, posted_count: 0 });
      if (target.startsWith("/api/v1/purchase-orders/po1/audit-package")) return Promise.resolve({ po_id: "po1", package: null, status: "not_assembled", components: [] });
      if (target.startsWith("/api/v1/purchase-orders/po1")) return Promise.resolve(po);
      return Promise.resolve({ items: [] });
    });
  });

  it("offers every action to an account that holds every permission", async () => {
    renderPage();
    expect(await screen.findByRole("button", { name: /تسجيل استلام/ })).toBeTruthy();
    expect(screen.getByRole("button", { name: /تسجيل فاتورة/ })).toBeTruthy();
    expect(screen.getByRole("button", { name: /إغلاق الأمر/ })).toBeTruthy();
    expect(screen.getByRole("button", { name: /اعتماد للسداد/ })).toBeTruthy();
    expect(screen.getByRole("button", { name: /تسجيل سداد/ })).toBeTruthy();
    // Carried into OrderHeader.tsx by hand during a rebase; a merge that takes main's version of
    // that file wholesale deletes it, and nothing else on the screen would notice.
    // The finality sentence changed with cancellation (an issued order is cancellable in any
    // state), so the pin moved onto the sentence the live state now renders.
    expect(screen.getByText(/في أي حالة، حتى بعد إغلاقه/)).toBeTruthy();
  });

  it("hides the approve action, and only that, without invoice:approve", async () => {
    allowed.delete("invoice:approve");
    renderPage();
    await screen.findByRole("button", { name: /تسجيل استلام/ });
    expect(screen.queryByRole("button", { name: /اعتماد للسداد/ })).toBeNull();
    // The invoice is approved and payable, so the payment button must survive its neighbour going.
    expect(screen.getByRole("button", { name: /تسجيل سداد/ })).toBeTruthy();
  });

  it("hides the payment action, and only that, without payment:record", async () => {
    allowed.delete("payment:record");
    renderPage();
    await screen.findByRole("button", { name: /تسجيل استلام/ });
    expect(screen.queryByRole("button", { name: /تسجيل سداد/ })).toBeNull();
    expect(screen.getByRole("button", { name: /اعتماد للسداد/ })).toBeTruthy();
  });

  it("hides recording a receipt without receipt:create", async () => {
    allowed.delete("receipt:create");
    renderPage();
    await screen.findByText(/PO-2026-00001/);
    expect(screen.queryByRole("button", { name: /تسجيل استلام/ })).toBeNull();
    expect(screen.getByRole("button", { name: /تسجيل فاتورة/ })).toBeTruthy();
  });

  it("offers confirmation for a receipt that has arrived", async () => {
    renderPage();
    expect(await screen.findByRole("button", { name: /تأكيد الاستلام/ })).toBeTruthy();
  });

  it("hides confirmation without receipt:confirm, and keeps recording receipts", async () => {
    allowed.delete("receipt:confirm");
    renderPage();
    await screen.findByText(/GR-2026-00003/);
    expect(screen.queryByRole("button", { name: /تأكيد الاستلام/ })).toBeNull();
    // Recording a receipt and confirming it are different permissions; losing one keeps the other.
    expect(screen.getByRole("button", { name: /تسجيل استلام/ })).toBeTruthy();
  });

  it("hides the exports without po:export", async () => {
    allowed.delete("po:export");
    renderPage();
    await screen.findByText(/PO-2026-00001/);
    expect(screen.queryByRole("button", { name: "PDF" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Excel" })).toBeNull();
  });

  it("does not ask for the lifecycle rail without accounting:read", async () => {
    allowed.delete("accounting:read");
    renderPage();
    await screen.findByText(/PO-2026-00001/);
    await waitFor(() => expect(apiMock.get.mock.calls.length).toBeGreaterThan(0));
    expect(apiMock.get.mock.calls.some((call) => String(call[0]).endsWith("/lifecycle"))).toBe(false);
    // The plain delivery stepper takes its place, so the screen still says where the order stands.
    expect(screen.getAllByText(/صادر/).length).toBeGreaterThan(0);
  });
});

describe("the drawers the split moved still open from the page", () => {
  it("opens the approval drawer for the invoice that is waiting for one", async () => {
    renderPage();
    const approve = await screen.findByRole("button", { name: /اعتماد للسداد/ });
    fireEvent.click(approve);
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText(/INV-2026-10/)).toBeTruthy();
  });

  it("opens the invoice drawer with the lines it can be recorded against", async () => {
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: /تسجيل فاتورة/ }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText(/Rebar 12mm/)).toBeTruthy();
  });
});
