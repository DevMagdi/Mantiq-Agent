/**
 * API payload types (mirror of the FastAPI response models that the UI consumes).
 * Domain module: budgets. Re-exported by `src/lib/types.ts`.
 */

/* ------------------------------------------------------------------ commitment control (budgets) */

export type BudgetStatus = "active" | "closed";

export type BudgetLedgerKind = "commit" | "consume" | "release" | "adjust";

/** The three numbers and the ratios derived from them. Money is a decimal string, never a float. */
export type BudgetState = {
  budget_id: string;
  code: string;
  currency: string;
  cap: string;
  committed: string;
  consumed: string;
  available: string;
  pct_committed: number;
  pct_consumed: number;
  pct_available: number;
  pct_used: number;
  over_cap: boolean;
  enforcement_enabled: boolean;
};

export type BudgetScope = {
  cost_center_id: string | null;
  cost_center_code: string | null;
  cost_center_name: string;
  cost_center_name_ar: string;
  category_code: string | null;
  category_name: string;
  category_name_ar: string;
};

export type Budget = BudgetScope & {
  id: string;
  code: string;
  name: string;
  name_ar: string;
  status: BudgetStatus;
  period_start: string;
  period_end: string;
  amount: string;
  currency: string;
  notes: string;
  created_at: string;
  state: BudgetState;
  ledger_entries?: number;
  last_movement_at?: string | null;
  /** False until the service exposes the grant primitive, so the UI never offers a dead action. */
  overrides_available?: boolean;
  overrides_active?: number;
};

export type BudgetLedgerEntry = {
  id: string;
  kind: BudgetLedgerKind;
  amount: string;
  currency: string;
  rate_to_base: string;
  amount_base: string;
  ref_type: string;
  ref_id: string;
  actor_type: string;
  actor_id: string | null;
  reason: string;
  created_at: string;
  override?: BudgetOverride | null;
};

export type BudgetLedgerPage = {
  items: BudgetLedgerEntry[];
  total: number;
  page: number;
  page_size: number;
  budget: { id: string; code: string; currency: string };
  totals: Partial<Record<BudgetLedgerKind, string>>;
  kinds: BudgetLedgerKind[];
};

export type BudgetOverride = {
  override_id: string;
  budget_id: string;
  ref_type: string;
  ref_id: string;
  amount: string;
  currency: string;
  reason: string;
  granted_by: string;
  granted_at?: string | null;
  state?: string;
  status?: "active" | "revoked";
  revoked_at?: string | null;
  revoked_by?: string | null;
  revoke_reason?: string;
};

export type ScopeOptions = {
  cost_centers: { id: string; code: string; name: string; name_ar: string }[];
  categories: { code: string; name: string; name_ar: string }[];
};

/** Whether this tenant refuses an over-budget commitment, and which layer decided. */
export type EnforcementState = {
  mode: "off" | "enforce";
  source: "tenant" | "deployment_default";
  enforced: boolean;
  effect: "records_only" | "refuses_over_cap";
};

export type RequisitionCoding = BudgetScope & {
  pr_id: string;
  code: string;
  status: string;
  total_estimate: string;
  currency: string;
  coded: boolean;
  locked: boolean;
  budget: Budget | null;
  /** The state the numbers are read under: without it "exceeds by X" reads as a block that is not there. */
  enforcement: EnforcementState;
  commitment: { committed: boolean };
};
