import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import i18n from "../i18n";

/**
 * The two savings numbers say what they are.
 *
 * The analytics table printed a fixed 12.5% in its savings column for every buyer with a positive
 * award total, and the dashboard card was labelled "against budget" while its figure was measured
 * against the requisition estimate (or, for RFQs with no estimate, the highest offer). These tests
 * hold the screens to the API's own numbers: the percentage shown is the one that was computed, the
 * card names the baseline it used, and a row with no baseline says so instead of inventing one.
 */

// The screens are read in English here: the assertions are about what the text says, and the
// catalogue's default language is Arabic.
beforeAll(async () => {
  await i18n.changeLanguage("en");
});

const { apiMock } = vi.hoisted(() => ({
  apiMock: {
    get: vi.fn(),
    post: vi.fn(),
    put: vi.fn(),
    patch: vi.fn(),
    delete: vi.fn(),
    download: vi.fn(),
  },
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
      user: { id: "u1", email: "manager@nile.example.com", roles: ["procurement_manager"], permissions: ["*"], tenant: { name: "Nile", slug: "nile", currency: "EGP" } },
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
import AnalyticsPage from "./AnalyticsPage";
import DashboardPage from "./DashboardPage";

const SAVINGS = {
  items: [
    { name: "Omar Khaled", orders: 2, amount: "950000", baseline: "1000000", savings: "50000", savings_pct: 5 },
    { name: "Hala Mansour", orders: 1, amount: "300000", baseline: "0", savings: "0", savings_pct: null },
  ],
};

function analyticsAnswer(path: string): unknown {
  if (path.startsWith("/api/v1/analytics/savings-by-buyer")) return SAVINGS;
  if (path.startsWith("/api/v1/analytics/spend")) return { by_supplier: [], by_category: [], by_plant: [], total: "0" };
  if (path.startsWith("/api/v1/analytics/trends")) return { items: [] };
  if (path.startsWith("/api/v1/analytics/forecast")) return { points: [], method: "none", based_on: 0 };
  return { items: [] };
}

const BY_BUYER = [
  { name: "Omar Khaled", orders: 3, amount: "950000", baseline: "1000000", savings: "50000", savings_pct: 5 },
  { name: "Hala Mansour", orders: 1, amount: "300000", baseline: "0", savings: "0", savings_pct: null },
];

function dashboardAnswer(basis: "requisition_estimate" | "none"): unknown {
  return {
    kpis: {
      period_days: 90,
      rfqs_total: 1,
      rfqs_open: 1,
      offers_total: 1,
      purchase_orders: 0,
      pending_approvals: 0,
      savings: {
        initial: "0",
        final: "0",
        savings: 0,
        savings_pct: 0,
        savings_amount: "0",
        basis,
        rfqs_counted: 0,
        rfqs_without_baseline: 1,
      },
      cycle_time_days: null,
    },
    spend: { by_supplier: [], by_category: [], by_plant: [], total: "0" },
    price_trends: [],
    savings_by_buyer: BY_BUYER,
    recent_rfqs: [],
  };
}

function renderPage(element: React.ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <MemoryRouter>{element}</MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

describe("savings figures say what they measure", () => {
  beforeEach(() => {
    apiMock.get.mockReset();
  });

  it("shows the computed saving per buyer, never a fixed 12.5%", async () => {
    apiMock.get.mockImplementation((path = "") => Promise.resolve(analyticsAnswer(path)));
    renderPage(<AnalyticsPage />);

    expect(await screen.findByText(/50,000\.00 · 5\.0%/)).toBeTruthy();
    expect(screen.queryByText(/12\.5%/)).toBeNull();
  });

  it("says a buyer has no baseline instead of printing a percentage for them", async () => {
    apiMock.get.mockImplementation((path = "") => Promise.resolve(analyticsAnswer(path)));
    renderPage(<AnalyticsPage />);

    expect(await screen.findByText(/no estimate/i)).toBeTruthy();
  });

  it("labels the dashboard card with the baseline the API used", async () => {
    apiMock.get.mockImplementation((path = "") =>
      Promise.resolve(path.startsWith("/api/v1/dashboard") ? dashboardAnswer("requisition_estimate") : { items: [] }),
    );
    renderPage(<DashboardPage />);

    // The KPI hint and the card body both carry it; either is enough, the point is that it is the
    // estimate and not the budget.
    expect((await screen.findAllByText(/against requisition estimate/i)).length).toBeGreaterThan(0);
    expect(screen.queryByText(/against budget/i)).toBeNull();
  });

  it("heads the by-buyer table with what each column actually holds", async () => {
    // The headers said "Offers received" over an awarded-RFQ count and "Total" over the awarded
    // value, and the card promised savings with no savings column - three false claims on the
    // landing page. This asserts the header and the value under it, together.
    apiMock.get.mockImplementation((path = "") =>
      Promise.resolve(path.startsWith("/api/v1/dashboard") ? dashboardAnswer("requisition_estimate") : { items: [] }),
    );
    renderPage(<DashboardPage />);

    const table = await screen.findByRole("table");
    expect(within(table).getByText("RFQs awarded")).toBeTruthy();
    expect(within(table).getByText("Awarded")).toBeTruthy();
    expect(within(table).getByText("Saved vs. estimate")).toBeTruthy();
    // Omar: 3 awarded RFQs - not the 3 offers the old header would have claimed, and not a count of
    // purchase orders either.
    const omar = within(table).getByText("Omar Khaled").closest("tr") as HTMLElement;
    expect(within(omar).getByText("3")).toBeTruthy();
    expect(within(omar).getByText(/950,000\.00/)).toBeTruthy();
    expect(within(omar).getByText(/50,000\.00 · 5\.0%/)).toBeTruthy();
    // Hala has no baseline: the cell says so rather than printing a percentage.
    const hala = within(table).getByText("Hala Mansour").closest("tr") as HTMLElement;
    expect(within(hala).getByText(/no estimate/i)).toBeTruthy();
    // And the old labels are gone from this table.
    expect(within(table).queryByText(/Offers received/i)).toBeNull();
    expect(within(table).queryByText(/^Total$/)).toBeNull();
  });

  it("prints an em dash, not zero, on the savings card when no award has a baseline", async () => {
    apiMock.get.mockImplementation((path = "") =>
      Promise.resolve(path.startsWith("/api/v1/dashboard") ? dashboardAnswer("none") : { items: [] }),
    );
    renderPage(<DashboardPage />);

    // With no baseline the saving is unknown, and "EGP 0.00" plus a 0.0% trend would read as "we
    // saved nothing" - a claim nobody can support. The card prints the dash money() already returns
    // for null. Scoped to the card: the spend total beside it is a real zero.
    const card = (await screen.findByText(/Savings realised/i)).closest(".kpi-card") as HTMLElement;
    expect(within(card).getByText("—")).toBeTruthy();
    expect(within(card).queryByText(/0\.00/)).toBeNull();
    expect(within(card).queryByText(/0\.0%/)).toBeNull();
  });

  it("says there is nothing to compare against when no award has an estimate", async () => {
    apiMock.get.mockImplementation((path = "") =>
      Promise.resolve(path.startsWith("/api/v1/dashboard") ? dashboardAnswer("none") : { items: [] }),
    );
    renderPage(<DashboardPage />);

    expect((await screen.findAllByText(/no estimate to compare against/i)).length).toBeGreaterThan(0);
  });
});
