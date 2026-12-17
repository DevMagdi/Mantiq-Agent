import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import i18n from "../i18n";

/**
 * The audit trail has a screen, and a broken chain is a row, not a boolean.
 *
 * `/api/v1/audit` and `/audit/verify` shipped with a hash chain behind them and no screen: the only
 * trail-shaped thing in the product was the agent activity feed, which records what the assistant
 * did rather than what people changed. These tests hold the page to the two things an operator needs
 * from it - the entries themselves, and, when verification fails, which row broke and why.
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
      user: { id: "u1", email: "auditor@nile.example.com", roles: ["auditor"], permissions: ["audit:read"], tenant: { name: "Nile", slug: "nile", currency: "EGP" } },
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
import AuditPage from "./AuditPage";

const ROWS = [
  {
    id: "audit-1",
    created_at: "2026-12-16T09:15:00Z",
    actor_type: "user",
    actor_label: "omar@nile.example.com",
    action: "supplier.created",
    entity_type: "supplier",
    entity_id: "9f1c2d3e-aaaa-bbbb-cccc-000000000001",
    before: null,
    after: { name: "Ezz Steel Distribution", country: "EG" },
    ip: "10.0.0.7",
    request_id: "req_1",
  },
  {
    id: "audit-2",
    created_at: "2026-12-16T09:20:00Z",
    actor_type: "user",
    actor_label: "hala@nile.example.com",
    action: "approval.decided",
    entity_type: "approval",
    entity_id: "9f1c2d3e-aaaa-bbbb-cccc-000000000002",
    before: { status: "pending" },
    after: { status: "approved" },
    ip: "10.0.0.8",
    request_id: "req_2",
  },
];

const HEALTHY = { ok: true, checked: 2, total: 2, head: "9c1f0a" };
const BROKEN = {
  ok: false,
  checked: 42,
  total: 90,
  head: "deadbeef",
  broken_at: "audit-42",
  broken_action: "invoice.approved",
  broken_at_time: "2026-12-15T22:04:00Z",
  reason: "row_hash_mismatch",
};

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <MemoryRouter>
          <AuditPage />
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

describe("audit trail screen", () => {
  beforeEach(() => {
    apiMock.get.mockReset();
    apiMock.get.mockImplementation((path = "") =>
      Promise.resolve(path.startsWith("/api/v1/audit/verify")
        ? HEALTHY
        : { items: ROWS, total: ROWS.length, page: 1, page_size: 50 }),
    );
  });

  it("lists the entries with who did what to which record", async () => {
    renderPage();

    expect(await screen.findByText("supplier.created")).toBeTruthy();
    expect(screen.getByText("approval.decided")).toBeTruthy();
    expect(screen.getByText(/omar@nile.example.com/)).toBeTruthy();
  });

  it("opens an entry and shows the before and after it recorded", async () => {
    renderPage();

    fireEvent.click(await screen.findByText("approval.decided"));

    await waitFor(() => expect(screen.getByText(/"pending"/)).toBeTruthy());
    expect(screen.getByText(/"approved"/)).toBeTruthy();
  });

  it("says a healthy chain is healthy, with the head hash an operator can publish", async () => {
    renderPage();

    fireEvent.click(screen.getByRole("button", { name: /verify chain/i }));

    expect(await screen.findByText(/recomputed to the head hash/i)).toBeTruthy();
    expect(screen.getByText("9c1f0a")).toBeTruthy();
  });

  it("names the row that broke the chain and why, instead of just failing", async () => {
    apiMock.get.mockImplementation((path = "") =>
      Promise.resolve(path.startsWith("/api/v1/audit/verify")
        ? BROKEN
        : { items: ROWS, total: ROWS.length, page: 1, page_size: 50 }),
    );
    renderPage();

    fireEvent.click(screen.getByRole("button", { name: /verify chain/i }));

    expect(await screen.findByText(/chain is broken at one row/i)).toBeTruthy();
    expect(screen.getByTestId("audit-broken-row").textContent).toBe("audit-42");
    expect(screen.getByText("invoice.approved")).toBeTruthy();
    expect(screen.getByText(/does not match its contents/i)).toBeTruthy();
    expect(screen.getByText("42 / 90")).toBeTruthy();
  });

  it("sends the filter the operator typed, and never asks for a page below one", async () => {
    renderPage();
    await screen.findByText("supplier.created");

    fireEvent.change(screen.getByLabelText(/action starts with/i), { target: { value: "approval" } });
    fireEvent.click(screen.getByRole("button", { name: /^filter$/i }));

    await waitFor(() =>
      expect(apiMock.get.mock.calls.some(([path]) => String(path).includes("action=approval"))).toBe(true),
    );
    const auditCalls = apiMock.get.mock.calls
      .map(([path]) => String(path))
      .filter((path) => path.startsWith("/api/v1/audit?"));
    expect(auditCalls.every((path) => /[?&]page=[1-9]/.test(path))).toBe(true);
  });
});
