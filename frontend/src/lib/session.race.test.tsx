import { QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { AuthProvider, useAuth } from "./session";
import { queryClient } from "./query";

/**
 * A sign-in has to win against a restore that was already running.
 *
 * The boot fires /auth/me for whatever token the tab held when it loaded. If the visitor signs in
 * before that answer arrives, the answer is about the OLD token: a 401 there must not sign the new
 * session out, and the sign-in must not reuse the boot's request instead of checking the new token.
 * When it does, the visitor lands back on the login screen and only a reload gets them in.
 */
const apiMock = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
const store = vi.hoisted(() => ({ token: null as string | null }));

vi.mock("./api", () => ({
  api: apiMock,
  ApiError: class ApiError extends Error {
    status: number;
    constructor(status = 401) {
      super("refused");
      this.status = status;
    }
  },
  session: {
    get: () => store.token,
    set: (token: string | null) => {
      store.token = token;
    },
    subscribe: vi.fn(),
  },
  hasCsrfCookie: () => false,
  clearCsrfCookie: vi.fn(),
  refreshSession: vi.fn(),
}));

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

const user = { id: "u1", email: "manager@nile.example.com", permissions: ["*"] };

/** A promise the test resolves by hand, so the boot's answer can arrive late on purpose. */
function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

describe("a sign-in while the boot is still asking", () => {
  it("checks the new token instead of waiting on the old request", async () => {
    store.token = "token-from-the-previous-visit";
    const boot = deferred<typeof user>();
    apiMock.get.mockReturnValueOnce(boot.promise); // the boot's /auth/me, still in flight
    apiMock.get.mockResolvedValue(user); // any later /auth/me
    apiMock.post.mockResolvedValue({ access_token: "fresh-token" });

    renderProvider();
    await act(async () => {
      await auth?.login("manager@nile.example.com", "secret");
    });

    expect(screen.getByText("status:authenticated")).toBeTruthy();
    expect(apiMock.get, "the sign-in reused the boot's request for the old token").toHaveBeenCalledTimes(2);
  });

  it("is not signed out by a late refusal of the old token", async () => {
    store.token = "token-from-the-previous-visit";
    const boot = deferred<typeof user>();
    apiMock.get.mockReturnValueOnce(boot.promise);
    apiMock.get.mockResolvedValue(user);
    apiMock.post.mockResolvedValue({ access_token: "fresh-token" });

    renderProvider();
    await act(async () => {
      await auth?.login("manager@nile.example.com", "secret");
    });
    expect(screen.getByText("status:authenticated")).toBeTruthy();

    // The old request finally comes back refused. It says nothing about the session that replaced it.
    await act(async () => {
      boot.reject(new Error("refused"));
      await Promise.resolve();
    });

    expect(screen.getByText("status:authenticated")).toBeTruthy();
  });
});
