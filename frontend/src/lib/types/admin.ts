/**
 * API payload types (mirror of the FastAPI response models that the UI consumes).
 * Domain module: admin. Re-exported by `src/lib/types.ts`.
 */

/* ------------------------------------------------------------------ administration */

export type AdminUser = {
  id: string;
  email: string;
  full_name: string;
  full_name_ar: string;
  roles: string[];
  is_active: boolean;
  mfa_enabled: boolean;
  must_change_password: boolean;
  last_login_at: string | null;
  job_title: string;
};

export type RoleCatalogueItem = { code: string; name: string; name_ar: string; permissions: string[] };

export type PermissionInfo = { code: string; description: string };

export type ApprovalLimitRow = {
  id: string;
  role_code: string;
  category_code: string | null;
  max_amount: string;
  currency: string;
};

/** Tenant email sender as `/admin/email-config` returns it. The secret itself is never part of this shape. */
export type EmailConfig = {
  configured: boolean;
  enabled: boolean;
  host: string;
  port: number;
  from_address: string;
  from_name: string;
  reply_to: string;
  username: string;
  auth_type: "password" | "oauth2";
  use_tls: boolean;
  oauth_tenant_id: string;
  oauth_client_id: string;
  secret_set: boolean;
  updated_at: string | null;
};

/** What `/admin/email-config/test` reports, including whatever the mail server itself said. */
export type EmailTestResult = {
  ok: boolean;
  to: string;
  from: string;
  host: string;
  message_id: string;
  provider_response: string;
  refused: boolean;
  sent_at: string;
};
