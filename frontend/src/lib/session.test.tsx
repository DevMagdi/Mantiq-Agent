import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AuthProvider, useAuth } from "./session";

/**
 * A boot that could not reach the API is not a signed-out user.
 *
 * The old behaviour was a single catch: any failure from /auth/me, including a 500 or a dropped
 * connection, set the session to anonymous and redirected to the login screen, which threw the user
 * out of the screen they were working in for a reason that had nothing to do with their session.
 */
function Probe() {
  const { status, refreshUser } = useAuth();
  return (
    <div>
      <p>{`status:${status}`}</p>
      <button type="button" onClick={() => void refreshUser()}>
        retry
      </button>
    </div>
  );
}

const user = {
  id: "u1",
  email: "buyer@nile.example.com",
  full_name: "Buyer",
  roles: ["buyer"],
  permissions: ["*"],
  tenant: { name: "Nile", slug: "nile" },
};

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

describe("session boot", () => {
  beforeEach(() => {
    sessionStorage.setItem("procureai.access", "access-token");
  });

  afterEach(() => {
    sessionStorage.clear();
    vi.restoreAllMocks();
  });

  it("keeps the session when the API answers with a 500", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse({ detail: "boom" }, 500)));

    render(
      <AuthProvider>
        <Probe />
      </AuthProvider>,
    );

    expect(await screen.findByText("status:unavailable")).toBeTruthy();
  });

  it("keeps the session when the connection drops", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));

    render(
      <AuthProvider>
        <Probe />
      </AuthProvider>,
    );

    expect(await screen.findByText("status:unavailable")).toBeTruthy();
  });

  it("signs out when the API refuses the token", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse({ detail: "unauthorized" }, 401)));

    render(
      <AuthProvider>
        <Probe />
      </AuthProvider>,
    );

    expect(await screen.findByText("status:anonymous")).toBeTruthy();
  });

  it("recovers on retry once the API answers again", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse({ detail: "boom" }, 500))
      .mockResolvedValueOnce(jsonResponse(user));
    vi.stubGlobal("fetch", fetchMock);

    render(
      <AuthProvider>
        <Probe />
      </AuthProvider>,
    );

    expect(await screen.findByText("status:unavailable")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "retry" }));

    await waitFor(() => expect(screen.getByText("status:authenticated")).toBeTruthy());
  });
});
