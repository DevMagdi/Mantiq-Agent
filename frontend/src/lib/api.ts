/**
 * Typed API client.
 * - Stores the access token in memory + sessionStorage (refresh token is an httpOnly cookie).
 * - Sends the double-submit CSRF header on cookie-based calls.
 * - Normalises the backend error envelope into ApiError.
 * - Transparently refreshes once on 401 and retries the original request.
 */

export type ApiErrorPayload = {
  type?: string;
  title?: string;
  status?: number;
  detail?: string;
  code?: string;
  errors?: { field?: string; message?: string }[];
  request_id?: string;
};

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly details: ApiErrorPayload;
  constructor(status: number, payload: ApiErrorPayload) {
    super(payload.detail ?? payload.title ?? `Request failed (${status})`);
    this.name = "ApiError";
    this.status = status;
    this.code = payload.code ?? "error";
    this.details = payload;
  }
}

const TOKEN_KEY = "procureai.access";
const CSRF_COOKIE = "procureai_csrf";

type TokenListener = (token: string | null) => void;
const listeners = new Set<TokenListener>();

export const session = {
  get: (): string | null => sessionStorage.getItem(TOKEN_KEY),
  set(token: string | null) {
    if (token) sessionStorage.setItem(TOKEN_KEY, token);
    else sessionStorage.removeItem(TOKEN_KEY);
    listeners.forEach((fn) => fn(token));
  },
  subscribe(fn: TokenListener) {
    listeners.add(fn);
    return () => listeners.delete(fn);
  },
};

function readCookie(name: string): string {
  const match = document.cookie.split("; ").find((row) => row.startsWith(`${name}=`));
  return match ? decodeURIComponent(match.split("=").slice(1).join("=")) : "";
}

/** Whether the double-submit cookie exists (used to decide if a session restore is worth trying). */
export function hasCsrfCookie(): boolean {
  return readCookie(CSRF_COOKIE) !== "";
}

/**
 * Delete the double-submit cookie.
 *
 * The refresh token is httpOnly, so the page cannot delete it; but the API refuses a refresh unless
 * this cookie's value comes back in a header, and this cookie is ours to delete. Sign-out uses it as
 * a local kill switch: even when the revoke request never reaches the server, a reload has nothing
 * to restore the session with.
 */
export function clearCsrfCookie(): void {
  document.cookie = `${CSRF_COOKIE}=; path=/; max-age=0; samesite=lax`;
}

export type RequestOptions = {
  method?: "GET" | "POST" | "PATCH" | "PUT" | "DELETE";
  body?: unknown;
  form?: FormData;
  signal?: AbortSignal;
  raw?: boolean;
  skipAuth?: boolean;
  retryOn401?: boolean;
};

const BASE = import.meta.env.VITE_API_BASE ?? "";

let refreshInFlight: Promise<boolean> | null = null;

/** Restore the session once; shared by the API client and the boot path. */
export async function refreshSession(): Promise<boolean> {
  refreshInFlight ??= (async () => {
    try {
      const resp = await fetch(`${BASE}/api/v1/auth/refresh`, {
        method: "POST",
        credentials: "include",
        headers: { "x-csrf-token": readCookie(CSRF_COOKIE) },
      });
      if (!resp.ok) return false;
      const data = (await resp.json()) as { access_token?: string };
      if (data.access_token) {
        session.set(data.access_token);
        return true;
      }
      return false;
    } catch {
      return false;
    } finally {
      // Allow a later refresh attempt once this one settles.
      setTimeout(() => {
        refreshInFlight = null;
      }, 0);
    }
  })();
  return refreshInFlight;
}

export async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const { method = "GET", body, form, signal, raw = false, skipAuth = false, retryOn401 = true } = options;
  const headers: Record<string, string> = { accept: "application/json" };
  const token = session.get();
  if (token && !skipAuth) headers.authorization = `Bearer ${token}`;
  // Multipart bodies set their own boundary; never force a JSON content type on them.
  if (body !== undefined && !form) headers["content-type"] = "application/json";
  if (!skipAuth) {
    const csrf = readCookie(CSRF_COOKIE);
    if (csrf) headers["x-csrf-token"] = csrf;
  }

  const resp = await fetch(`${BASE}${path}`, {
    method,
    headers,
    credentials: "include",
    body: form ?? (body === undefined ? undefined : JSON.stringify(body)),
    signal,
  });

  if (resp.status === 401 && retryOn401 && !skipAuth && (await refreshSession())) {
    return request<T>(path, { ...options, retryOn401: false });
  }

  if (!resp.ok) {
    let payload: ApiErrorPayload = { status: resp.status, title: resp.statusText };
    try {
      payload = (await resp.json()) as ApiErrorPayload;
    } catch {
      /* non-JSON error body */
    }
    throw new ApiError(resp.status, payload);
  }

  if (resp.status === 204) return undefined as T;
  if (raw) return (await resp.blob()) as T;
  const text = await resp.text();
  return (text ? JSON.parse(text) : undefined) as T;
}

export const api = {
  get: <T>(path: string, options?: RequestOptions) => request<T>(path, { ...options, method: "GET" }),
  post: <T>(path: string, body?: unknown, options?: RequestOptions) =>
    request<T>(path, { ...options, method: "POST", body }),
  patch: <T>(path: string, body?: unknown, options?: RequestOptions) =>
    request<T>(path, { ...options, method: "PATCH", body }),
  put: <T>(path: string, body?: unknown, options?: RequestOptions) =>
    request<T>(path, { ...options, method: "PUT", body }),
  delete: <T>(path: string, options?: RequestOptions) => request<T>(path, { ...options, method: "DELETE" }),
  /** Multipart upload (voice notes, scanned documents). The browser sets the boundary. */
  upload: <T>(path: string, form: FormData, options?: RequestOptions) =>
    request<T>(path, { ...options, method: "POST", form }),
  download: async (path: string, filename: string) => {
    const blob = await request<Blob>(path, { raw: true });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = filename;
    anchor.click();
    URL.revokeObjectURL(url);
  },
};

/** A translator, registered once by the i18n bootstrap so this module stays free of it. */
type Translator = (key: string) => string;
let translate: Translator | null = null;

export function setErrorTranslator(fn: Translator | null): void {
  translate = fn;
}

/**
 * The API's own `detail` is English, and it was reaching Arabic screens verbatim - the sign-in
 * screen answered a wrong password with "Invalid email or password". The error's `code` is the
 * stable half of the payload, so a known code is answered in the reader's language and an unknown
 * one still falls back to what the server said.
 */
const CODE_KEYS: Record<string, string> = {
  unauthorized: "errors.codes.unauthorized",
  forbidden: "errors.codes.forbidden",
  not_found: "errors.codes.notFound",
  notfound: "errors.codes.notFound",
  conflict: "errors.codes.conflict",
  validation_failed: "errors.codes.validation",
  validation_error: "errors.codes.validation",
  unprocessable_entity: "errors.codes.validation",
  rate_limited: "errors.codes.rateLimited",
  internal_error: "errors.codes.server",
  // Award refusals: the API's `detail` is written for a developer, and the manager reading it is
  // deciding about money. Each refusal code carries its own sentence in the reader's language.
  approval_already_open: "errors.codes.approvalAlreadyOpen",
  approval_self_approval: "errors.codes.approvalSelfApproval",
  approval_award_exceeds_approved_amount: "errors.codes.approvalExceeds",
  approval_split_share_invalid: "errors.codes.approvalSplitShare",
  approval_offer_rejected: "errors.codes.approvalOfferRejected",
  approval_rfq_not_open: "errors.codes.approvalRfqNotOpen",
  approval_rfq_has_no_awardable_offer: "errors.codes.approvalNoOffer",
  approval_offer_selection_required: "errors.codes.approvalOfferRequired",
  approval_limit_not_configured: "errors.codes.approvalLimit",
  approval_above_limit: "errors.codes.approvalAboveLimit",
  approval_wrong_role: "errors.codes.approvalWrongRole",
};

function translated(key: string): string | null {
  if (!translate) return null;
  const text = translate(key);
  return text && text !== key ? text : null;
}

export function errorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    const known = CODE_KEYS[String(error.code).toLowerCase()];
    if (known) {
      const text = translated(known);
      if (text) return text;
    }
    if (error.details.errors?.length) {
      const fields = error.details.errors.map((e) => e.field ?? "").filter(Boolean).join(" · ");
      const text = translated("errors.codes.validation");
      if (text) return fields ? `${text} (${fields})` : text;
      return error.details.errors.map((e) => e.message ?? e.field ?? "").filter(Boolean).join(" · ");
    }
    return error.message;
  }
  if (error instanceof Error) {
    // A failed fetch never reaches the server, so there is no code to translate.
    const network = translated("errors.codes.network");
    if (network && /fetch|network|load failed|connection/i.test(error.message)) return network;
    return error.message;
  }
  return translated("errors.codes.unexpected") ?? "Unexpected error";
}
