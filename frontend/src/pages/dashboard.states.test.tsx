import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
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
      can: () => true,
    }),
  };
});

import { ToastProvider } from "@/components/ui";
import DashboardPage from "./DashboardPage";

/**
 * The dashboard is four requests behind one screen. Each of the three secondary cards used to have
 * neither a loading state nor an error state, so a failed request rendered as an empty card that
 * said nothing - the same shape as "nothing happened".
 */
const payload = {
  kpis: {
    period_days: 90,
    rfqs_total: 12,
    rfqs_open: 3,
    offers_total: 40,
    purchase_orders: 7,
    pending_approvals: 2,
    savings: { initial: "1000", final: "900", savings: 100, savings_pct: 10, savings_amount: "100000" },
    cycle_time_days: 6.5,
  },
  // No chart data: recharts needs a layout engine jsdom does not have, and this file is about
  // the states of the cards around it, not about the chart.
  spend: { by_supplier: [], by_category: [], by_plant: [], total: "5000" },
  price_trends: [],
};

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <MemoryRouter>
          <DashboardPage />
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

describe("dashboard states", () => {
  beforeEach(() => {
    apiMock.get.mockReset();
  });

  it("shows a loading block, not an empty dashboard, while the numbers are in flight", async () => {
    apiMock.get.mockImplementation(() => new Promise(() => undefined));

    renderPage();

    await waitFor(() => expect(document.querySelector('[aria-busy="true"]')).toBeTruthy());
  });

  it("says the dashboard failed instead of rendering zeros", async () => {
    apiMock.get.mockRejectedValue(Object.assign(new Error("Internal Server Error"), { status: 500 }));

    renderPage();

    expect(await screen.findByText("Internal Server Error")).toBeTruthy();
    expect(screen.getByRole("button", { name: "إعادة المحاولة" })).toBeTruthy();
  });

  it("keeps the numbers on screen and reports a failed agent-runs card", async () => {
    apiMock.get.mockImplementation((path: string) => {
      const target = String(path);
      if (target.startsWith("/api/v1/dashboard")) return Promise.resolve(payload);
      if (target.startsWith("/api/v1/agent-runs")) {
        return Promise.reject(Object.assign(new Error("runs are unavailable"), { status: 500 }));
      }
      return Promise.resolve({ items: [], total: 0, page: 1, page_size: 8 });
    });

    renderPage();

    expect(await screen.findByText("runs are unavailable")).toBeTruthy();
    // The rest of the screen is unaffected by one card's failure.
    expect(screen.getByText("طلبات عروض جارية")).toBeTruthy();
  });

  it("reports a failed approvals card the same way", async () => {
    apiMock.get.mockImplementation((path: string) => {
      const target = String(path);
      if (target.startsWith("/api/v1/dashboard")) return Promise.resolve(payload);
      if (target.startsWith("/api/v1/approvals")) {
        return Promise.reject(Object.assign(new Error("approvals are unavailable"), { status: 500 }));
      }
      return Promise.resolve({ items: [], total: 0, page: 1, page_size: 8 });
    });

    renderPage();

    expect(await screen.findByText("approvals are unavailable")).toBeTruthy();
  });

  it("names the spend figure as committed, not as money already spent", async () => {
    apiMock.get.mockImplementation((path: string) => {
      const target = String(path);
      if (target.startsWith("/api/v1/dashboard")) return Promise.resolve(payload);
      return Promise.resolve({ items: [], total: 0, page: 1, page_size: 8 });
    });

    renderPage();

    // The figure moves when an order is placed and does not move when it is paid, so it is a
    // commitment. A bare currency amount here reads as cash out, which it is not.
    const label = await screen.findByText(/ملتزم به/);
    expect(label.textContent).toContain("5,000");
    // The card used to print its own title twice; the subtitle now says what the figure covers.
    expect(screen.getByText("آخر 90 يومًا")).toBeTruthy();
    // One title, not the same phrase twice: the card printed its title as its own subtitle.
    expect(screen.getAllByText("الإنفاق حسب الفئة")).toHaveLength(1);
  });
});
