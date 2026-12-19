import { QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { AuthProvider, useAuth } from "./session";
import { queryClient } from "./query";

const apiMock = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  put: vi.fn(),
  del: vi.fn(),
  clearCsrf: vi.fn(),
  setToken: vi.fn(),
}));
vi.mock("./api", () => ({
  api: apiMock,
  ApiError: class ApiError extends Error {},
  session: { get: () => "token", set: apiMock.setToken, subscribe: vi.fn() },
  hasCsrfCookie: () => false,
  clearCsrfCookie: apiMock.clearCsrf,
  refreshSession: vi.fn(),
}));

/** A handle on the auth context so the test can call login and logout. */
let auth: ReturnType<typeof useAuth> | null = null;
function Probe() {
  const context = useAuth();
  auth = context;
  return <p>{`status:${context.status}`}</p>;
}

function renderProvider() {
  return render(
    <QueryClientProvider client={queryClient}>
      <AuthProvider>
        <Probe />
      </AuthProvider>
    </QueryClientProvider>,
  );
}

const cached = () => queryClient.getQueryCache().getAll().map((query) => query.queryKey);

describe("the query cache across a session boundary", () => {
  it("does not keep the previous session's entries through a sign-out", async () => {
    renderProvider();
    // The shape a board/requests/suppliers entry has: a key with no tenant in it.
    queryClient.setQueryData(["board"], { columns: [{ id: "rfq-from-the-previous-tenant" }] });
    expect(cached()).toContainEqual(["board"]);

    await act(async () => {
      apiMock.post.mockResolvedValue({ ok: true });
      await auth?.logout();
    });

    expect(cached(), "the cache outlived the session that filled it").not.toContainEqual(["board"]);
  });

  it("signs out without waiting for the revoke request to answer", async () => {
    apiMock.get.mockResolvedValue({ id: "u1", permissions: ["*"] });
    renderProvider();
    // Let the boot settle first: this test is about the sign-out, not the restore.
    await act(async () => {
      await Promise.resolve();
    });
    // A revoke request that never settles. Sign-out used to await it, so a cold or hanging backend
    // left the user looking at the dashboard with a button that did nothing.
    apiMock.post.mockReturnValue(new Promise(() => {}));

    await act(async () => {
      await auth?.logout();
    });

    expect(screen.getByText("status:anonymous")).toBeTruthy();
    expect(apiMock.setToken, "the stored token survived the sign-out").toHaveBeenCalledWith(null);
    expect(apiMock.clearCsrf, "a reload could still restore the session").toHaveBeenCalled();
  });

  it("clears the cache when a sign-in completes through MFA", async () => {
    renderProvider();
    queryClient.setQueryData(["board"], { columns: [{ id: "rfq-from-the-previous-tenant" }] });

    // A challenge in progress, then the code that completes it: the same boundary as a password
    // sign-in, reached by a different route. Two acts, because the challenge lives in provider
    // state and the second call has to see it.
    await act(async () => {
      apiMock.post.mockResolvedValueOnce({ mfa_required: true, challenge_token: "challenge-1" });
      await auth?.login("mfa@example.com", "secret");
    });
    await act(async () => {
      apiMock.post.mockResolvedValueOnce({ access_token: "t2", user: { id: "u2", permissions: [] } });
      await auth?.verifyMfa("123456");
    });

    expect(cached(), "the MFA path did not clear the cache").not.toContainEqual(["board"]);
  });

  it("does not serve the previous session's entries to the next sign-in", async () => {
    renderProvider();
    queryClient.setQueryData(["rfqs"], { items: [{ id: "rfq-from-the-previous-tenant" }] });

    await act(async () => {
      apiMock.post.mockResolvedValue({ access_token: "t", user: { id: "u", permissions: [] } });
      await auth?.login("someone@else.example.com", "secret");
    });

    expect(cached(), "a fresh sign-in inherited the previous cache").not.toContainEqual(["rfqs"]);
  });
});
