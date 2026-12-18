import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ReactElement } from "react";
import "../i18n";
import i18n from "../i18n";

const { apiMock, canMock } = vi.hoisted(() => ({
  apiMock: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), put: vi.fn(), delete: vi.fn(), download: vi.fn() },
  canMock: vi.fn(() => true),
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
      user: { id: "u1", email: "manager@nile.example.com", full_name: "Manager", roles: ["procurement_manager"], permissions: [], tenant: { name: "Nile", slug: "nile" } },
      status: "authenticated",
      challenge: null,
      login: vi.fn(),
      verifyMfa: vi.fn(),
      logout: vi.fn(),
      refreshUser: vi.fn(),
      can: canMock,
    }),
  };
});

import { ToastProvider } from "@/components/ui";
import { money } from "@/lib/format";
import BudgetsPage from "./BudgetsPage";
import BudgetDetailPage from "./BudgetDetailPage";
import { BudgetOverrideDrawer } from "@/components/BudgetOverrideDrawer";
import { BudgetCoding } from "@/components/BudgetCoding";
import type { Budget, BudgetLedgerPage, RequisitionCoding } from "@/lib/types";

function budget(overrides: Partial<Budget> = {}): Budget {
  return {
    id: "b1",
    code: "B-2026-01",
    name: "Steel envelope",
    name_ar: "مظروف الصلب",
    status: "active",
    period_start: "2026-01-01T00:00:00Z",
    period_end: "2026-12-31T00:00:00Z",
    amount: "250000.0000",
    currency: "EGP",
    notes: "",
    created_at: "2026-01-02T09:00:00Z",
    cost_center_id: "cc-1",
    cost_center_code: "CC100",
    cost_center_name: "Fabrication",
    cost_center_name_ar: "التصنيع",
    category_code: "CAT-STEEL",
    category_name: "Steel",
    category_name_ar: "صلب",
    state: {
      budget_id: "b1",
      code: "B-2026-01",
      currency: "EGP",
      cap: "250000.0000",
      committed: "100000.0000",
      consumed: "50000.0000",
      available: "100000.0000",
      pct_committed: 40,
      pct_consumed: 20,
      pct_available: 40,
      pct_used: 60,
      over_cap: false,
      enforcement_enabled: false,
    },
    ledger_entries: 2,
    last_movement_at: "2026-03-02T10:00:00Z",
    overrides_available: true,
    ...overrides,
  };
}

const ledgerPage: BudgetLedgerPage = {
  items: [
    {
      id: "e1",
      kind: "commit",
      amount: "100000.0000",
      currency: "EGP",
      rate_to_base: "1.0000000000",
      amount_base: "100000.0000",
      ref_type: "requisition",
      ref_id: "3f2a9c11-0000-0000-0000-000000000000",
      actor_type: "user",
      actor_id: "9a8b7c6d",
      reason: "requisition PR-2026-00009",
      created_at: "2026-03-02T10:00:00Z",
    },
    {
      id: "e2",
      kind: "consume",
      amount: "50000.0000",
      currency: "EGP",
      rate_to_base: "1.0000000000",
      amount_base: "50000.0000",
      ref_type: "invoice",
      ref_id: "aa11bb22-0000-0000-0000-000000000000",
      actor_type: "system",
      actor_id: null,
      reason: "OVERRIDE: urgent plant shutdown spares",
      created_at: "2026-03-04T12:00:00Z",
      override: {
        override_id: "ov-1",
        budget_id: "b1",
        ref_type: "invoice",
        ref_id: "aa11bb22-0000-0000-0000-000000000000",
        amount: "50000.0000",
        currency: "EGP",
        reason: "urgent plant shutdown spares",
        granted_by: "5f4e3d2c",
      },
    },
  ],
  total: 2,
  page: 1,
  page_size: 25,
  budget: { id: "b1", code: "B-2026-01", currency: "EGP" },
  totals: { commit: "100000.0000", consume: "50000.0000" },
  kinds: ["commit", "consume", "release", "adjust"],
};

function wrap(element: ReactElement, path = "/budgets") {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 }, mutations: { retry: 0 } },
  });
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <MemoryRouter initialEntries={[path]}>
          <Routes>
            <Route path="/budgets" element={element} />
            <Route path="/budgets/:id" element={element} />
          </Routes>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

beforeEach(async () => {
  apiMock.get.mockReset();
  apiMock.post.mockReset();
  apiMock.patch.mockReset();
  canMock.mockReturnValue(true);
  await i18n.changeLanguage("ar");
});

describe("budget list", () => {
  it("shows the three numbers per envelope and flags the one over its cap", async () => {
    const over = budget({
      id: "b2",
      code: "B-2026-02",
      name: "Consumables",
      name_ar: "مستهلكات",
      state: {
        ...budget().state,
        budget_id: "b2",
        cap: "1000.0000",
        committed: "1200.0000",
        consumed: "0.0000",
        available: "-200.0000",
        pct_used: 120,
        over_cap: true,
      },
    });
    apiMock.get.mockResolvedValue({ items: [budget(), over], total: 2, page: 1, page_size: 200 });

    wrap(<BudgetsPage />);

    expect(await screen.findByText("B-2026-01")).toBeTruthy();
    expect(screen.getByText("B-2026-02")).toBeTruthy();
    // Arabic labels, never the raw API field names.
    expect(screen.getAllByText("السقف").length).toBeGreaterThan(0);
    expect(screen.queryByText("committed")).toBeNull();
    // The over-cap row shows the negative balance in the danger ink token.
    const cells = screen.getAllByText(money("-200", "EGP", "ar"));
    expect(cells.length).toBeGreaterThan(0);
    expect(cells[0]?.className).toContain("danger-ink");
  });

  it("keeps currencies apart instead of adding them together", async () => {
    const usd = budget({
      id: "b3",
      code: "B-USD-01",
      name: "Import",
      name_ar: "استيراد",
      currency: "USD",
      amount: "10000.0000",
      state: { ...budget().state, budget_id: "b3", currency: "USD", cap: "10000.0000" },
    });
    apiMock.get.mockResolvedValue({ items: [budget(), usd], total: 2, page: 1, page_size: 200 });

    wrap(<BudgetsPage />);
    await screen.findByText("B-2026-01");

    const capKpi = screen.getAllByText(money(250000, "EGP", "ar"))[0];
    expect(capKpi).toBeTruthy();
    expect(screen.getAllByText(money(10000, "USD", "ar")).length).toBeGreaterThan(0);
    // A single mixed number would be wrong; 260,000 of nothing must not appear.
    expect(screen.queryByText(money(260000, "EGP", "ar"))).toBeNull();
  });
});

describe("budget detail", () => {
  it("renders cap, committed, consumed and available with the utilisation and the off switch", async () => {
    apiMock.get.mockImplementation(async (path: string) => {
      if (path.includes("/ledger")) return ledgerPage;
      return budget();
    });

    wrap(<BudgetDetailPage />, "/budgets/b1");

    expect(await screen.findByText("B-2026-01")).toBeTruthy();
    expect(screen.getAllByText(money("250000", "EGP", "ar")).length).toBeGreaterThan(0);
    expect(screen.getAllByText(money("100000", "EGP", "ar")).length).toBeGreaterThan(0);
    expect(screen.getAllByText(money("50000", "EGP", "ar")).length).toBeGreaterThan(0);
    expect(screen.getByText("60.0% من السقف")).toBeTruthy();
    expect(screen.getByText(/التطبيق غير مفعّل/)).toBeTruthy();
  });

  it("translates every movement and document type and shows who granted the override", async () => {
    apiMock.get.mockImplementation(async (path: string) => {
      if (path.includes("/ledger")) return ledgerPage;
      return budget();
    });

    wrap(<BudgetDetailPage />, "/budgets/b1");
    await screen.findByText("B-2026-01");

    const table = document.querySelector("table.table-dense") as HTMLElement;
    expect(within(table).getByText("التزام")).toBeTruthy();
    expect(within(table).getByText("استهلاك")).toBeTruthy();
    expect(within(table).getByText("طلب شراء")).toBeTruthy();
    expect(within(table).getByText("فاتورة")).toBeTruthy();
    // No raw enum token anywhere in the ledger.
    expect(within(table).queryByText("commit")).toBeNull();
    expect(within(table).queryByText("purchase_order")).toBeNull();
    // The override is visible, with the reason and the person, not only in the database.
    expect(within(table).getByText("استثناء")).toBeTruthy();
    expect(within(table).getByText("urgent plant shutdown spares")).toBeTruthy();
    expect(within(table).getByText(/منحه/)).toBeTruthy();
  });

  it("filters the drill-down by movement kind through the API", async () => {
    apiMock.get.mockImplementation(async (path: string) => {
      if (path.includes("/ledger")) return ledgerPage;
      return budget();
    });

    wrap(<BudgetDetailPage />, "/budgets/b1");
    await screen.findByText("B-2026-01");

    fireEvent.click(screen.getByRole("button", { name: "إفراج" }));
    await waitFor(() => {
      const paths = apiMock.get.mock.calls.map((call) => String(call[0]));
      expect(paths.some((path) => path.includes("/ledger") && path.includes("kind=release"))).toBe(true);
    });
  });
});

describe("override flow", () => {
  it("refuses to grant until a document, a ceiling and a real reason are given", async () => {
    wrap(
      <BudgetOverrideDrawer open onClose={() => undefined} budget={budget()} onGranted={() => undefined} />,
    );

    const confirm = screen.getByRole("button", { name: /منح الاستثناء/ }) as HTMLButtonElement;
    expect(confirm.disabled).toBe(true);

    fireEvent.change(screen.getByLabelText("رقم المستند"), { target: { value: "pr-42" } });
    fireEvent.change(screen.getByLabelText("سقف هذا المستند"), { target: { value: "50000" } });
    fireEvent.change(screen.getByLabelText("السبب"), { target: { value: "short" } });
    expect(confirm.disabled).toBe(true);
    expect(screen.getByText("اكتب سببًا لا يقل عن 10 أحرف")).toBeTruthy();

    fireEvent.change(screen.getByLabelText("السبب"), {
      target: { value: "plant shutdown, approved by the plant director" },
    });
    expect(confirm.disabled).toBe(false);
  });

  it("posts the grant with the reason and the named document", async () => {
    apiMock.post.mockResolvedValue({ override_id: "ov-1" });
    const onGranted = vi.fn();
    wrap(
      <BudgetOverrideDrawer open onClose={() => undefined} budget={budget()} onGranted={onGranted} />,
    );

    fireEvent.change(screen.getByLabelText("نوع المستند"), { target: { value: "purchase_order" } });
    fireEvent.change(screen.getByLabelText("رقم المستند"), { target: { value: "po-77" } });
    fireEvent.change(screen.getByLabelText("سقف هذا المستند"), { target: { value: "90000" } });
    fireEvent.change(screen.getByLabelText("السبب"), {
      target: { value: "approved by the plant director outside the envelope" },
    });
    fireEvent.click(screen.getByRole("button", { name: /منح الاستثناء/ }));

    await waitFor(() => expect(apiMock.post).toHaveBeenCalled());
    const [path, body] = apiMock.post.mock.calls[0] as [string, Record<string, unknown>];
    expect(path).toBe("/api/v1/budgets/b1/overrides");
    expect(body).toMatchObject({
      ref_type: "purchase_order",
      ref_id: "po-77",
      amount: "90000",
      reason: "approved by the plant director outside the envelope",
    });
    expect(onGranted).toHaveBeenCalled();
  });
});

describe("requisition coding", () => {
  const coding: RequisitionCoding = {
    pr_id: "pr1",
    code: "PR-2026-00009",
    status: "clarifying",
    total_estimate: "410000.0000",
    currency: "EGP",
    cost_center_id: null,
    cost_center_code: null,
    cost_center_name: "",
    cost_center_name_ar: "",
    category_code: null,
    category_name: "",
    category_name_ar: "",
    coded: false,
    locked: false,
    budget: null,
    enforcement: { mode: "off", source: "deployment_default", enforced: false, effect: "records_only" },
    commitment: { committed: false },
  };

  it("shows the envelope the coding resolves to, and warns before the request goes over it", async () => {
    apiMock.get.mockImplementation(async (path: string) => {
      if (path.includes("/coding")) {
        return { ...coding, coded: true, cost_center_id: "cc-1", cost_center_code: "CC100", category_code: "CAT-STEEL", budget: budget() };
      }
      return {
        cost_centers: [{ id: "cc-1", code: "CC100", name: "Fabrication", name_ar: "التصنيع" }],
        categories: [{ code: "CAT-STEEL", name: "Steel", name_ar: "صلب" }],
      };
    });

    wrap(<BudgetCoding prId="pr1" onChanged={async () => undefined} />);

    expect(await screen.findByText(/يُحمَّل على B-2026-01/)).toBeTruthy();
    expect(screen.getByText(/المتاح الآن/)).toBeTruthy();
    // 410,000 estimated against 100,000 available: the shortfall is stated, not left to arithmetic.
    const warning = screen.getByText(/يتجاوز المتاح بمقدار/);
    expect(warning.textContent).toContain(money(310000, "EGP", "ar"));
  });

  it("saves the cost centre and category through the coding endpoint", async () => {
    apiMock.get.mockImplementation(async (path: string) => {
      if (path.includes("/coding")) return coding;
      return {
        cost_centers: [{ id: "cc-1", code: "CC100", name: "Fabrication", name_ar: "التصنيع" }],
        categories: [{ code: "CAT-STEEL", name: "Steel", name_ar: "صلب" }],
      };
    });
    apiMock.patch.mockResolvedValue({ ...coding, coded: true, cost_center_id: "cc-1" });
    const onChanged = vi.fn(async () => undefined);

    wrap(<BudgetCoding prId="pr1" onChanged={onChanged} />);
    await screen.findByLabelText("مركز التكلفة");

    fireEvent.change(screen.getByLabelText("مركز التكلفة"), { target: { value: "cc-1" } });
    fireEvent.change(screen.getByLabelText("الفئة"), { target: { value: "CAT-STEEL" } });
    fireEvent.click(screen.getByRole("button", { name: /حفظ الترميز/ }));

    await waitFor(() => expect(apiMock.patch).toHaveBeenCalled());
    const [path, body] = apiMock.patch.mock.calls[0] as [string, Record<string, unknown>];
    expect(path).toBe("/api/v1/requests/pr1/coding");
    expect(body).toEqual({ cost_center_id: "cc-1", category_code: "CAT-STEEL" });
    expect(onChanged).toHaveBeenCalled();
  });

  it("locks the coding once the requisition is committed", async () => {
    apiMock.get.mockImplementation(async (path: string) => {
      if (path.includes("/coding")) return { ...coding, coded: true, locked: true, budget: budget() };
      return { cost_centers: [], categories: [] };
    });

    wrap(<BudgetCoding prId="pr1" onChanged={async () => undefined} />);

    expect(await screen.findByText("هذا الطلب ملتزم به بالفعل ولا يمكن إعادة ترميزه")).toBeTruthy();
    expect((screen.getByLabelText("مركز التكلفة") as HTMLSelectElement).disabled).toBe(true);
    expect(screen.queryByRole("button", { name: /حفظ الترميز/ })).toBeNull();
  });
});
