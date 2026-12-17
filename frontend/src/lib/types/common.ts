/**
 * API payload types (mirror of the FastAPI response models that the UI consumes).
 * Domain module: common. Re-exported by `src/lib/types.ts`.
 */

export type Tenant = {
  id: string;
  name: string;
  slug: string;
  locale: string;
  timezone: string;
  currency: string;
  plan: string;
  kind: string;
  data_region: string;
};

export type User = {
  id: string;
  email: string;
  full_name: string;
  full_name_ar: string;
  roles: string[];
  is_superadmin: boolean;
  must_change_password: boolean;
  mfa_enabled: boolean;
  locale: string;
  preferred_currency: string;
  phone: string;
  job_title: string;
  tenant: Tenant;
  permissions?: string[];
};

export type LoginResult = {
  access_token: string;
  token_type: string;
  expires_in: number;
  user: User;
  mfa_required?: boolean;
  challenge_token?: string;
};

export type Page<T> = { items: T[]; total?: number; page?: number; page_size?: number };
