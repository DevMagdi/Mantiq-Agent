import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import i18n from "../i18n";

vi.mock("@/lib/session", async () => {
  const actual = await vi.importActual<typeof import("@/lib/session")>("@/lib/session");
  return {
    ...actual,
    useAuth: () => ({
      user: null,
      status: "anonymous",
      challenge: null,
      login: vi.fn(),
      verifyMfa: vi.fn(),
      logout: vi.fn(),
      refreshUser: vi.fn(),
      can: () => false,
    }),
  };
});

import LoginPage from "./LoginPage";

/**
 * The demo has one account per role. The screen used to describe four of them, so a visitor could
 * not reach the other three roles at all without guessing an address.
 */
const ACCOUNTS = [
  "manager@nile.example.com",
  "buyer@nile.example.com",
  "requester@nile.example.com",
  "finance@nile.example.com",
  "storekeeper@nile.example.com",
  "controller@nile.example.com",
  "auditor@nile.example.com",
];

describe("the demo sign-in list", () => {
  it("names every role account and the password they share", () => {
    render(<MemoryRouter><LoginPage /></MemoryRouter>);
    for (const email of ACCOUNTS) {
      expect(screen.getByText(email), `${email} is missing from the demo list`).toBeTruthy();
    }
    expect(screen.getByText("Mantiq!Demo2026")).toBeTruthy();
  });

  it("labels each address with what that account is for, in the reader's language", async () => {
    await i18n.changeLanguage("ar");
    render(<MemoryRouter><LoginPage /></MemoryRouter>);
    expect(screen.getByText("مدير المشتريات")).toBeTruthy();
    expect(screen.getByText("أمين المخزن")).toBeTruthy();
  });

  it("says the same roles in English", async () => {
    await i18n.changeLanguage("en");
    render(<MemoryRouter><LoginPage /></MemoryRouter>);
    expect(screen.getByText("Procurement Manager")).toBeTruthy();
    expect(screen.getByText("Warehouse")).toBeTruthy();
    await i18n.changeLanguage("ar");
  });
});
