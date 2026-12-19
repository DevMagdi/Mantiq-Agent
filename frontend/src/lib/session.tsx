import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { ApiError, api, session as tokenStore, clearCsrfCookie, hasCsrfCookie, refreshSession } from "./api";
import { queryClient } from "./query";
import type { LoginResult, User } from "./types";

type AuthState = {
  user: User | null;
  /**
   * `unavailable` is not a signed-out user: the API could not answer. Telling the two apart matters,
   * because a 500 or a dropped connection must not look like an expired session and throw the user
   * out of the screen they were working in.
   */
  status: "loading" | "authenticated" | "anonymous" | "unavailable";
  challenge: string | null;
  login: (email: string, password: string) => Promise<{ mfa: boolean }>;
  verifyMfa: (code: string) => Promise<void>;
  logout: () => Promise<void>;
  refreshUser: () => Promise<void>;
  can: (permission: string) => boolean;
};

const AuthContext = createContext<AuthState | null>(null);

/**
 * The currency every figure on a screen is denominated in: the tenant's own.
 *
 * The dashboards used to print the literal "EGP" at every call site, so a Saudi or Emirati tenant
 * read Egyptian pounds on every card and chart. The tenant row already carries the code - `/auth/me`
 * returns `tenant.currency` - so the screens read it instead of assuming. The fallback exists for the
 * demo tenant and for a caller rendered outside the provider (a component test); it is not a default
 * a deployment relies on.
 */
export function useTenantCurrency(): string {
  const context = useContext(AuthContext);
  return (context?.user?.tenant?.currency || "EGP").toUpperCase();
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<User | null>(null);
  const [status, setStatus] = useState<AuthState["status"]>("loading");
  const [challenge, setChallenge] = useState<string | null>(null);

  // Dedupe concurrent boots (React StrictMode double-mounts in development). One restore, one /me.
  const refreshUserInFlight = useRef<Promise<void> | null>(null);
  // Every restore is numbered, and only the newest one may write the session. The boot asks
  // /auth/me for whatever token the tab held when it loaded; if the visitor signs in before that
  // answer arrives, the answer is about the token that was just replaced. Letting it land would
  // either sign the new session straight back out or overwrite it with the old identity, and the
  // visitor would be left on the login screen until a reload.
  const restoreGeneration = useRef(0);

  /** Anything still in flight belongs to the session this call is replacing. */
  const supersedeRestore = useCallback(() => {
    restoreGeneration.current += 1;
    refreshUserInFlight.current = null;
  }, []);

  const refreshUser = useCallback(async () => {
    refreshUserInFlight.current ??= (async () => {
      const generation = ++restoreGeneration.current;
      const isNewest = () => generation === restoreGeneration.current;
      setStatus("loading");
      try {
        if (!tokenStore.get()) {
          // Anonymous boot: no token and no session cookie — firing /auth/me would only be a
          // doomed 401 in the console. With a cookie but no token, restore silently instead.
          if (!hasCsrfCookie()) {
            if (isNewest()) {
              setUser(null);
              setStatus("anonymous");
            }
            return;
          }
          const restored = await refreshSession();
          if (!restored) {
            if (isNewest()) {
              setUser(null);
              setStatus("anonymous");
            }
            return;
          }
        }
        const me = await api.get<User>("/api/v1/auth/me");
        if (!isNewest()) return;
        setUser(me);
        setStatus("authenticated");
      } catch (error) {
        if (!isNewest()) return;
        setUser(null);
        // Only the API saying "you are not signed in" means signed out. A 5xx, a timeout or an
        // offline browser says nothing about the session, so it must not end it.
        const refused = error instanceof ApiError && (error.status === 401 || error.status === 403);
        setStatus(refused ? "anonymous" : "unavailable");
      } finally {
        if (isNewest()) refreshUserInFlight.current = null;
      }
    })();
    return refreshUserInFlight.current;
  }, []);

  useEffect(() => {
    void refreshUser();
  }, [refreshUser]);

  const login = useCallback(async (email: string, password: string) => {
    const result = await api.post<LoginResult>("/api/v1/auth/login", { email, password }, { skipAuth: true });
    if (result.mfa_required && result.challenge_token) {
      setChallenge(result.challenge_token);
      return { mfa: true };
    }
    tokenStore.set(result.access_token);
    // A new session must not inherit the previous one's cache. The query keys carry no tenant
    // (["board"], ["rfqs"], ["requests"], ["suppliers"]), so this identity can reuse cached results
    // from the previous identity - the API refuses the data, but the screen can show what the
    // previous user was allowed to see.
    queryClient.clear();
    // The boot's /auth/me may still be running for the token this sign-in just replaced. Retire it
    // before asking again, so the sign-in is answered by a request for the new token and a late
    // answer about the old one cannot land on top of it.
    supersedeRestore();
    // The sign-in payload carries the identity; the route guard reads the permission list,
    // which only /auth/me returns. Without this fetch the first screen after sign-in refuses
    // access until the visitor reloads.
    await refreshUser();
    return { mfa: false };
  }, [supersedeRestore, refreshUser]);

  const verifyMfa = useCallback(
    async (code: string) => {
      if (!challenge) throw new Error("No MFA challenge in progress");
      const result = await api.post<LoginResult>(
        "/api/v1/auth/mfa/verify",
        { challenge_token: challenge, code },
        { skipAuth: true },
      );
      tokenStore.set(result.access_token);
      queryClient.clear();
      // Same boundary as a password sign-in: the challenge completed a session that replaces
      // whatever the boot was still asking about.
      supersedeRestore();
    // The sign-in payload carries the identity; the route guard reads the permission list,
    // which only /auth/me returns. Without this fetch the first screen after sign-in refuses
    // access until the visitor reloads.
      await refreshUser();
      setChallenge(null);
    },
    [challenge, supersedeRestore, refreshUser],
  );

  const logout = useCallback(async () => {
    // The API call revokes the refresh token on the server; it is not what signs the user out.
    // Awaiting it made sign-out depend on the network: on a free-tier host the request can sit for a
    // minute behind a cold start, or hang, and the button looked dead while the dashboard stayed.
    // Send it, then end the session locally either way.
    void api.post("/api/v1/auth/logout").catch(() => undefined);
    // A restore still in flight must not put the session back after it has been ended.
    supersedeRestore();
    tokenStore.set(null);
    // The refresh cookie is httpOnly, so the browser cannot delete it here. Deleting the CSRF
    // cookie is enough: a refresh without it is refused, so a reload cannot resurrect the session
    // even if the request above never arrived.
    clearCsrfCookie();
    // Signing out ends the session that filled the cache, so the cache goes with it. Keys carry no
    // tenant, and the next sign-in on this browser is not necessarily the same tenant.
    queryClient.clear();
    setUser(null);
    setStatus("anonymous");
  }, [supersedeRestore]);

  const can = useCallback(
    (permission: string) => {
      const permissions = user?.permissions ?? [];
      return permissions.includes("*") || permissions.includes(permission);
    },
    [user],
  );

  const value = useMemo<AuthState>(
    () => ({ user, status, challenge, login, verifyMfa, logout, refreshUser, can }),
    [user, status, challenge, login, verifyMfa, logout, refreshUser, can],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthState {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used inside AuthProvider");
  return ctx;
}
