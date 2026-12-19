import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import "../i18n";

const { apiMock, authMock } = vi.hoisted(() => ({
  apiMock: { get: vi.fn(), post: vi.fn(), put: vi.fn(), patch: vi.fn(), delete: vi.fn(), download: vi.fn() },
  //: Flipped by the tests that need a reader without the permissions the approval endpoint requires.
  authMock: { can: (_permission: string): boolean => true },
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
      can: (permission: string) => authMock.can(permission),
    }),
  };
});

import { ToastProvider } from "@/components/ui";
import RfqDetailPage from "./RfqDetailPage";

const rfq = {
  id: "r1",
  code: "RFQ-2026-00007",
  title: "Rebar",
  status: "replied",
  mode: "semi_auto",
  currency: "EGP",
  deadline: "2026-12-20",
  incoterm: "DAP",
  payment_terms: "net 30",
  delivery_location: "6th of October plant",
  pr: { id: "pr1", code: "PR-2026-00012", title: "Rebar for slab" },
  lines: [
    { id: "l1", line_no: 1, description: "Rebar 12mm", quantity: "40.0000", uom: "ton", target_price: "250.0000", taxonomy_code: "MAT-REBAR-12" },
  ],
  suppliers: [
    { invitation_id: "i1", supplier_id: "s1", name: "Suez Metal Works", name_ar: "مصنع السويس للمعادن", channel: "whatsapp", status: "replied", sent_at: "2026-12-02T10:00:00Z", reminder_count: 0 },
  ],
  offers: [],
  messages: [
    { id: "m1", direction: "inbound", channel: "whatsapp", status: "received", body: "245 EGP per ton, DAP, 14 days", author_type: "supplier", created_at: "2026-12-03T11:20:00Z" },
  ],
  policy: null,
};

const comparison = {
  rfq: { id: "r1", code: "RFQ-2026-00007", title: "Rebar", currency: "EGP", status: "replied", weights: { price: 0.6 } },
  columns: [
    {
      offer_id: "o1",
      supplier_id: "s1",
      supplier_name: "Suez Metal Works",
      supplier_name_ar: "مصنع السويس للمعادن",
      status: "received",
      currency: "EGP",
      lead_time_days: 14,
      validity_date: "2026-12-31",
      subtotal: "9800.0000",
      landed_cost: "10000.0000",
      tco_total: "10100.0000",
      weighted_score: 88.5,
      score_breakdown: { price: 90 },
      rank: 1,
      is_best_value: true,
      is_low_confidence: false,
      extraction_id: "x1",
    },
  ],
  rows: [],
  ranking: [],
  blocked_for_low_confidence: false,
};

const extraction = {
  id: "x1",
  rfq_id: "r1",
  supplier_id: "s1",
  supplier_name: "Suez Metal Works",
  status: "needs_review",
  confidence: 0.62,
  needs_review: true,
  issues: ["lead_time_days"],
  source_kind: "whatsapp",
  created_at: "2026-12-03T11:21:00Z",
};

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 }, mutations: { retry: 0 } } });
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <MemoryRouter initialEntries={["/rfqs/r1"]}>
          <Routes>
            <Route path="/rfqs/:id" element={<RfqDetailPage />} />
          </Routes>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

function mockApi() {
  apiMock.get.mockImplementation((path: string) => {
    const target = String(path);
    if (target.endsWith("/comparison")) return Promise.resolve(comparison);
    if (target.startsWith("/api/v1/extractions?")) return Promise.resolve({ items: [extraction], total: 1 });
    if (target.startsWith("/api/v1/extractions/")) return Promise.resolve({ ...extraction, fields: [] });
    if (target.endsWith("/channels")) return Promise.resolve({ rfq_id: "r1", rfq_code: "RFQ-2026-00007", items: [], channels_in_use: [], mixed_channels: false });
    if (target.startsWith("/api/v1/templates/library")) return Promise.resolve({ channels: [], items: {}, total: 0 });
    if (target.endsWith("/policy")) return Promise.resolve({ policy: null });
    if (target.startsWith("/api/v1/rfqs/r1")) return Promise.resolve(rfq);
    return Promise.resolve({ items: [] });
  });
}

/** The same API, with the RFQ or the comparison carrying what one test needs it to carry. */
function mockApiVariant(patch: { rfq?: Record<string, unknown>; comparison?: Record<string, unknown> } = {}) {
  const rfqData = { ...rfq, ...(patch.rfq ?? {}) };
  const comparisonData = { ...comparison, ...(patch.comparison ?? {}) };
  apiMock.get.mockImplementation((path: string) => {
    const target = String(path);
    if (target.endsWith("/comparison")) return Promise.resolve(comparisonData);
    if (target.startsWith("/api/v1/extractions")) return Promise.resolve({ items: [], total: 0 });
    if (target.endsWith("/channels")) return Promise.resolve({ rfq_id: "r1", rfq_code: "RFQ-2026-00007", items: [], channels_in_use: [], mixed_channels: false });
    if (target.startsWith("/api/v1/templates/library")) return Promise.resolve({ channels: [], items: {}, total: 0 });
    if (target.endsWith("/policy")) return Promise.resolve({ policy: null });
    if (target.startsWith("/api/v1/rfqs/r1")) return Promise.resolve(rfqData);
    return Promise.resolve({ items: [] });
  });
}

function tabAt(index: number) {
  return screen.getAllByRole("tab")[index] as HTMLElement;
}

describe("rfq detail", () => {
  beforeEach(() => {
    // The award bar remembers the method and the shares per RFQ in sessionStorage, so one test's
    // split award would otherwise decide what the next test sees.
    sessionStorage.clear();
    apiMock.get.mockReset();
    apiMock.post.mockReset();
    apiMock.put.mockReset();
    authMock.can = () => true;
    mockApi();
    apiMock.post.mockResolvedValue({ ok: true });
    apiMock.put.mockResolvedValue({ ok: true });
  });

  it("shows the request, its lines and the suppliers it went to", async () => {
    renderPage();
    expect(await screen.findByText(/RFQ-2026-00007/)).toBeTruthy();
    expect(screen.getByText("Rebar 12mm")).toBeTruthy();
    expect(screen.getAllByText(/مصنع السويس للمعادن/).length).toBeGreaterThan(0);
    expect(screen.getByText(/MAT-REBAR-12/)).toBeTruthy();
  });

  it("does not offer to dispatch an RFQ that is already sent", async () => {
    renderPage();
    await screen.findByText(/RFQ-2026-00007/);
    expect(screen.queryByRole("button", { name: /إرسال للموردين/ })).toBeNull();
  });

  it("dispatches a draft once, and only on the click", async () => {
    mockApi();
    apiMock.get.mockImplementation((path: string) => {
      const target = String(path);
      if (target.endsWith("/comparison")) return Promise.resolve(comparison);
      if (target.startsWith("/api/v1/extractions")) return Promise.resolve({ items: [], total: 0 });
      if (target.endsWith("/channels")) return Promise.resolve({ rfq_id: "r1", rfq_code: "RFQ-2026-00007", items: [], channels_in_use: [], mixed_channels: false });
      if (target.startsWith("/api/v1/templates/library")) return Promise.resolve({ channels: [], items: {}, total: 0 });
      if (target.endsWith("/policy")) return Promise.resolve({ policy: null });
      if (target.startsWith("/api/v1/rfqs/r1")) return Promise.resolve({ ...rfq, status: "draft" });
      return Promise.resolve({ items: [] });
    });

    renderPage();
    const dispatch = await screen.findByRole("button", { name: /إرسال للموردين/ });
    expect(apiMock.post).not.toHaveBeenCalled();
    fireEvent.click(dispatch);
    await waitFor(() => expect(apiMock.post).toHaveBeenCalledTimes(1));
    expect(apiMock.post.mock.calls[0]?.[0]).toBe("/api/v1/rfqs/r1/dispatch");
  });

  it("records an offer a buyer took by phone, with the price on the line it belongs to", async () => {
    renderPage();
    await screen.findByText(/RFQ-2026-00007/);
    fireEvent.click(await screen.findByRole("button", { name: /تسجيل عرض/ }));

    const supplier = await screen.findByLabelText("المورد صاحب العرض");
    fireEvent.change(supplier, { target: { value: "s1" } });
    fireEvent.change(screen.getByLabelText("سعر الوحدة 1"), { target: { value: "20500" } });
    fireEvent.click(screen.getByRole("button", { name: /^حفظ$/ }));

    await waitFor(() => expect(apiMock.post).toHaveBeenCalledTimes(1));
    const [path, body] = apiMock.post.mock.calls[0] ?? [];
    expect(path).toBe("/api/v1/rfqs/r1/offers");
    expect(body.supplier_id).toBe("s1");
    expect(body.lines).toEqual([{ rfq_line_id: "l1", unit_price: "20500" }]);
    // The tax and register numbers are optional and left out when the buyer does not have them.
    expect(body.tax_registration_no).toBeUndefined();
  });

  it("does not crown a best value when every offer is low confidence", async () => {
    mockApiVariant({
      comparison: {
        blocked_for_low_confidence: true,
        columns: [
          { ...comparison.columns[0], is_best_value: false, is_low_confidence: true },
          { ...comparison.columns[0], offer_id: "o2", supplier_name: "Delta Steel", rank: 2,
            is_best_value: false, is_low_confidence: true },
        ],
      },
    });
    renderPage();
    await screen.findByText(/RFQ-2026-00007/);
    fireEvent.mouseDown(tabAt(1));
    fireEvent.click(tabAt(1));

    expect(await screen.findByText(/أفضل قيمة/)).toBeTruthy();
    // No column wears the gold badge: the tint follows is_best_value, and removing the fallback to
    // the first column is only proven by asserting that nothing carries it.
    const rankChips = Array.from(document.querySelectorAll(".chip")).filter((node) =>
      (node.textContent ?? "").startsWith("الترتيب"),
    );
    expect(rankChips.length).toBe(2);
    expect(rankChips.filter((node) => (node as HTMLElement).className.includes("bg-gold/10"))).toHaveLength(0);
    // The claim is about this RFQ, so it must not be made while the matrix says nobody can be trusted.
    expect(screen.queryByRole("button", { name: /جاهز للترسية/ })).toBeNull();
  });

  it("says it has no recommendation rather than naming an untrusted offer", async () => {
    mockApiVariant({
      comparison: {
        blocked_for_low_confidence: true,
        columns: [
          { ...comparison.columns[0], is_best_value: false, is_low_confidence: true },
          { ...comparison.columns[0], offer_id: "o2", supplier_name: "Delta Steel", rank: 2,
            is_best_value: false, is_low_confidence: true },
        ],
      },
    });
    apiMock.post.mockResolvedValueOnce({
      recommended: [],
      justification_en: "No recommendation: every offer is below the confidence threshold.",
      justification_ar: "لا توجد توصية: كل العروض أقل من حد الثقة.",
      number_violations: [],
    });
    renderPage();
    await screen.findByText(/RFQ-2026-00007/);
    fireEvent.mouseDown(tabAt(1));
    fireEvent.click(tabAt(1));
    fireEvent.click(await screen.findByRole("button", { name: /التوصية/ }));

    expect((await screen.findAllByText(/لا توجد توصية/)).length).toBeGreaterThan(0);
    expect(screen.queryByText(/^التوصية: /)).toBeNull();
  });

  it("does not offer to record an offer on an RFQ that is closed", async () => {
    mockApiVariant({ rfq: { status: "closed" } });
    renderPage();
    await screen.findByText(/RFQ-2026-00007/);
    expect(screen.queryByRole("button", { name: /تسجيل عرض/ })).toBeNull();
  });

  it("renders the comparison tab with the offers that came back", async () => {
    renderPage();
    await screen.findByText(/RFQ-2026-00007/);
    fireEvent.mouseDown(tabAt(1));
    fireEvent.click(tabAt(1));
    expect((await screen.findAllByText(/مصنع السويس للمعادن/)).length).toBeGreaterThan(0);
    expect(screen.getAllByText(/10,100/).length).toBeGreaterThan(0);
    // The approval bar is fed the offers the comparison returned; starve it and the bar disappears
    // from the tab with no other symptom.
    const bar = screen.getByRole("combobox");
    expect(within(bar).getAllByText(/مصنع السويس للمعادن/).length).toBeGreaterThan(0);
  });

  it("awards different shares to different suppliers and asks for approval once", async () => {
    mockApiVariant({
      comparison: {
        columns: [
          ...comparison.columns,
          { ...comparison.columns[0], offer_id: "o2", supplier_id: "s2", supplier_name: "Delta Steel",
            supplier_name_ar: "دلتا للصلب", tco_total: "12000.0000", rank: 2, is_best_value: false },
        ],
      },
    });
    renderPage();
    await screen.findByText(/RFQ-2026-00007/);
    fireEvent.mouseDown(tabAt(1));
    fireEvent.click(tabAt(1));
    // The split is a mode of the same bar, not a second screen: the manager switches it on, gives
    // each supplier a share, and the request that goes to the chain names those shares.
    const split = await screen.findByRole("button", { name: /ترسية مجزأة/ });
    fireEvent.click(split);
    const inputs = await screen.findAllByLabelText(/النسبة %/);
    expect(inputs.length).toBeGreaterThanOrEqual(2);
    fireEvent.change(inputs[0]!, { target: { value: "40" } });
    fireEvent.change(inputs[1]!, { target: { value: "60" } });
    const request = screen.getByRole("button", { name: /طلب اعتماد/ });
    await waitFor(() => expect((request as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(request);
    await waitFor(() => expect(apiMock.post).toHaveBeenCalled());
    const [url, body] = apiMock.post.mock.calls.at(-1)!;
    expect(String(url)).toContain("/request-approval");
    const payload = body as { offer_ids: string[]; split: { offer_id: string; share: number }[]; amount?: string };
    expect(payload.split.map((row) => row.share)).toEqual([0.4, 0.6]);
    expect(payload.offer_ids.length).toBe(2);
    expect(payload.amount).toBeUndefined();
  });

  it("refuses a split whose shares add up to more than the whole request", async () => {
    mockApiVariant({
      comparison: {
        columns: [
          ...comparison.columns,
          { ...comparison.columns[0], offer_id: "o2", supplier_id: "s2", supplier_name: "Delta Steel",
            supplier_name_ar: "دلتا للصلب", tco_total: "12000.0000", rank: 2, is_best_value: false },
        ],
      },
    });
    renderPage();
    await screen.findByText(/RFQ-2026-00007/);
    fireEvent.mouseDown(tabAt(1));
    fireEvent.click(tabAt(1));
    fireEvent.click(await screen.findByRole("button", { name: /ترسية مجزأة/ }));
    const inputs = await screen.findAllByLabelText(/النسبة %/);
    fireEvent.change(inputs[0]!, { target: { value: "70" } });
    fireEvent.change(inputs[1]!, { target: { value: "60" } });
    expect(await screen.findByText(/مجموعها ما يزيدش عن 100%/)).toBeTruthy();
    expect((screen.getByRole("button", { name: /طلب اعتماد/ }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("offers the award from the details screen, and it opens the comparison", async () => {
    renderPage();
    await screen.findByText(/RFQ-2026-00007/);
    const award = await screen.findByRole("button", { name: /جاهز للترسية/ });
    fireEvent.click(award);
    // It lands on the comparison, where the offers and the approval bar are - and the bar keeps its
    // own "Request approval", which is still the only thing that asks for anything.
    expect((await screen.findAllByText(/مصنع السويس للمعادن/)).length).toBeGreaterThan(0);
    expect(screen.getByRole("combobox")).toBeTruthy();
  });

  it("does not offer the award when no offer came back", async () => {
    mockApi();
    apiMock.get.mockImplementation((path: string) => {
      const target = String(path);
      if (target.endsWith("/comparison")) return Promise.resolve({ ...comparison, columns: [] });
      if (target.startsWith("/api/v1/extractions")) return Promise.resolve({ items: [], total: 0 });
      if (target.endsWith("/channels")) return Promise.resolve({ rfq_id: "r1", rfq_code: "RFQ-2026-00007", items: [], channels_in_use: [], mixed_channels: false });
      if (target.startsWith("/api/v1/templates/library")) return Promise.resolve({ channels: [], items: {}, total: 0 });
      if (target.endsWith("/policy")) return Promise.resolve({ policy: null });
      if (target.startsWith("/api/v1/rfqs/r1")) return Promise.resolve(rfq);
      return Promise.resolve({ items: [] });
    });

    renderPage();
    await screen.findByText(/RFQ-2026-00007/);
    expect(screen.queryByRole("button", { name: /جاهز للترسية/ })).toBeNull();
  });

  it("renders the extraction tab and opens the verification drawer for one row", async () => {
    renderPage();
    await screen.findByText(/RFQ-2026-00007/);
    fireEvent.mouseDown(tabAt(3));
    fireEvent.click(tabAt(3));
    const verify = await screen.findByRole("button", { name: /تأكيد/ });
    fireEvent.click(verify);
    await waitFor(() => expect(apiMock.get.mock.calls.some((call) => String(call[0]).startsWith("/api/v1/extractions/x1"))).toBe(true));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText(/Suez Metal Works/)).toBeTruthy();
  });

  it("renders the messages tab with the supplier reply", async () => {
    renderPage();
    await screen.findByText(/RFQ-2026-00007/);
    fireEvent.mouseDown(tabAt(4));
    fireEvent.click(tabAt(4));
    expect(await screen.findByText(/245 EGP per ton/)).toBeTruthy();
  });

  it("claims the request is ready to award when an offer came back, and only opens the comparison", async () => {
    renderPage();
    const ready = await screen.findByRole("button", { name: /جاهز للترسية/ });
    // The action is a claim plus a move. Nothing is sent by looking at the matrix.
    expect(apiMock.post).not.toHaveBeenCalled();
    fireEvent.click(ready);
    expect(tabAt(1).getAttribute("aria-selected")).toBe("true");
    expect((await screen.findAllByText(/مصنع السويس للمعادن/)).length).toBeGreaterThan(0);
    // On the comparison itself the action has nowhere to take you, so it steps out of the way and
    // the tab's own Request approval is the only primary action left.
    expect(screen.queryByRole("button", { name: /جاهز للترسية/ })).toBeNull();
    // The comparison's own Request approval is still there and still the only thing that asks.
    expect(screen.getByRole("button", { name: /طلب اعتماد/ })).toBeTruthy();
    expect(apiMock.post).not.toHaveBeenCalled();
  });

  it("does not claim readiness when no supplier answered", async () => {
    mockApiVariant({ rfq: { offers: [] }, comparison: { columns: [], rows: [], ranking: [] } });
    renderPage();
    await screen.findByText(/RFQ-2026-00007/);
    expect(screen.queryByRole("button", { name: /جاهز للترسية/ })).toBeNull();
  });

  it("does not claim readiness when every quote that came back was rejected", async () => {
    mockApiVariant({ comparison: { columns: [{ ...comparison.columns[0], status: "rejected" }] } });
    renderPage();
    await screen.findByText(/RFQ-2026-00007/);
    expect(screen.queryByRole("button", { name: /جاهز للترسية/ })).toBeNull();
  });

  it("does not claim readiness where the matrix says a price needs verifying first", async () => {
    mockApiVariant({ comparison: { blocked_for_low_confidence: true } });
    renderPage();
    await screen.findByText(/RFQ-2026-00007/);
    expect(screen.queryByRole("button", { name: /جاهز للترسية/ })).toBeNull();
    // The comparison itself stays reachable: the warning and the verification it asks for are there.
    fireEvent.mouseDown(tabAt(1));
    fireEvent.click(tabAt(1));
    expect(await screen.findByRole("button", { name: /طلب اعتماد/ })).toBeTruthy();
  });

  it("does not claim readiness on an RFQ that is already awarded", async () => {
    mockApiVariant({ rfq: { status: "closed" } });
    renderPage();
    await screen.findByText(/RFQ-2026-00007/);
    expect(screen.queryByRole("button", { name: /جاهز للترسية/ })).toBeNull();
  });

  it("does not claim readiness once an offer is marked selected, even if the stage lags", async () => {
    mockApiVariant({
      rfq: { status: "replied", offers: [{ id: "o1", supplier_id: "s1", currency: "EGP", subtotal: "9800", tco_total: "10100", lead_time_days: 14, validity_date: null, status: "selected" }] },
    });
    renderPage();
    await screen.findByText(/RFQ-2026-00007/);
    expect(screen.queryByRole("button", { name: /جاهز للترسية/ })).toBeNull();
  });

  it("does not claim readiness on a cancelled RFQ", async () => {
    mockApiVariant({ rfq: { status: "cancelled" } });
    renderPage();
    await screen.findByText(/RFQ-2026-00007/);
    expect(screen.queryByRole("button", { name: /جاهز للترسية/ })).toBeNull();
  });

  it("does not claim readiness on an expired RFQ", async () => {
    mockApiVariant({ rfq: { status: "expired" } });
    renderPage();
    await screen.findByText(/RFQ-2026-00007/);
    expect(screen.queryByRole("button", { name: /جاهز للترسية/ })).toBeNull();
  });

  it("does not claim readiness to someone who cannot start the approval chain", async () => {
    // Finance and the auditor can read the comparison but the endpoint refuses them `rfq:update`,
    // so "ready to award" would be a promise this reader cannot act on.
    authMock.can = (permission: string) => permission !== "rfq:update";
    renderPage();
    await screen.findByText(/RFQ-2026-00007/);
    expect(screen.queryByRole("button", { name: /جاهز للترسية/ })).toBeNull();
    // Nothing is taken away: the comparison tab and its own Request approval are still reachable.
    fireEvent.mouseDown(tabAt(1));
    fireEvent.click(tabAt(1));
    expect(await screen.findByRole("button", { name: /طلب اعتماد/ })).toBeTruthy();
  });

  it("says the request could not be read instead of rendering an empty RFQ", async () => {
    apiMock.get.mockImplementation((path: string) => {
      if (String(path).startsWith("/api/v1/rfqs/r1") && !String(path).endsWith("/comparison")) {
        return Promise.reject(new Error("Internal Server Error"));
      }
      return Promise.resolve({ items: [] });
    });
    renderPage();
    expect(await screen.findByText("Internal Server Error")).toBeTruthy();
  });
});
