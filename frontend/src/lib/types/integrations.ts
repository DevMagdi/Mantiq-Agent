/**
 * API payload types (mirror of the FastAPI response models that the UI consumes).
 * Domain module: integrations. Re-exported by `src/lib/types.ts`.
 */

export type IntegrationFieldKind = "text" | "password" | "number" | "url" | "email" | "tel" | "select";

export type IntegrationField = {
  key: string;
  label_en: string;
  label_ar: string;
  kind: IntegrationFieldKind;
  required: boolean;
  secret: boolean;
  placeholder: string;
  help_en: string;
  help_ar: string;
  default: string;
  options: { value: string; label: string }[];
};

export type IntegrationProvider = { key: string; label: string; fields: IntegrationField[] };

export type IntegrationKind = {
  key: string;
  label_en: string;
  label_ar: string;
  description_en: string;
  description_ar: string;
  tenant_managed: boolean;
  providers: IntegrationProvider[];
};

/** live = a real provider answered; sandbox = platform fake; error = configured but unusable. */
export type IntegrationStatus = "live" | "sandbox" | "not_configured" | "error" | "disabled";

export type IntegrationItem = {
  kind: string;
  provider: string;
  provider_source: "tenant" | "platform";
  platform_provider: string;
  status: IntegrationStatus;
  enabled: boolean;
  tenant_managed: boolean;
  config: Record<string, string>;
  secrets_saved: string[];
  masked: Record<string, string>;
  missing: string[];
  last_tested_at: string | null;
  last_error: string;
  last_test_ok: boolean | null;
};

export type IntegrationProbe = {
  ok: boolean;
  status: IntegrationStatus;
  detail: string;
  latency_ms: number;
  probe: string;
};

export type IntegrationsPayload = {
  items: IntegrationItem[];
  catalogue: IntegrationKind[];
  platform_adapters: Record<string, string>;
  statuses: IntegrationStatus[];
};

export type ApiKey = {
  id: string;
  name: string;
  prefix: string;
  scopes: string[];
  last_used_at?: string | null;
  revoked_at?: string | null;
  created_at: string;
};

export type Usage = {
  plan?: string;
  usage?: Record<string, number>;
  limits?: Record<string, number>;
  percent?: Record<string, number>;
  subscription?: { plan: string; status: string; seats: number; period_end: string };
  plan_price?: string;
  features?: string[];
};

export type DiscoveryCandidate = {
  id: string;
  name: string;
  name_ar?: string;
  website?: string;
  city?: string;
  country: string;
  confidence: number;
  source_url?: string;
  dedup_status?: string;
  status: string;
  contact_email?: string;
  evidence?: Record<string, unknown>;
};

export type DiscoveryJob = {
  job_id: string;
  status: string;
  provider: string;
  found: number;
  candidates: DiscoveryCandidate[];
};
