import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

const { apiMock } = vi.hoisted(() => ({
  apiMock: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), put: vi.fn(), delete: vi.fn(), download: vi.fn() },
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
      user: { id: "u1", email: "admin@nile.example.com", roles: ["admin"], permissions: ["*"], tenant: { name: "Nile", slug: "nile" } },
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

import "../i18n";
import { ToastProvider } from "@/components/ui";
import AdminPage from "./AdminPage";

/**
 * Deactivating a colleague is reversible, but only by an admin who notices they are gone: the
 * person is signed out and cannot sign in until someone reactivates them. Reactivating, which
 * cannot lock anybody out, goes straight through.
 */
const user = {
  id: "u2",
  email: "buyer@nile.example.com",
  full_name: "Nour Adel",
  full_name_ar: "نور عادل",
  job_title: "Buyer",
  roles: ["buyer"],
  is_active: true,
  last_login_at: null,
};

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 }, mutations: { retry: 0 } } });
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <MemoryRouter>
          <AdminPage />
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

describe("editing a user", () => {
  beforeEach(() => {
    apiMock.get.mockReset();
    apiMock.patch.mockReset();
    apiMock.get.mockImplementation((path: string) => {
      if (String(path).startsWith("/api/v1/users")) return Promise.resolve({ items: [user], total: 1 });
      if (String(path).startsWith("/api/v1/roles")) {
        return Promise.resolve({ items: [{ code: "buyer", name: "Buyer", name_ar: "مشتري", permissions: [] }] });
      }
      if (String(path).startsWith("/api/v1/admin/email-config")) {
        return Promise.reject(Object.assign(new Error("Not Found"), { status: 404 }));
      }
      return Promise.resolve({ items: [] });
    });
    apiMock.patch.mockResolvedValue({ ok: true });
  });

  it("offers no save until something differs, and offers it once it does", async () => {
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "الأدوار" }));

    const save = () => screen.getByRole("button", { name: "حفظ" }) as HTMLButtonElement;
    await waitFor(() => expect(save().disabled).toBe(true));

    fireEvent.change(screen.getByLabelText("المسمى الوظيفي"), { target: { value: "Senior Buyer" } });
    await waitFor(() => expect(save().disabled).toBe(false));
  });
});

describe("deactivating a user", () => {
  beforeEach(() => {
    apiMock.get.mockReset();
    apiMock.patch.mockReset();
    apiMock.get.mockImplementation((path: string) => {
      if (String(path).startsWith("/api/v1/users")) return Promise.resolve({ items: [user], total: 1 });
      if (String(path).startsWith("/api/v1/admin/email-config")) {
        return Promise.reject(Object.assign(new Error("Not Found"), { status: 404 }));
      }
      return Promise.resolve({ items: [] });
    });
    apiMock.patch.mockResolvedValue({ ok: true });
  });

  it("asks first, and a dismissed dialog deactivates nobody", async () => {
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "إيقاف" }));

    const dialog = await screen.findByRole("alertdialog");
    expect(within(dialog).getByText("تعطيل هذا المستخدم؟")).toBeTruthy();
    expect(within(dialog).getByText(/Nour Adel/)).toBeTruthy();
    expect(apiMock.patch).not.toHaveBeenCalled();

    fireEvent.click(within(dialog).getByRole("button", { name: "إلغاء" }));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    expect(apiMock.patch).not.toHaveBeenCalled();
  });

  it("deactivates once, only after the confirmation", async () => {
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "إيقاف" }));
    const dialog = await screen.findByRole("alertdialog");
    const confirm = within(dialog).getByRole("button", { name: "إيقاف" });
    fireEvent.click(confirm);
    fireEvent.click(confirm);

    await waitFor(() => expect(apiMock.patch).toHaveBeenCalledTimes(1));
    expect(apiMock.patch.mock.calls[0]?.[0]).toBe("/api/v1/users/u2");
    expect(apiMock.patch.mock.calls[0]?.[1]).toEqual({ is_active: false });
  });
});
