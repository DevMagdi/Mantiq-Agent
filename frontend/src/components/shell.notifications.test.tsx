import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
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
      user: { id: "u1", email: "buyer@nile.example.com", full_name: "Buyer", roles: ["buyer"], permissions: ["*"], tenant: { name: "Nile", slug: "nile", plan: "growth" } },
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

vi.mock("@/lib/realtime", () => ({ useRealtime: () => false }));

import { ToastProvider } from "@/components/ui";
import { Shell } from "./Shell";

/**
 * The bell is the one place a user learns something happened while they were not looking. A feed
 * that failed to load used to render as "nothing here yet", which is the opposite of true.
 */
const notification = {
  id: "n1",
  kind: "reply.received",
  title: "New supplier reply",
  title_ar: "رد جديد من مورد",
  body: "",
  link: "/rfqs/r9",
  read_at: null,
  created_at: new Date().toISOString(),
};

function renderShell() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <MemoryRouter initialEntries={["/"]}>
          <Routes>
            <Route element={<Shell />}>
              <Route index element={<div>home-screen</div>} />
              <Route path="/rfqs/r9" element={<div>rfq-detail-screen</div>} />
            </Route>
          </Routes>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

const openBell = () => fireEvent.click(screen.getByRole("button", { name: "الإشعارات" }));

describe("notification bell", () => {
  beforeEach(() => {
    apiMock.get.mockReset();
    apiMock.post.mockReset();
  });

  it("says the feed failed instead of claiming there is nothing new", async () => {
    apiMock.get.mockRejectedValue(Object.assign(new Error("Internal Server Error"), { status: 500 }));

    renderShell();
    await screen.findByText("home-screen");
    openBell();

    expect(await screen.findByText("Internal Server Error")).toBeTruthy();
    expect(screen.queryByText("لا توجد بيانات بعد")).toBeNull();
    expect(screen.getByRole("button", { name: "إعادة المحاولة" })).toBeTruthy();
  });

  it("reports a failed mark-all-read instead of doing nothing", async () => {
    apiMock.get.mockResolvedValue({ items: [notification], unread: 1 });
    apiMock.post.mockRejectedValue(Object.assign(new Error("Internal Server Error"), { status: 500 }));

    renderShell();
    await screen.findByText("home-screen");
    openBell();
    fireEvent.click(await screen.findByRole("button", { name: "تعليم الكل كمقروء" }));

    expect(await screen.findByText("Internal Server Error")).toBeTruthy();
  });

  it("still opens the notification when marking it read fails", async () => {
    apiMock.get.mockResolvedValue({ items: [notification], unread: 1 });
    apiMock.post.mockRejectedValue(Object.assign(new Error("Internal Server Error"), { status: 500 }));

    renderShell();
    await screen.findByText("home-screen");
    openBell();
    fireEvent.click(await screen.findByText("رد جديد من مورد"));

    // The click's purpose was to open the RFQ; a failed bookkeeping write must not swallow it.
    expect(await screen.findByText("rfq-detail-screen")).toBeTruthy();
    expect(await screen.findByText("Internal Server Error")).toBeTruthy();
  });

  it("closes on Escape", async () => {
    apiMock.get.mockResolvedValue({ items: [notification], unread: 1 });

    renderShell();
    await screen.findByText("home-screen");
    openBell();
    await screen.findByText("رد جديد من مورد");

    fireEvent.keyDown(document, { key: "Escape" });

    await waitFor(() => expect(screen.queryByText("رد جديد من مورد")).toBeNull());
  });

  it("closes when the pointer goes elsewhere on the page", async () => {
    apiMock.get.mockResolvedValue({ items: [notification], unread: 1 });

    renderShell();
    await screen.findByText("home-screen");
    openBell();
    await screen.findByText("رد جديد من مورد");

    fireEvent.mouseDown(document.body);

    await waitFor(() => expect(screen.queryByText("رد جديد من مورد")).toBeNull());
  });
});
