import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ReactElement } from "react";
import "../i18n";

const { apiMock, state } = vi.hoisted(() => ({
  apiMock: { get: vi.fn(), post: vi.fn(), put: vi.fn(), patch: vi.fn(), delete: vi.fn(), download: vi.fn() },
  state: { permissions: [] as string[] },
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
      user: { id: "u1", email: "admin@nile.example.com", roles: ["admin"], permissions: state.permissions, tenant: { name: "Nile", slug: "nile" } },
      status: "authenticated",
      challenge: null,
      login: vi.fn(),
      verifyMfa: vi.fn(),
      logout: vi.fn(),
      refreshUser: vi.fn(),
      can: (permission: string) => state.permissions.includes(permission),
    }),
  };
});

import { ToastProvider } from "@/components/ui";
import SettingsPage from "./SettingsPage";

/**
 * The two settings panels that can destroy something: revoking a key, and saving the language-model
 * provider. Both used to look successful while losing state, so these tests are written against what
 * is on the screen, in the language the product actually defaults to.
 */
const key = {
  id: "k1",
  name: "ERP integration",
  prefix: "sk_live_ab",
  scopes: ["read"],
  created_at: new Date().toISOString(),
  revoked_at: null,
  last_used_at: null,
};

const llmConfig = {
  items: [
    {
      id: "c1",
      provider: "anthropic",
      model: "claude-sonnet-4",
      base_url: "",
      is_default: true,
      is_self_hosted: false,
      monthly_token_budget: 5_000_000,
      tokens_used: 1200,
      has_key: true,
    },
  ],
  platform_default: { provider: "fake", model: "fake-1" },
};

function renderPage(element: ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 }, mutations: { retry: 0 } } });
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>{element}</ToastProvider>
    </QueryClientProvider>,
  );
}

describe("API key panel", () => {
  beforeEach(() => {
    apiMock.get.mockReset();
    apiMock.post.mockReset();
    apiMock.delete.mockReset();
    state.permissions = ["admin:api_keys"];
  });

  it("shows a loading block, not an empty table, while the keys are still in flight", async () => {
    apiMock.get.mockImplementation(() => new Promise(() => undefined));

    renderPage(<SettingsPage />);

    await waitFor(() => expect(document.querySelector('[aria-busy="true"]')).toBeTruthy());
    expect(screen.queryByText("لا توجد بيانات بعد")).toBeNull();
  });

  it("says the list failed to load instead of showing no keys", async () => {
    apiMock.get.mockRejectedValue(Object.assign(new Error("Internal Server Error"), { status: 500 }));

    renderPage(<SettingsPage />);

    expect(await screen.findByText("Internal Server Error")).toBeTruthy();
    expect(screen.queryByText("لا توجد بيانات بعد")).toBeNull();
  });

  it("asks before revoking, and a dismissed dialog revokes nothing", async () => {
    apiMock.get.mockResolvedValue({ items: [key], total: 1, page: 1, page_size: 50 });
    apiMock.delete.mockResolvedValue(undefined);

    renderPage(<SettingsPage />);
    fireEvent.click(await screen.findByRole("button", { name: "إلغاء المفتاح" }));

    const dialog = await screen.findByRole("alertdialog");
    expect(within(dialog).getByText("إلغاء هذا المفتاح؟")).toBeTruthy();
    expect(within(dialog).getByText(/ERP integration/)).toBeTruthy();
    expect(apiMock.delete).not.toHaveBeenCalled();

    fireEvent.click(within(dialog).getByRole("button", { name: "إلغاء" }));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    expect(apiMock.delete).not.toHaveBeenCalled();
  });

  it("does not force an Arabic key name into left-to-right order", async () => {
    const arabic = { ...key, id: "k9", name: "مفتاح المستودع", prefix: "sk_live_zz" };
    apiMock.get.mockResolvedValue({ items: [arabic], total: 1, page: 1, page_size: 50 });

    renderPage(<SettingsPage />);
    fireEvent.click(await screen.findByRole("button", { name: "إلغاء المفتاح" }));

    const dialog = await screen.findByRole("alertdialog");
    const name = within(dialog).getByText("مفتاح المستودع");
    // The name is the admin's own text, so it must follow the paragraph's direction. Only the
    // machine prefix is isolated; forcing the line to ltr put an Arabic name on the left.
    expect(name.closest('[dir="ltr"]')).toBeNull();
    const prefix = within(dialog).getByText("sk_live_zz…");
    expect(prefix.getAttribute("dir")).toBe("ltr");
    expect(name.compareDocumentPosition(prefix) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("revokes once, and only after the confirmation", async () => {
    apiMock.get.mockResolvedValue({ items: [key], total: 1, page: 1, page_size: 50 });
    let settle: (value: unknown) => void = () => undefined;
    apiMock.delete.mockImplementation(
      () => new Promise((resolve) => {
        settle = resolve;
      }),
    );

    renderPage(<SettingsPage />);
    fireEvent.click(await screen.findByRole("button", { name: "إلغاء المفتاح" }));
    const dialog = await screen.findByRole("alertdialog");
    const confirm = within(dialog).getByRole("button", { name: "إلغاء المفتاح" });
    fireEvent.click(confirm);
    fireEvent.click(confirm);

    await waitFor(() => expect(apiMock.delete).toHaveBeenCalledTimes(1));
    expect(apiMock.delete.mock.calls[0]?.[0]).toBe("/api/v1/api-keys/k1");

    settle(undefined);
    expect(await screen.findByText("تم إلغاء المفتاح.")).toBeTruthy();
  });

  it("cannot start a second revoke while the first is in flight", async () => {
    apiMock.get.mockResolvedValue({ items: [key], total: 1, page: 1, page_size: 50 });
    let settle: (value: unknown) => void = () => undefined;
    apiMock.delete.mockImplementation(
      () => new Promise((resolve) => {
        settle = resolve;
      }),
    );

    renderPage(<SettingsPage />);
    const row = (await screen.findByRole("button", { name: "إلغاء المفتاح" })) as HTMLButtonElement;
    fireEvent.click(row);
    const dialog = await screen.findByRole("alertdialog");
    const confirm = within(dialog).getAllByRole("button", { name: "إلغاء المفتاح" }).pop() as HTMLElement;
    fireEvent.click(confirm);

    await waitFor(() => expect(apiMock.delete).toHaveBeenCalledTimes(1));
    // The row is held down until the request settles, so it cannot open a second confirmation.
    await waitFor(() => expect(row.disabled).toBe(true));
    fireEvent.click(row);
    expect(screen.queryByRole("alertdialog")).toBeNull();
    expect(apiMock.delete).toHaveBeenCalledTimes(1);

    settle(undefined);
    await waitFor(() => expect(row.disabled).toBe(false));
  });

  it("lets the admin dismiss the one-time key once it is stored", async () => {
    apiMock.get.mockResolvedValue({ items: [], total: 0, page: 1, page_size: 50 });
    apiMock.post.mockResolvedValue({ id: "k2", api_key: "sk_live_zzz", note: "" });

    renderPage(<SettingsPage />);
    fireEvent.change(await screen.findByLabelText("اسم المفتاح"), { target: { value: "ERP" } });
    fireEvent.click(screen.getByRole("button", { name: "إنشاء مفتاح" }));
    await screen.findByText("sk_live_zzz");

    // The plaintext should not stay in component state once the admin has stored it somewhere.
    fireEvent.click(screen.getByRole("button", { name: "حفظته" }));

    await waitFor(() => expect(screen.queryByText("sk_live_zzz")).toBeNull());
  });

  it("says the copy failed instead of pretending it worked", async () => {
    apiMock.get.mockResolvedValue({ items: [], total: 0, page: 1, page_size: 50 });
    apiMock.post.mockResolvedValue({ id: "k2", api_key: "sk_live_zzz", note: "" });
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText: vi.fn().mockRejectedValue(new Error("denied")) },
    });

    renderPage(<SettingsPage />);
    fireEvent.change(await screen.findByLabelText("اسم المفتاح"), { target: { value: "ERP" } });
    fireEvent.click(screen.getByRole("button", { name: "إنشاء مفتاح" }));
    await screen.findByText("sk_live_zzz");

    fireEvent.click(screen.getByRole("button", { name: "نسخ مفاتيح API" }));

    expect(await screen.findByText("تعذّر النسخ. حدّد النص وانسخه يدويًا.")).toBeTruthy();
    expect(screen.queryByText("تم النسخ")).toBeNull();
  });
});

describe("billing panel", () => {
  beforeEach(() => {
    apiMock.get.mockReset();
    apiMock.post.mockReset();
    state.permissions = ["admin:billing"];
  });

  it("asks before issuing an invoice, and says so plainly afterwards", async () => {
    apiMock.get.mockImplementation((path: string) => {
      if (String(path).startsWith("/api/v1/billing/usage")) {
        return Promise.resolve({ plan: "growth", plan_price: "2500", limits: {}, usage: {}, subscription: null });
      }
      if (String(path).startsWith("/api/v1/billing/invoices")) {
        return Promise.resolve({ items: [], total: 0, page: 1, page_size: 50 });
      }
      return Promise.resolve({ items: [] });
    });
    apiMock.post.mockResolvedValue({ ok: true });

    renderPage(<SettingsPage />);
    fireEvent.click(await screen.findByRole("button", { name: "الفواتير" }));

    const dialog = await screen.findByRole("alertdialog");
    expect(within(dialog).getByText("إصدار هذه الفاتورة؟")).toBeTruthy();
    expect(apiMock.post).not.toHaveBeenCalled();

    fireEvent.click(within(dialog).getByRole("button", { name: "الفواتير" }));

    await waitFor(() => expect(apiMock.post).toHaveBeenCalledWith("/api/v1/billing/invoices"));
    // Not "Save": the screen issued a document, and the toast should say which one.
    expect(await screen.findByText("تم إصدار الفاتورة.")).toBeTruthy();
  });
});

describe("language model panel", () => {
  beforeEach(() => {
    apiMock.get.mockReset();
    apiMock.put.mockReset();
    state.permissions = ["admin:llm"];
  });

  it("keeps the stored key by omitting it, and says so on the screen", async () => {
    apiMock.get.mockResolvedValue(llmConfig);
    apiMock.put.mockResolvedValue({ ok: true });

    renderPage(<SettingsPage />);

    expect(await screen.findByText("فيه مفتاح محفوظ لهذا المزوّد. سيبه فاضي والمفتاح المحفوظ هيفضل زي ما هو.")).toBeTruthy();

    // Nothing changed yet, so there is nothing to save - once the form has taken its values from
    // the payload. Before that effect runs the form is empty and reads as a change, so the
    // assertion waits instead of sampling the frame between render and hydration.
    const save = screen.getByRole("button", { name: "حفظ" }) as HTMLButtonElement;
    await waitFor(() => expect(save.disabled).toBe(true));

    fireEvent.change(screen.getByLabelText("النموذج"), { target: { value: "claude-opus-4" } });
    fireEvent.click(screen.getByRole("button", { name: "حفظ" }));

    await waitFor(() => expect(apiMock.put).toHaveBeenCalledTimes(1));
    const payload = apiMock.put.mock.calls[0]?.[1] as Record<string, unknown>;
    expect(payload.model).toBe("claude-opus-4");
    // The regression this guards: an empty string here replaced a working key with nothing.
    expect("api_key" in payload).toBe(false);
  });

  it("offers no form until it has the values to put in it", async () => {
    let deliver: (value: unknown) => void = () => undefined;
    apiMock.get.mockImplementation(() => new Promise((resolve) => { deliver = resolve; }));

    renderPage(<SettingsPage />);
    // Nothing to save, so nothing to save with: the panel shows a loading block, not an empty form
    // whose Save button would overwrite the stored model with an empty one.
    expect(screen.queryByRole("button", { name: "حفظ" })).toBeNull();

    deliver(llmConfig);

    // The form arrives already holding the stored values, and Save arrives disabled with it.
    const model = (await screen.findByLabelText("النموذج")) as HTMLInputElement;
    expect(model.value).toBe("claude-sonnet-4");
    expect((screen.getByRole("button", { name: "حفظ" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("sends the key when the admin types a new one", async () => {
    apiMock.get.mockResolvedValue(llmConfig);
    apiMock.put.mockResolvedValue({ ok: true });

    renderPage(<SettingsPage />);
    fireEvent.change(await screen.findByLabelText("مفتاح API"), { target: { value: "sk-ant-new" } });
    fireEvent.click(screen.getByRole("button", { name: "حفظ" }));

    await waitFor(() => expect(apiMock.put).toHaveBeenCalledTimes(1));
    expect((apiMock.put.mock.calls[0]?.[1] as Record<string, unknown>).api_key).toBe("sk-ant-new");
  });

  it("clears the typed key once it is stored, so the next save does not resend it", async () => {
    apiMock.get.mockResolvedValue(llmConfig);
    apiMock.put.mockResolvedValue({ ok: true });

    renderPage(<SettingsPage />);
    const keyField = (await screen.findByLabelText("مفتاح API")) as HTMLInputElement;
    fireEvent.change(keyField, { target: { value: "sk-ant-new" } });
    fireEvent.click(screen.getByRole("button", { name: "حفظ" }));

    await waitFor(() => expect(apiMock.put).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(keyField.value).toBe(""));
  });

  it("surfaces an expired session on save instead of claiming success", async () => {
    apiMock.get.mockResolvedValue(llmConfig);
    apiMock.put.mockRejectedValue(Object.assign(new Error("Session expired"), { status: 401 }));

    renderPage(<SettingsPage />);
    fireEvent.change(await screen.findByLabelText("مفتاح API"), { target: { value: "sk-ant-new" } });
    fireEvent.click(screen.getByRole("button", { name: "حفظ" }));

    expect(await screen.findByText("Session expired")).toBeTruthy();
  });
});
