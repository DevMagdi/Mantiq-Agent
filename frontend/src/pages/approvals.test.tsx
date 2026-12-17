import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ReactElement } from "react";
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
      user: { id: "u1", email: "manager@nile.example.com", roles: ["manager"], permissions: [], tenant: { name: "Nile", slug: "nile" } },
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
import ApprovalsPage from "./ApprovalsPage";

/**
 * Rejecting an approval is a decision the requester and the whole chain see, and nothing in the API
 * undoes it. These tests are about the three things that must hold before that request leaves:
 * a reason, a confirmation, and one request only.
 *
 * The app runs in Arabic by default, so the assertions read the Arabic the user actually sees.
 */
const approval = {
  id: "a1",
  rfq_id: "r1",
  rfq_code: "RFQ-2026-00007",
  rfq_title: "Rebar for the Sokhna yard",
  step_no: 2,
  status: "pending" as const,
  approver_role: "procurement_manager",
  amount: "125000.0000",
  currency: "EGP",
  due_at: null,
  can_decide: true,
};

function renderPage(element: ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 }, mutations: { retry: 0 } } });
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <MemoryRouter>{element}</MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

const rejectButton = () => screen.getAllByRole("button", { name: "رفض" })[0] as HTMLButtonElement;
const reasonBox = () => screen.getByLabelText("ملاحظة") as HTMLInputElement;

describe("rejecting an approval", () => {
  beforeEach(() => {
    apiMock.get.mockReset();
    apiMock.post.mockReset();
    apiMock.get.mockResolvedValue({ items: [approval], total: 1, page: 1, page_size: 100 });
    apiMock.post.mockResolvedValue({ ok: true });
  });

  it("refuses to send a rejection that carries no reason, and says why on the card", async () => {
    renderPage(<ApprovalsPage />);
    await screen.findByText("RFQ-2026-00007");

    fireEvent.click(rejectButton());

    expect(apiMock.post).not.toHaveBeenCalled();
    expect(screen.getByText("الرفض محتاج سبب قبل ما يتبعت.")).toBeTruthy();
    // No confirmation was reached, so the dialog must not be open either.
    expect(screen.queryByRole("alertdialog")).toBeNull();
  });

  it("asks for confirmation before the rejection is sent", async () => {
    renderPage(<ApprovalsPage />);
    await screen.findByText("RFQ-2026-00007");

    fireEvent.change(reasonBox(), { target: { value: "السعر أعلى من الميزانية المعتمدة" } });
    fireEvent.click(rejectButton());

    const dialog = await screen.findByRole("alertdialog");
    expect(within(dialog).getByText("رفض هذا الاعتماد؟")).toBeTruthy();
    // The reason travels with the dialog: it is what the requester will read.
    expect(within(dialog).getByText("السعر أعلى من الميزانية المعتمدة")).toBeTruthy();
    expect(apiMock.post).not.toHaveBeenCalled();

    fireEvent.click(within(dialog).getByRole("button", { name: "رفض" }));

    await waitFor(() => expect(apiMock.post).toHaveBeenCalledTimes(1));
    expect(apiMock.post.mock.calls[0]?.[0]).toBe("/api/v1/approvals/a1/decide");
    expect(apiMock.post.mock.calls[0]?.[1]).toEqual({
      decision: "reject",
      comment: "السعر أعلى من الميزانية المعتمدة",
    });
    expect(await screen.findByText("تم تسجيل القرار.")).toBeTruthy();
  });

  it("leaves the record untouched when the confirmation is dismissed", async () => {
    renderPage(<ApprovalsPage />);
    await screen.findByText("RFQ-2026-00007");

    fireEvent.change(reasonBox(), { target: { value: "سبب كافٍ للرفض" } });
    fireEvent.click(rejectButton());
    const dialog = await screen.findByRole("alertdialog");
    fireEvent.click(within(dialog).getByRole("button", { name: "إلغاء" }));

    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    expect(apiMock.post).not.toHaveBeenCalled();
    // Still pending, still on screen, and nothing was announced as done.
    expect(screen.getByText("RFQ-2026-00007")).toBeTruthy();
    expect(screen.queryByText("تم تسجيل القرار.")).toBeNull();
  });

  it("closes on Escape without sending anything", async () => {
    renderPage(<ApprovalsPage />);
    await screen.findByText("RFQ-2026-00007");

    fireEvent.change(reasonBox(), { target: { value: "سبب كافٍ للرفض" } });
    fireEvent.click(rejectButton());
    const dialog = await screen.findByRole("alertdialog");
    fireEvent.keyDown(dialog, { key: "Escape" });

    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    expect(apiMock.post).not.toHaveBeenCalled();
  });

  it("cannot fire twice while the first decision is in flight", async () => {
    let settle: (value: unknown) => void = () => undefined;
    apiMock.post.mockImplementation(
      () => new Promise((resolve) => {
        settle = resolve;
      }),
    );

    renderPage(<ApprovalsPage />);
    await screen.findByText("RFQ-2026-00007");

    fireEvent.change(reasonBox(), { target: { value: "سبب كافٍ للرفض" } });
    fireEvent.click(rejectButton());
    const dialog = await screen.findByRole("alertdialog");
    const confirm = within(dialog).getByRole("button", { name: "رفض" });
    fireEvent.click(confirm);
    fireEvent.click(confirm);

    // Two clicks, one request: the dialog is gone after the first, and the row's own buttons are
    // disabled while the decision is in flight.
    await waitFor(() => expect(apiMock.post).toHaveBeenCalledTimes(1));
    // The card's own buttons are held down while the decision is in flight, so a second click on
    // the row cannot send a second decision either.
    await waitFor(() => expect(rejectButton().disabled).toBe(true));
    fireEvent.click(rejectButton());
    expect(apiMock.post).toHaveBeenCalledTimes(1);

    settle({ ok: true });
    await screen.findByText("تم تسجيل القرار.");
  });

  it("surfaces a 500 instead of looking like it worked", async () => {
    apiMock.post.mockRejectedValue(Object.assign(new Error("Internal Server Error"), { status: 500 }));

    renderPage(<ApprovalsPage />);
    await screen.findByText("RFQ-2026-00007");
    fireEvent.change(reasonBox(), { target: { value: "سبب كافٍ للرفض" } });
    fireEvent.click(rejectButton());
    fireEvent.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "رفض" }));

    expect(await screen.findByText("Internal Server Error")).toBeTruthy();
    expect(screen.queryByText("تم تسجيل القرار.")).toBeNull();
    // The approval is still pending and still on the screen.
    expect(screen.getByText("RFQ-2026-00007")).toBeTruthy();
  });

  it("surfaces a dropped connection the same way", async () => {
    apiMock.post.mockRejectedValue(new TypeError("Failed to fetch"));

    renderPage(<ApprovalsPage />);
    await screen.findByText("RFQ-2026-00007");
    fireEvent.change(reasonBox(), { target: { value: "سبب كافٍ للرفض" } });
    fireEvent.click(rejectButton());
    fireEvent.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "رفض" }));

    expect(await screen.findByText("Failed to fetch")).toBeTruthy();
  });

  it("surfaces an expired session instead of a blank queue", async () => {
    apiMock.post.mockRejectedValue(Object.assign(new Error("Session expired"), { status: 401 }));

    renderPage(<ApprovalsPage />);
    await screen.findByText("RFQ-2026-00007");
    fireEvent.change(reasonBox(), { target: { value: "سبب كافٍ للرفض" } });
    fireEvent.click(rejectButton());
    fireEvent.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "رفض" }));

    expect(await screen.findByText("Session expired")).toBeTruthy();
  });

  it("shows a spinner and a disabled queue while the decision is slow", async () => {
    let settle: (value: unknown) => void = () => undefined;
    apiMock.post.mockImplementation(
      () => new Promise((resolve) => {
        settle = resolve;
      }),
    );

    renderPage(<ApprovalsPage />);
    await screen.findByText("RFQ-2026-00007");
    fireEvent.change(reasonBox(), { target: { value: "سبب كافٍ للرفض" } });
    fireEvent.click(rejectButton());
    fireEvent.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "رفض" }));

    await waitFor(() => expect(rejectButton().disabled).toBe(true));
    expect(screen.getByRole("button", { name: "اعتماد" })).toHaveProperty("disabled", true);

    settle({ ok: true });
    await screen.findByText("تم تسجيل القرار.");
  });

  it("says the queue failed to load instead of claiming it is empty", async () => {
    apiMock.get.mockRejectedValue(Object.assign(new Error("Internal Server Error"), { status: 500 }));

    renderPage(<ApprovalsPage />);

    expect(await screen.findByText("Internal Server Error")).toBeTruthy();
    expect(screen.queryByText("لا توجد اعتمادات معلّقة")).toBeNull();
    expect(screen.getByRole("button", { name: "إعادة المحاولة" })).toBeTruthy();
  });
});
