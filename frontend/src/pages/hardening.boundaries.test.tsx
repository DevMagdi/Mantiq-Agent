import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ReactElement } from "react";
import "../i18n";

const { apiMock } = vi.hoisted(() => ({
  apiMock: { get: vi.fn(), post: vi.fn(), put: vi.fn(), patch: vi.fn(), delete: vi.fn(), download: vi.fn() },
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
      user: { id: "u1", email: "buyer@nile.example.com", roles: ["buyer"], permissions: ["*"], tenant: { name: "Nile", slug: "nile" } },
      status: "authenticated",
      challenge: null,
      login: vi.fn(),
      verifyMfa: vi.fn(),
      logout: vi.fn(),
      refreshUser: vi.fn(),
      can: (permission: string) =>
        ["po:read", "po:update", "po:export", "receipt:create", "receipt:confirm", "invoice:create", "invoice:approve", "payment:record", "approval:read", "approval:decide"].includes(
          permission,
        ),
    }),
  };
});

import { ToastProvider } from "@/components/ui";
import ApprovalsPage from "./ApprovalsPage";
import PurchaseOrderDetailPage from "./PurchaseOrderDetailPage";

/**
 * The boundaries themselves, not the happy path around them.
 *
 * Every limit in this app is a number or a string the service compares, so each one is asserted from
 * both sides: exactly at the limit, and one unit past it. A rule that is off by an epsilon, or that
 * accepts a whitespace-only string, is the same defect as no rule at all.
 */
function renderAt(ui: ReactElement, path = "/") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 }, mutations: { retry: 0 } } });
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <MemoryRouter initialEntries={[path]}>
          <Routes>
            <Route path="/" element={ui} />
            <Route path="/approvals" element={ui} />
            <Route path="/purchase-orders/:id" element={<PurchaseOrderDetailPage />} />
          </Routes>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

const approval = {
  id: "a1",
  rfq_id: "r1",
  rfq_code: "RFQ-2026-00007",
  rfq_title: "Rebar",
  step_no: 1,
  status: "pending",
  approver_role: "manager",
  amount: "1000",
  currency: "EGP",
  due_at: null,
  can_decide: true,
};

const po = {
  id: "po1",
  code: "PO-1",
  status: "issued",
  status_label: "Issued",
  status_label_ar: "صادر",
  next_status: "in_transit",
  amount: "1000.0000",
  currency: "EGP",
  can_close: false,
  supplier: { name: "Suez Metal", name_ar: "السويس" },
  supplier_balance: null,
  rfq: { code: "RFQ-1", title: "Rebar" },
  lines: [{ line_no: 1, description: "Rebar", uom: "ton", unit_price: "100.0000", line_total: "1000.0000", ordered_qty: "10.0000" }],
  receipts: [],
  invoices: [
    {
      id: "inv1",
      number: "INV-9",
      total: "1000.0000",
      outstanding: "400.0000",
      currency: "EGP",
      status: "approved",
      due_date: null,
      notes: "",
      approved_by: null,
      approved_at: null,
      match_result: { status: "matched", can_approve: true },
      payment_suggestion: {},
    },
  ],
  timeline: [],
  discrepancy: {
    lines: [
      {
        line_no: 1,
        description: "Rebar",
        uom: "ton",
        ordered_qty: "10.0000",
        received_qty: "0.0000",
        confirmed_qty: "0.0000",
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

describe("approval reason boundary", () => {
  beforeEach(() => {
    apiMock.get.mockReset();
    apiMock.post.mockReset();
    apiMock.get.mockResolvedValue({ items: [approval], total: 1, page: 1, page_size: 100 });
    apiMock.post.mockResolvedValue({ ok: true });
  });

  it("refuses a reason made only of whitespace", async () => {
    renderAt(<ApprovalsPage />, "/approvals");
    await screen.findByText("RFQ-2026-00007");

    for (const blank of ["   ", "\n\t ", " \u00a0 "]) {
      fireEvent.change(screen.getByLabelText("ملاحظة"), { target: { value: blank } });
      fireEvent.click(screen.getAllByRole("button", { name: "رفض" })[0] as HTMLElement);
      expect(screen.queryByRole("alertdialog")).toBeNull();
      expect(screen.getByText("الرفض محتاج سبب قبل ما يتبعت.")).toBeTruthy();
    }
    expect(apiMock.post).not.toHaveBeenCalled();
  });

  it("accepts the shortest real reason", async () => {
    renderAt(<ApprovalsPage />, "/approvals");
    await screen.findByText("RFQ-2026-00007");

    fireEvent.change(screen.getByLabelText("ملاحظة"), { target: { value: "x" } });
    fireEvent.click(screen.getAllByRole("button", { name: "رفض" })[0] as HTMLElement);

    expect(await screen.findByRole("alertdialog")).toBeTruthy();
  });

  it("surfaces a 403 the way it surfaces any other refusal", async () => {
    apiMock.post.mockRejectedValue(Object.assign(new Error("You do not hold approval:decide"), { status: 403 }));

    renderAt(<ApprovalsPage />, "/approvals");
    await screen.findByText("RFQ-2026-00007");
    fireEvent.change(screen.getByLabelText("ملاحظة"), { target: { value: "سبب" } });
    fireEvent.click(screen.getAllByRole("button", { name: "رفض" })[0] as HTMLElement);
    fireEvent.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "رفض" }));

    expect(await screen.findByText("You do not hold approval:decide")).toBeTruthy();
    expect(screen.getByText("RFQ-2026-00007")).toBeTruthy();
  });
});

describe("receipt quantity boundary", () => {
  beforeEach(() => {
    apiMock.get.mockReset();
    apiMock.post.mockReset();
    apiMock.get.mockImplementation((path: string) => {
      const target = String(path);
      if (target.endsWith("/lifecycle")) return Promise.reject(new Error("accounting disabled"));
      if (target.startsWith("/api/v1/purchase-orders/po1")) return Promise.resolve(po);
      return Promise.resolve({ items: [] });
    });
    apiMock.post.mockResolvedValue({ ok: true });
  });

  const openReceipt = async () => {
    renderAt(<PurchaseOrderDetailPage />, "/purchase-orders/po1");
    fireEvent.click(await screen.findByRole("button", { name: "تسجيل استلام" }));
    return {
      received: (await screen.findByLabelText("Rebar received")) as HTMLInputElement,
      accepted: screen.getByLabelText("Rebar accepted") as HTMLInputElement,
      rejected: screen.getByLabelText("Rebar rejected") as HTMLInputElement,
      submit: () => screen.getByRole("button", { name: "تسجيل الاستلام" }) as HTMLButtonElement,
    };
  };

  it("allows accepted exactly at the outstanding quantity and refuses one hundredth past it", async () => {
    const { received, accepted, rejected, submit } = await openReceipt();

    // received above the outstanding quantity on purpose: the overflow clause (accepted + rejected
    // <= received) must not be what refuses this, or the test proves nothing about OVER_RECEIPT.
    fireEvent.change(received, { target: { value: "12" } });
    fireEvent.change(rejected, { target: { value: "0" } });

    fireEvent.change(accepted, { target: { value: "10" } });
    await waitFor(() => expect(submit().disabled).toBe(false));

    fireEvent.change(accepted, { target: { value: "10.0001" } });
    await waitFor(() => expect(submit().disabled).toBe(true));
  });

  it("allows accepted plus rejected exactly at received and refuses a fraction past it", async () => {
    const { received, accepted, rejected, submit } = await openReceipt();

    // 0.1 + 0.2 is 0.30000000000000004 in binary floating point, so this is the only fixture where
    // the epsilon is load-bearing: drop it and the "allowed" step fails.
    fireEvent.change(received, { target: { value: "0.3" } });
    fireEvent.change(accepted, { target: { value: "0.1" } });
    fireEvent.change(rejected, { target: { value: "0.2" } });
    await waitFor(() => expect(submit().disabled).toBe(false));

    fireEvent.change(rejected, { target: { value: "0.2001" } });
    await waitFor(() => expect(submit().disabled).toBe(true));
  });

  it("refuses text that is not a number and a negative quantity", async () => {
    const { accepted, rejected, submit } = await openReceipt();

    fireEvent.change(accepted, { target: { value: "abc" } });
    await waitFor(() => expect(submit().disabled).toBe(true));

    fireEvent.change(accepted, { target: { value: "5" } });
    fireEvent.change(rejected, { target: { value: "-1" } });
    await waitFor(() => expect(submit().disabled).toBe(true));
  });
});

describe("payment amount boundary", () => {
  beforeEach(() => {
    apiMock.get.mockReset();
    apiMock.post.mockReset();
    apiMock.get.mockImplementation((path: string) => {
      const target = String(path);
      if (target.endsWith("/lifecycle")) return Promise.reject(new Error("accounting disabled"));
      if (target.startsWith("/api/v1/purchase-orders/po1")) return Promise.resolve(po);
      return Promise.resolve({ items: [] });
    });
    apiMock.post.mockResolvedValue({ ok: true });
  });

  const openPayment = async () => {
    renderAt(<PurchaseOrderDetailPage />, "/purchase-orders/po1");
    fireEvent.click(await screen.findByRole("button", { name: "تسجيل سداد" }));
    const amount = (await screen.findByLabelText("المبلغ المستحق")) as HTMLInputElement;
    fireEvent.change(screen.getByLabelText("مرجع التحويل / الشيك"), { target: { value: "TRX-1" } });
    return { amount, submit: () => screen.getByRole("button", { name: "تسجيل السداد" }) as HTMLButtonElement };
  };

  it("allows the cent of tolerance the service allows, and refuses the cent past it", async () => {
    const { amount, submit } = await openPayment();

    fireEvent.change(amount, { target: { value: "400" } });
    await waitFor(() => expect(submit().disabled).toBe(false));

    // invoicing.py refuses only above outstanding + 0.01, so the form must not refuse 400.01.
    fireEvent.change(amount, { target: { value: "400.01" } });
    await waitFor(() => expect(submit().disabled).toBe(false));

    fireEvent.change(amount, { target: { value: "400.02" } });
    await waitFor(() => expect(submit().disabled).toBe(true));
  });

  it("refuses zero, a negative amount, and text", async () => {
    const { amount, submit } = await openPayment();

    for (const bad of ["0", "-1", "abc"]) {
      fireEvent.change(amount, { target: { value: bad } });
      await waitFor(() => expect(submit().disabled).toBe(true));
    }
  });
});
