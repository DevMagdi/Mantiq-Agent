import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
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
      // A buyer: everything the order needs, and not the accounting module, which mounts two more
      // cards that read fields this fixture deliberately does not have.
      can: (permission: string) =>
        ["po:read", "po:update", "shipment:update", "po:cancel", "po:export", "receipt:create", "receipt:confirm", "invoice:create", "invoice:approve", "payment:record"].includes(
          permission,
        ),
    }),
  };
});

import { ToastProvider } from "@/components/ui";
import PurchaseOrderDetailPage from "./PurchaseOrderDetailPage";

const invoice = {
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
  payment_suggestion: {
    method: "bank_transfer",
    method_label_en: "Bank transfer",
    method_label_ar: "تحويل بنكي",
    terms: "net 30",
    reasons: [{ code: "terms", text_en: "Supplier terms are net 30", text_ar: "شروط المورد سداد خلال ٣٠ يومًا" }],
  },
};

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
  can_cancel: true,
  cancel_blocked_reason: "",
  cancellation_obligations: {
    route: "nothing_to_unwind",
    goods_returns: [],
    invoice_credits: [],
    goods_return_value: "0.0000",
    invoice_credit_value: "0.0000",
    currency: "EGP",
    // The figure the dialog must show is the ledger's, not the order amount: here the order is worth
    // 1,000 and only 600 of it is still held, because the rest was consumed or released already.
    open_commitment: "600.0000",
    open_commitment_currency: "EGP",
    budgeted: true,
    nothing_to_unwind: true,
  },
  supplier: { name: "Suez Metal Works", name_ar: "مصنع السويس للمعادن" },
  supplier_balance: null,
  rfq: { code: "RFQ-2026-00007", title: "Rebar" },
  lines: [{ line_no: 1, description: "Rebar 12mm", uom: "ton", unit_price: "100.0000", line_total: "1000.0000", ordered_qty: "10.0000" }],
  receipts: [],
  invoices: [invoice],
  timeline: [],
  discrepancy: {
    lines: [
      {
        line_no: 1,
        description: "Rebar 12mm",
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

describe("purchase order detail", () => {
  beforeEach(() => {
    apiMock.get.mockReset();
    apiMock.post.mockReset();
    apiMock.download.mockReset();
    apiMock.get.mockImplementation((path: string) => {
      const target = String(path);
      if (target.endsWith("/lifecycle")) return Promise.reject(new Error("accounting disabled"));
      if (target.startsWith("/api/v1/purchase-orders/po1")) return Promise.resolve(po);
      return Promise.resolve({ items: [] });
    });
    apiMock.post.mockResolvedValue({ ok: true });
  });

  it("asks before closing an order that cannot be reopened", async () => {
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "إغلاق الأمر" }));

    const dialog = await screen.findByRole("alertdialog");
    expect(within(dialog).getByText("إغلاق أمر الشراء؟")).toBeTruthy();
    expect(within(dialog).getByText(/PO-2026-00001/)).toBeTruthy();
    expect(apiMock.post).not.toHaveBeenCalled();

    fireEvent.click(within(dialog).getByRole("button", { name: "إلغاء" }));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    expect(apiMock.post).not.toHaveBeenCalled();
  });

  it("closes once, only after the confirmation", async () => {
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "إغلاق الأمر" }));
    const dialog = await screen.findByRole("alertdialog");
    const confirm = within(dialog).getByRole("button", { name: "إغلاق الأمر" });
    fireEvent.click(confirm);
    fireEvent.click(confirm);

    await waitFor(() => expect(apiMock.post).toHaveBeenCalledTimes(1));
    expect(apiMock.post.mock.calls[0]?.[0]).toBe("/api/v1/purchase-orders/po1/close");
  });

  it("records the carrier it was given when marking an order in transit", async () => {
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "تسجيل الشحن" }));

    const dialog = await screen.findByRole("alertdialog");
    expect(within(dialog).getByText("تسجيل الأمر كمجاري الشحن؟")).toBeTruthy();
    expect(apiMock.post).not.toHaveBeenCalled();

    fireEvent.change(within(dialog).getByLabelText("الناقل"), { target: { value: "Suez Logistics" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "تسجيل الشحن" }));

    await waitFor(() => expect(apiMock.post).toHaveBeenCalledTimes(1));
    // The old code always sent carrier="", so the shipment record never said who moved the goods.
    expect(apiMock.post.mock.calls[0]?.[0]).toBe("/api/v1/purchase-orders/po1/ship?carrier=Suez%20Logistics");
  });

  it("refuses a receipt the receiving service would refuse, and only that", async () => {
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "تسجيل استلام" }));

    const accepted = (await screen.findByLabelText("Rebar 12mm accepted")) as HTMLInputElement;
    const received = screen.getByLabelText("Rebar 12mm received") as HTMLInputElement;
    const rejected = screen.getByLabelText("Rebar 12mm rejected") as HTMLInputElement;
    const submit = () => screen.getByRole("button", { name: "تسجيل الاستلام" }) as HTMLButtonElement;

    // Defaults: the whole outstanding quantity, all of it accepted.
    expect(received.value).toBe("10.0000");
    expect(submit().disabled).toBe(false);

    // Accepted above what the order still owes: the service raises OVER_RECEIPT.
    fireEvent.change(accepted, { target: { value: "12" } });
    expect(await screen.findByText(/المقبول ما يزيدش عن المتبقي/)).toBeTruthy();
    expect(submit().disabled).toBe(true);

    // A short acceptance the service accepts: 8 accepted, 0 rejected, out of 10 received. The first
    // rule I wrote demanded accepted + rejected === received and blocked this valid receipt.
    fireEvent.change(accepted, { target: { value: "8" } });
    fireEvent.change(rejected, { target: { value: "0" } });
    await waitFor(() => expect(screen.queryByText(/المقبول ما يزيدش عن المتبقي/)).toBeNull());
    expect(submit().disabled).toBe(false);

    // Accepted plus rejected above what arrived: QUANTITY_OVERFLOW.
    fireEvent.change(received, { target: { value: "5" } });
    expect(await screen.findByText(/المقبول زائد المرفوض ما يزيدش عن المستلم/)).toBeTruthy();
    expect(submit().disabled).toBe(true);
  });

  it("says a document download failed instead of doing nothing", async () => {
    apiMock.download.mockRejectedValue(Object.assign(new Error("Internal Server Error"), { status: 500 }));

    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "PDF" }));

    expect(await screen.findByText("Internal Server Error")).toBeTruthy();
  });

  it("shows the currency beside the payment amount", async () => {
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "تسجيل سداد" }));

    expect(await screen.findByText("EGP")).toBeTruthy();
  });

  it("reads the payment suggestion in Arabic, not in English", async () => {
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "تسجيل سداد" }));

    expect(await screen.findByText(/شروط المورد سداد خلال ٣٠ يومًا/)).toBeTruthy();
    expect(screen.queryByText(/Supplier terms are net 30/)).toBeNull();
    expect(screen.queryByText(/Bank transfer/)).toBeNull();
  });

  it("reports a failed payment instead of closing as if it worked", async () => {
    apiMock.post.mockRejectedValue(Object.assign(new Error("Internal Server Error"), { status: 500 }));

    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "تسجيل سداد" }));
    fireEvent.change(await screen.findByLabelText("مرجع التحويل / الشيك"), { target: { value: "TRX-1" } });
    fireEvent.click(screen.getByRole("button", { name: "تسجيل السداد" }));

    expect(await screen.findByText("Internal Server Error")).toBeTruthy();
  });

  it("previews what cancelling moves and sends nothing until a reason is given", async () => {
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "إلغاء الأمر" }));

    const dialog = await screen.findByRole("alertdialog");
    expect(within(dialog).getByText("إلغاء أمر الشراء؟")).toBeTruthy();
    // The money the cancellation moves is on screen before anyone confirms, and it is the ledger's
    // figure: 600, not the order's 1,000. Deleting the release line used to leave this test green.
    const release = within(dialog).getByText(/يعود إلى الموازنة/).closest("li") as HTMLElement;
    expect(release.textContent).toContain("600");
    expect(release.textContent).not.toContain("1,000");
    expect(apiMock.post).not.toHaveBeenCalled();

    const confirm = within(dialog).getByRole("button", { name: "إلغاء الأمر" }) as HTMLButtonElement;
    expect(confirm.disabled).toBe(true);
    fireEvent.click(confirm);
    expect(apiMock.post).not.toHaveBeenCalled();

    fireEvent.change(within(dialog).getByRole("textbox"), { target: { value: "wrong supplier" } });
    await waitFor(() =>
      expect((within(dialog).getByRole("button", { name: "إلغاء الأمر" }) as HTMLButtonElement).disabled).toBe(false),
    );
    fireEvent.click(within(dialog).getByRole("button", { name: "إلغاء الأمر" }));

    await waitFor(() => expect(apiMock.post).toHaveBeenCalledTimes(1));
    expect(apiMock.post.mock.calls[0]?.[0]).toBe("/api/v1/purchase-orders/po1/cancel");
    expect(apiMock.post.mock.calls[0]?.[1]).toEqual({ reason: "wrong supplier" });
  });

  it("says when there is no budget to return anything to", async () => {
    // An order coded to no envelope releases nothing, and a dialog that shows the order amount would
    // promise money that does not come back.
    apiMock.get.mockImplementation((path: string) => {
      const target = String(path);
      if (target.endsWith("/lifecycle")) return Promise.reject(new Error("accounting disabled"));
      if (target.startsWith("/api/v1/purchase-orders/po1")) {
        return Promise.resolve({
          ...po,
          cancellation_obligations: {
            ...po.cancellation_obligations,
            open_commitment: "0.0000",
            budgeted: false,
          },
        });
      }
      return Promise.resolve({ items: [] });
    });
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "إلغاء الأمر" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(within(dialog).getByText(/غير مرتبط بموازنة/)).toBeTruthy();
  });

  it("tells the truth about a cancelled order instead of offering the button again", async () => {
    const cancelled = {
      ...po,
      status: "cancelled",
      status_label: "Cancelled",
      status_label_ar: "ملغى",
      can_cancel: false,
      can_close: false,
      next_status: null,
      cancelled_at: "2026-12-17T09:00:00Z",
      cancelled_by: "u2",
      cancelled_from_status: "partially_received",
      cancel_reason: "wrong supplier was awarded",
      cancellation: { cancelled_by_label: "manager@nile.example.com", route: "return_goods" },
      cancellation_obligations: {
        route: "return_goods",
        goods_returns: [
          {
            receipt_id: "gr1",
            code: "GR-2026-00009",
            status: "received",
            value: "500.0000",
            currency: "EGP",
            received_at: null,
          },
        ],
        invoice_credits: [],
        goods_return_value: "500.0000",
        invoice_credit_value: "0.0000",
        currency: "EGP",
        nothing_to_unwind: false,
      },
    };
    apiMock.get.mockImplementation((path: string) => {
      const target = String(path);
      if (target.endsWith("/lifecycle")) return Promise.reject(new Error("accounting disabled"));
      if (target.startsWith("/api/v1/purchase-orders/po1")) return Promise.resolve(cancelled);
      return Promise.resolve({ items: [] });
    });
    renderPage();

    await screen.findByText("تم إلغاء هذا الأمر");
    expect(screen.getByText("wrong supplier was awarded")).toBeTruthy();
    expect(screen.getByText(/GR-2026-00009/)).toBeTruthy();
    // No second cancellation, and no action that would pretend the order is still live.
    expect(screen.queryByRole("button", { name: "إلغاء الأمر" })).toBeNull();
    expect(screen.queryByRole("button", { name: "إغلاق الأمر" })).toBeNull();
    expect(screen.queryByRole("button", { name: "تسجيل استلام" })).toBeNull();
  });
});
