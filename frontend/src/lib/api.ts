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
  field?: string;
  issues?: { code?: string; line_no?: number; message?: string; params?: Record<string, unknown> }[];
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

/**
 * How long a request may hang before the screen says so.
 *
 * There was no deadline at all: a sleeping free-tier instance (about 50 s to wake) left the reader
 * on a skeleton with no way to tell "loading" from "never coming back". 75 s clears a cold start
 * with room to spare, and anything past it is answered in the reader's language with a retry.
 */
const REQUEST_TIMEOUT_MS = 75_000;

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

  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
  if (signal) signal.addEventListener("abort", () => controller.abort(), { once: true });
  let resp: Response;
  try {
    resp = await fetch(`${BASE}${path}`, {
      method,
      headers,
      credentials: "include",
      body: form ?? (body === undefined ? undefined : JSON.stringify(body)),
      signal: controller.signal,
    });
  } catch (error) {
    // Our own deadline, not the reader's network: say so, and let the caller retry.
    if (controller.signal.aborted && !signal?.aborted) {
      throw new ApiError(0, { status: 0, code: "timeout", title: "Timeout",
                              detail: "The server did not answer in time." } as ApiErrorPayload);
    }
    throw error;
  } finally {
    clearTimeout(timer);
  }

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
type Translator = (key: string, options?: Record<string, unknown>) => string;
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
  approval_delegate_not_eligible: "errors.codes.approvalDelegate",
  rfq_already_open: "errors.codes.rfqAlreadyOpen",
  rfq_not_offering: "errors.codes.rfqNotOffering",
  rfq_stage_transition_refused: "errors.codes.rfqStageRefused",
  rfq_line_duplicate: "errors.codes.rfqLineDuplicate",
  rfq_line_not_on_rfq: "errors.codes.rfqLineNotOnRfq",
  offer_already_recorded: "errors.codes.offerAlreadyRecorded",
  supplier_not_invited: "errors.codes.supplierNotInvited",
  supplier_blacklisted: "errors.codes.supplierBlacklisted",
  duplicate_supplier: "errors.codes.duplicateSupplier",
  duplicate_receipt: "errors.codes.duplicateReceipt",
  invalid_email: "errors.codes.invalidEmail",
  invalid_phone: "errors.codes.invalidPhone",
  invalid_country: "errors.codes.invalidCountry",
  invalid_vat: "errors.codes.invalidVat",
  user_email_taken: "errors.codes.userEmailTaken",
  role_not_assignable: "errors.codes.roleNotAssignable",
  budget_negative_amount: "errors.codes.budgetNegative",
  budget_invalid_period: "errors.codes.budgetPeriod",
  budget_overlap: "errors.codes.budgetOverlap",
  budget_exceeded: "errors.codes.budgetExceeded",
  budget_no_envelope: "errors.codes.budgetNoEnvelope",
  budget_amount_missing: "errors.codes.budgetAmountMissing",
  requisition_already_committed: "errors.codes.requisitionCommitted",
  reason_required: "errors.codes.reasonRequired",
  negative_amount: "errors.codes.negativeAmount",
  payment_exceeds_recorded: "errors.codes.paymentExceeds",
  invoice_not_approved: "errors.codes.invoiceNotApproved",
  no_confirmed_receipt: "errors.codes.noConfirmedReceipt",
  segregation_of_duties: "errors.codes.segregation",
  timeout: "errors.codes.timeout",
};

function translated(key: string, options?: Record<string, unknown>): string | null {
  if (!translate) return null;
  const text = translate(key, options);
  return text && text !== key ? text : null;
}

const FIELD_KEYS: Record<string, string> = {
  name: "errors.fields.name",
  name_ar: "errors.fields.nameAr",
  legal_name: "errors.fields.legalName",
  email: "errors.fields.email",
  phone: "errors.fields.phone",
  country: "errors.fields.country",
  city: "errors.fields.city",
  address: "errors.fields.address",
  vat_id: "errors.fields.vat",
  website: "errors.fields.website",
  amount: "errors.fields.amount",
  currency: "errors.fields.currency",
  quantity: "errors.fields.quantity",
  unit_price: "errors.fields.unitPrice",
  period_start: "errors.fields.periodStart",
  period_end: "errors.fields.periodEnd",
  code: "errors.fields.code",
  notes: "errors.fields.notes",
  comment: "errors.fields.comment",
  reason: "errors.fields.reason",
  title: "errors.fields.title",
  text: "errors.fields.text",
  deadline_days: "errors.fields.deadlineDays",
  deadline: "errors.fields.deadline",
  supplier_ids: "errors.fields.suppliers",
  pr_id: "errors.fields.requisition",
  lines: "errors.fields.lines",
  roles: "errors.fields.roles",
  full_name: "errors.fields.fullName",
  password: "errors.fields.password",
  decision: "errors.fields.decision",
  received_qty: "errors.fields.receivedQty",
  accepted_qty: "errors.fields.acceptedQty",
  rejected_qty: "errors.fields.rejectedQty",
  line_no: "errors.fields.lineNo",
  delivery_note_ref: "errors.fields.deliveryNote",
  carrier: "errors.fields.carrier",
  warehouse: "errors.fields.warehouse",
  tax_registration_no: "errors.fields.taxNumber",
  validity_days: "errors.fields.validityDays",
  lead_time_days: "errors.fields.leadTime",
  incoterm: "errors.fields.incoterm",
  payment_terms: "errors.fields.paymentTerms",
  channel: "errors.fields.channel",
  mode: "errors.fields.mode",
  body: "errors.fields.body",
  subject: "errors.fields.subject",
};

function validationText(message?: string): string | null {
  const text = message ?? "";
  const minLength = /String should have at least (\d+) characters?/.exec(text);
  if (minLength) return translated("errors.validation.minLength", { count: minLength[1] });
  const maxLength = /String should have at most (\d+) characters?/.exec(text);
  if (maxLength) return translated("errors.validation.maxLength", { count: maxLength[1] });
  if (/Field required/i.test(text)) return translated("errors.validation.required");
  if (/valid decimal|valid number/i.test(text)) return translated("errors.validation.decimal");
  if (/valid integer/i.test(text)) return translated("errors.validation.integer");
  if (/valid email address/i.test(text)) return translated("errors.validation.email");
  if (/valid date|valid datetime/i.test(text)) return translated("errors.validation.date");
  if (/should match pattern/i.test(text)) return translated("errors.validation.pattern");
  if (/List should have at least \d+ items?/i.test(text)) return translated("errors.validation.listMin");
  const min = /should be greater than or equal to ([-\d.]+)/i.exec(text);
  if (min) return translated("errors.validation.min", { value: min[1] });
  const max = /should be less than or equal to ([-\d.]+)/i.exec(text);
  if (max) return translated("errors.validation.max", { value: max[1] });
  if (/valid string/i.test(text)) return translated("errors.validation.string");
  return null;
}

type Issue = { code?: string; line_no?: number; message?: string; params?: Record<string, unknown> };

function issueText(issue: Issue): string | null {
  const key = issue.code ? `errors.issues.${issue.code}` : "";
  const params: Record<string, unknown> = { line: issue.line_no ?? "", ...(issue.params ?? {}) };
  if (key) {
    const text = translated(key, params);
    if (text) return text;
  }
  return issue.message ?? null;
}

function fieldLabel(path?: string): string {
  if (!path) return "";
  const leaf = path
    .replace(/^(body|query|path)\./, "")
    .replace(/\.\d+\./g, ".")
    .split(".")
    .pop() ?? "";
  const key = FIELD_KEYS[leaf];
  const text = key ? translated(key) : null;
  return text ?? leaf;
}

function fieldMessages(errors: { field?: string; message?: string }[]): string | null {
  const parts = errors
    .map((entry) => {
      const label = fieldLabel(entry.field);
      const text = validationText(entry.message) ?? entry.message ?? "";
      if (!text) return "";
      return label ? translated("errors.fieldLine", { field: label, message: text }) ?? `${label}: ${text}` : text;
    })
    .filter(Boolean);
  return parts.length ? parts.join(" · ") : null;
}

export function errorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    const code = String(error.code).toLowerCase();
    const issues = (error.details as { issues?: Issue[] }).issues;
    if (Array.isArray(issues) && issues.length) {
      const first = issues[0];
      const text = first ? issueText(first) : null;
      if (text) return text;
    }
    if ((code.startsWith("validation") || code === "unprocessable_entity") && error.details.errors?.length) {
      const text = fieldMessages(error.details.errors);
      if (text) return text;
    }
    const known = CODE_KEYS[code];
    if (known) {
      const text = translated(known);
      if (text) {
        const label = fieldLabel((error.details as { field?: string }).field);
        return label
          ? translated("errors.fieldLine", { field: label, message: text }) ?? `${label}: ${text}`
          : text;
      }
    }
    if (error.details.errors?.length) {
      const text = fieldMessages(error.details.errors);
      if (text) return text;
    }
    return error.message;
  }
  if (error instanceof Error) {
    if (/abort|timeout/i.test(error.name) || /aborted|timeout/i.test(error.message)) {
      return translated("errors.codes.timeout") ?? error.message;
    }
    const network = translated("errors.codes.network");
    if (network && /fetch|network|load failed|connection/i.test(error.message)) return network;
    return error.message;
  }
  return translated("errors.codes.unexpected") ?? "Unexpected error";
}

