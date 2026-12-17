import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import i18n from "../i18n";

/**
 * Every figure on the dashboards is denominated in the tenant's own currency.
 *
 * The screens printed the literal "EGP" at every call site, so a Saudi or Emirati tenant read
 * Egyptian pounds beside its own numbers - the kind of detail a CFO notices in the first minute and
 * never trusts again. The tenant row already carries the code, so these tests sign in as a tenant
 * whose currency is SAR and read the screens: nothing may print EGP, and the money must print SAR.
 *
 * They render the real `AuthProvider`, so the path under test is the whole one: `/auth/me` carries
 * `tenant.currency`, the session holds it, the screen reads it.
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
  // A stored token means the provider restores the session through `/auth/me` instead of treating
  // the boot as anonymous.
  session: { get: () => "token", set: () => undefined, clear: () => undefined },
  hasCsrfCookie: () => true,
  refreshSession: async () => true,
}));

import { ToastProvider } from "@/components/ui";
import { AuthProvider } from "@/lib/session";
import DashboardPage from "./DashboardPage";
import AnalyticsPage from "./AnalyticsPage";

const USER = {
  id: "u1",
  email: "manager@riyadh.example.com",
  full_name: "Hala Mansour",
  roles: ["procurement_manager"],
  permissions: ["report:read", "audit:read", "approval:read"],
  tenant: { id: "t1", name: "Riyadh Industries", slug: "riyadh", locale: "en", timezone: "Asia/Riyadh", currency: "SAR" },
};

const DASHBOARD = {
  kpis: {
    period_days: 90,
    rfqs_total: 12,
    rfqs_open: 3,
    offers_total: 40,
    purchase_orders: 7,
    pending_approvals: 2,
    savings: {
      initial: "1000000",
      final: "950000",
      savings: 50000,
      savings_pct: 5,
      savings_amount: "50000",
      basis: "requisition_estimate",
      rfqs_counted: 4,
      rfqs_without_baseline: 0,
    },
    cycle_time_days: 6.5,
  },
  // No chart data on purpose: recharts needs a layout engine jsdom does not have, and this file is
  // about the currency printed beside the numbers, not about the charts.
  spend: { by_supplier: [], by_category: [], by_plant: [], total: "5000000" },
  price_trends: [],
  savings_by_buyer: [],
  recent_rfqs: [],
};

const ANALYTICS = {
  spend: { by_supplier: [], by_category: [], by_plant: [], total: "5000000" },
  trends: { items: [] },
  forecast: { points: [], method: "none", based_on: 0 },
  savings: {
    items: [
      { name: "Omar Khaled", orders: 2, amount: "950000", baseline: "1000000", savings: "50000", savings_pct: 5 },
      { name: "Hala Mansour", orders: 1, amount: "300000", baseline: "0", savings: "0", savings_pct: null },
    ],
  },
};

function answer(path: string): unknown {
  if (path.startsWith("/api/v1/auth/me")) return USER;
  if (path.startsWith("/api/v1/dashboard")) return DASHBOARD;
  if (path.startsWith("/api/v1/analytics/savings-by-buyer")) return ANALYTICS.savings;
  if (path.startsWith("/api/v1/analytics/spend")) return ANALYTICS.spend;
  if (path.startsWith("/api/v1/analytics/trends")) return ANALYTICS.trends;
  if (path.startsWith("/api/v1/analytics/forecast")) return ANALYTICS.forecast;
  return { items: [] };
}

function renderWithSession(element: React.ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <MemoryRouter>
          <AuthProvider>{element}</AuthProvider>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

describe("tenant currency", () => {
  beforeEach(() => {
    apiMock.get.mockReset();
    apiMock.get.mockImplementation((path = "") => Promise.resolve(answer(path)));
  });

  it("prints the dashboard in the tenant's currency, not in EGP", async () => {
    renderWithSession(<DashboardPage />);

    await waitFor(() => expect(screen.getAllByText(/SAR/).length).toBeGreaterThan(0));
    expect(screen.queryByText(/EGP/)).toBeNull();
  });

  it("prints the analytics screen in the tenant's currency, not in EGP", async () => {
    renderWithSession(<AnalyticsPage />);

    await waitFor(() => expect(screen.getAllByText(/SAR/).length).toBeGreaterThan(0));
    expect(screen.queryByText(/EGP/)).toBeNull();
  });
});
