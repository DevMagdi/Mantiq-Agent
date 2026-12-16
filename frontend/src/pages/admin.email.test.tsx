import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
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
      user: { id: "u1", email: "admin@pilot.procureai", full_name: "Admin", roles: ["admin"], permissions: [], tenant: { name: "Nile", slug: "nile" } },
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
import AdminPage from "./AdminPage";

const config = (over: Record<string, unknown> = {}) => ({
  configured: true,
  enabled: true,
  host: "smtp.example.com",
  port: 587,
  from_address: "buyer@nile.example.com",
  from_name: "Nile Buying",
  reply_to: "",
  username: "buyer@nile.example.com",
  auth_type: "password",
  use_tls: true,
  oauth_tenant_id: "",
  oauth_client_id: "",
  secret_set: true,
  updated_at: "2026-12-16T20:00:00Z",
  ...over,
});

function renderPage(ui: ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <ToastProvider>{ui}</ToastProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

async function openEmailTab() {
  const tab = await screen.findByRole("tab", { name: i18n.t("admin.tabs.email") });
  fireEvent.mouseDown(tab);
  fireEvent.focus(tab);
  fireEvent.click(tab);
  await screen.findByRole("tabpanel");
}

beforeEach(() => {
  apiMock.get.mockReset();
  apiMock.put.mockReset();
  apiMock.post.mockReset();
  canMock.mockReturnValue(true);
  apiMock.get.mockImplementation((path: string) => {
    if (path === "/api/v1/admin/email-config") return Promise.resolve(config());
    if (path === "/api/v1/roles") return Promise.resolve({ items: [] });
    if (path === "/api/v1/limits") return Promise.resolve({ items: [] });
    if (path === "/api/v1/users") return Promise.resolve({ items: [] });
    return Promise.resolve({ items: [] });
  });
});

describe("admin email configuration", () => {
  it("disables the test send and says why when the tenant has no usable sender", async () => {
    apiMock.get.mockImplementation((path: string) =>
      path === "/api/v1/admin/email-config"
        ? Promise.resolve(config({ configured: false, host: "", from_address: "" }))
        : Promise.resolve({ items: [] }),
    );
    renderPage(<AdminPage />);
    await openEmailTab();

    const button = await screen.findByRole("button", { name: i18n.t("admin.email.testSend") });
    expect((button as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getAllByText(i18n.t("admin.email.notConfigured")).length).toBeGreaterThan(0);
  });

  it("does not offer the email tab at all when the sender API is not in this build", async () => {
    const missing = Object.assign(new Error("Not Found"), { status: 404, code: "not_found", details: { status: 404 } });
    apiMock.get.mockImplementation((path: string) =>
      path === "/api/v1/admin/email-config" ? Promise.reject(missing) : Promise.resolve({ items: [] }),
    );
    renderPage(<AdminPage />);

    await screen.findByRole("tab", { name: i18n.t("admin.tabs.users") });
    await waitFor(() =>
      expect(screen.queryByRole("tab", { name: i18n.t("admin.tabs.email") })).toBeNull(),
    );
  });

  it("never shows the stored secret and keeps it when the field is left blank", async () => {
    apiMock.put.mockResolvedValue(config());
    renderPage(<AdminPage />);
    await openEmailTab();

    const secret = (await screen.findByLabelText(i18n.t("admin.email.secret"))) as HTMLInputElement;
    expect(secret.value).toBe("");
    expect(secret.type).toBe("password");
    expect(secret.placeholder).toBe(i18n.t("admin.email.secretSet"));

    const save = screen.getByRole("button", { name: i18n.t("common.save") });
    fireEvent.click(save);

    await waitFor(() => expect(apiMock.put).toHaveBeenCalled());
    const firstCall = apiMock.put.mock.calls[0] as unknown[] | undefined;
    const body = (firstCall?.[1] ?? {}) as Record<string, unknown>;
    expect(body.secret).toBe("");
    expect(body.host).toBe("smtp.example.com");
    expect(body.port).toBe(587);
  });

  it("shows what the mail server itself said when a test send is refused", async () => {
    const refusal = Object.assign(new Error("mailbox unavailable"), {
      code: "email_provider_refused",
      details: { code: "email_provider_refused", detail: "550 5.1.1 <buyer@nile.example.com>: mailbox unavailable" },
    });
    apiMock.post.mockRejectedValue(refusal);
    renderPage(<AdminPage />);
    await openEmailTab();

    fireEvent.click(await screen.findByRole("button", { name: i18n.t("admin.email.testSend") }));

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("550 5.1.1");
    expect(alert.textContent).toContain("email_provider_refused");
  });
});
