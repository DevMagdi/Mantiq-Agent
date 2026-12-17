import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ReactElement } from "react";
import i18n from "../i18n";

const { apiMock, state } = vi.hoisted(() => ({
  apiMock: { get: vi.fn(), post: vi.fn(), put: vi.fn(), patch: vi.fn(), delete: vi.fn(), download: vi.fn() },
  state: { permissions: [] as string[] },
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
      user: { id: "u1", email: "buyer@nile.example.com", roles: ["buyer"], permissions: state.permissions, tenant: { name: "Nile", slug: "nile" } },
      status: "authenticated",
      challenge: null,
      login: vi.fn(),
      verifyMfa: vi.fn(),
      logout: vi.fn(),
      refreshUser: vi.fn(),
      can: (permission: string) => state.permissions.includes(permission),
    }),
  };
});

import { ToastProvider } from "@/components/ui";
import { SupplierPerformancePanel } from "./SupplierPerformancePanel";

/**
 * The scorecard has to say what it is made of. A percentage with no sample size reads the same whether
 * it came from two receipts or two hundred, and an unmeasured metric must not look like a zero.
 */
const scorecard = {
  supplier_id: "s1",
  supplier_name: "Delta Steel",
  period: { start: "2026-06-20T00:00:00+00:00", end: "2026-12-17T23:59:59+00:00" },
  metrics: {
    quality: {
      score: 93.33, accepted_qty: "140.0000", delivered_qty: "150.0000", receipts: 2,
      rejected_receipts: 0, receipts_with_rejection: 1,
    },
    otif: {
      score: 0, orders_measured: 2, otif_orders: 0, on_time_orders: 1, in_full_orders: 1,
      orders_without_promised_date: 1,
    },
    invoice_accuracy: {
      score: null, invoices_measured: 0, invoices_matched: 0, invoices_unchecked: 0, issue_counts: {},
    },
  },
  score: 46.67,
  score_withheld: false,
  evidence: {
    period_days: 180, orders_measured: 2, orders_in_period: 3, orders_without_promised_date: 1,
    receipts: 2, invoices_measured: 0, meets_floor: false, min_orders: 3, min_receipts: 2,
    sentence: "Based on 2 order(s), 2 receipt(s) and 0 invoice(s) over 180 days.",
    gaps: ["1 order(s) in the period have no promised date"],
  },
  weights: { quality: 0.4, otif: 0.4, invoice_accuracy: 0.2 },
  weights_applied: { quality: 0.4, otif: 0.4, invoice_accuracy: null },
  on_time_grace_days: 0,
  definitions: {
    quality: "Accepted quantity divided by delivered quantity on every receipt confirmed or rejected in the period, as a percentage.",
    otif: "Percentage of purchase orders promised in the period that arrived complete on every line and on or before the promised date.",
    invoice_accuracy: "Percentage of the supplier's invoices in the period whose three-way match came out clean.",
    composite: "Weighted mean of the metrics that have data, renormalised over those metrics.",
  },
  quality_in_force: {
    derived: 93.33, override: null, override_by: null, override_reason: "", override_at: null,
    effective: 93.33, source: "receipts",
  },
  reviews: [],
};

function renderWithProviders(ui: ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>{ui}</ToastProvider>
    </QueryClientProvider>,
  );
}

describe("supplier performance scorecard", () => {
  beforeEach(async () => {
    // The product defaults to Arabic; these assertions read the English catalogue, and the Arabic one
    // is proved by the catalogue parity test.
    await i18n.changeLanguage("en");
    apiMock.get.mockReset();
    apiMock.post.mockReset();
    state.permissions = ["supplier:read", "supplier:update"];
    apiMock.get.mockResolvedValue(scorecard);
  });

  it("shows each metric with the number of events behind it", async () => {
    renderWithProviders(<SupplierPerformancePanel supplierId="s1" />);

    expect(await screen.findByText("Quality")).toBeTruthy();
    // The sample size is on screen, not only in the payload: 2 receipts, 0 of 2 orders, no invoices.
    expect(screen.getByText(/140\.0000 of 150\.0000 delivered accepted · 2 receipts/)).toBeTruthy();
    expect(screen.getByText(/0 of 2 orders/)).toBeTruthy();
    expect(screen.getByText(/0 of 0 invoices/)).toBeTruthy();
    // An unmeasured metric says so rather than showing 0.
    expect(screen.getByText("Not measured")).toBeTruthy();
    expect(screen.getByText("93.3")).toBeTruthy();
    // The evidence is on the screen, not only in the payload: what the score is based on, and the
    // orders whose missing promise is data the buyer can fix.
    expect(screen.getByTestId("evidence-sentence").textContent).toContain(
      "Based on 2 order(s), 2 receipt(s) and 0 invoice(s) over 180 days.",
    );
    expect(screen.getByText(/1 order\(s\) here have no promised date/)).toBeTruthy();
    expect(screen.getByText(/A score needs at least 3 measured orders and 2 receipts/)).toBeTruthy();
  });

  it("tells a withheld score apart from a supplier with no evidence", async () => {
    apiMock.get.mockResolvedValue({ ...scorecard, score: null, score_withheld: true });
    const { unmount } = renderWithProviders(<SupplierPerformancePanel supplierId="s1" />);
    expect(await screen.findByText("Not enough evidence to score")).toBeTruthy();
    // A withheld period shows what each metric is made of, not a percentage with a full green bar.
    expect(screen.queryByText("93.3")).toBeNull();
    // Two metrics have a value and are shown as counts; the third has none and says "Not measured".
    expect(screen.getAllByText("counted, not scored").length).toBe(2);
    expect(screen.getByText("Not measured")).toBeTruthy();
    unmount();

    apiMock.get.mockResolvedValue({
      ...scorecard,
      score: null,
      score_withheld: false,
      metrics: {
        quality: { ...scorecard.metrics.quality, score: null, receipts: 0, accepted_qty: "0.0000", delivered_qty: "0.0000" },
        otif: { ...scorecard.metrics.otif, score: null, orders_measured: 0, otif_orders: 0, orders_in_period: 0, orders_without_promised_date: 0 },
        invoice_accuracy: { ...scorecard.metrics.invoice_accuracy, score: null, invoices_measured: 0 },
      },
      evidence: { ...scorecard.evidence, orders_measured: 0, orders_in_period: 0, receipts: 0, orders_without_promised_date: 0 },
    });
    renderWithProviders(<SupplierPerformancePanel supplierId="s1" />);
    expect(await screen.findByText("No evidence yet")).toBeTruthy();
  });

  it("asks for a reason before it will override a measured figure", async () => {
    renderWithProviders(<SupplierPerformancePanel supplierId="s1" />);
    const button = await screen.findByRole("button", { name: /Override/i });

    fireEvent.change(screen.getByLabelText("Score"), { target: { value: "88" } });
    fireEvent.change(screen.getByLabelText("Why (at least 8 characters)"), { target: { value: "short" } });
    expect((button as HTMLButtonElement).disabled).toBe(true);

    fireEvent.change(screen.getByLabelText("Why (at least 8 characters)"), {
      target: { value: "Certified line restarted; report attached." },
    });
    expect((button as HTMLButtonElement).disabled).toBe(false);
    fireEvent.click(button);

    await waitFor(() =>
      expect(apiMock.post).toHaveBeenCalledWith("/api/v1/suppliers/s1/quality-override", {
        quality: 88,
        reason: "Certified line restarted; report attached.",
      }),
    );
  });

  it("records a review over the period on screen", async () => {
    renderWithProviders(<SupplierPerformancePanel supplierId="s1" />);
    const select = await screen.findByLabelText("Decision");
    fireEvent.change(select, { target: { value: "watch" } });
    fireEvent.change(screen.getByLabelText("Notes"), { target: { value: "Quality slipped." } });
    fireEvent.click(screen.getByRole("button", { name: /Record review/i }));

    await waitFor(() => expect(apiMock.post).toHaveBeenCalled());
    const [path, body] = apiMock.post.mock.calls[0] as [string, Record<string, unknown>];
    expect(path).toBe("/api/v1/suppliers/s1/reviews");
    expect(body.decision).toBe("watch");
    expect(body.notes).toBe("Quality slipped.");
    expect(String(body.period_start)).toMatch(/^\d{4}-\d{2}-\d{2}$/);
  });

  it("hides the write controls from a reader", async () => {
    state.permissions = ["supplier:read"];
    renderWithProviders(<SupplierPerformancePanel supplierId="s1" />);

    expect(await screen.findByText("Quality")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Record review/i })).toBeNull();
    expect(screen.queryByRole("button", { name: /Override/i })).toBeNull();
  });
});
