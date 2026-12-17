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
        ["po:read", "po:update", "po:export", "receipt:create", "receipt:confirm", "invoice:create", "invoice:approve", "payment:record"].includes(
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

  it("refuses a payment larger than the invoice still owes", async () => {
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "تسجيل سداد" }));

    const amount = (await screen.findByLabelText("المبلغ المستحق")) as HTMLInputElement;
    expect(amount.value).toBe("400.0000");

    fireEvent.change(amount, { target: { value: "900" } });

    expect(
      await screen.findByText("المبلغ أكبر من المتبقي على الفاتورة. سجّل رصيد الفاتورة أو سدادًا جزئيًا أقل."),
    ).toBeTruthy();
    expect((screen.getByRole("button", { name: "تسجيل السداد" }) as HTMLButtonElement).disabled).toBe(true);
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
});
