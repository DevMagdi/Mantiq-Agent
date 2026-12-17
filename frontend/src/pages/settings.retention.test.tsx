import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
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
      user: { id: "u1", email: "admin@pilot.procureai", full_name: "Admin", roles: ["admin"], permissions: [], tenant: { name: "Nile", slug: "nile" } },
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
import { Retention } from "./SettingsPage";

/**
 * A row the user has not edited still shows a number, and Save is enabled on it.
 *
 * The panel used to send the edit buffer instead of the displayed value, so an untouched row sent
 * `retain_days: undefined`, the field vanished from the payload, and the API refused a save the
 * screen had offered. The screen looked healthy and the backend rejected the same state.
 */
describe("retention panel", () => {
  beforeEach(() => {
    apiMock.get.mockReset();
    apiMock.put.mockReset();
    apiMock.get.mockResolvedValue({
      items: [{ entity: "requisitions", retain_days: 730 }],
      defaults: { procurement_records_days: 365 },
    });
    apiMock.put.mockResolvedValue({ ok: true });
  });

  it("saves the value the row shows, not an empty edit buffer", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
    render(
      <QueryClientProvider client={client}>
        <ToastProvider>
          <Retention />
        </ToastProvider>
      </QueryClientProvider>,
    );

    // The row that was never edited: its value comes from the payload's default, not from `edits`.
    const input = await screen.findByLabelText("procurement_records retention days") as HTMLInputElement;
    expect(input.value).toBe("365");
    const row = input.closest("tr") as HTMLElement;
    fireEvent.click(row.querySelector("button") as HTMLButtonElement);

    await waitFor(() => expect(apiMock.put).toHaveBeenCalled());
    const [url, body] = apiMock.put.mock.calls[0] as [string, unknown];
    expect(url).toBe("/api/v1/retention");
    expect(body).toEqual({ entity: "procurement_records", retain_days: 365 });
  });
});
