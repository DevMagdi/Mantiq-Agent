/**
 * API payload types (mirror of the FastAPI response models that the UI consumes).
 * Domain module: dashboard. Re-exported by `src/lib/types.ts`.
 */
import type { Approval } from "./governance";
import type { RFQSummary } from "./sourcing";

export type NotificationFeed = {
  items: Notification[];
  unread: number;
};

export type Notification = {
  id: string;
  kind: string;
  title: string;
  title_ar: string;
  body: string;
  link: string;
  read_at: string | null;
  created_at: string;
};

export type Kpis = {
  period_days: number;
  rfqs_total: number;
  rfqs_open: number;
  offers_total: number;
  purchase_orders: number;
  pending_approvals: number;
  savings: { initial: string; final: string; savings: number; savings_pct: number; savings_amount: string };
  cycle_time_days: number;
  supplier_response_rate?: number;
  active_suppliers?: number;
};

export type DashboardPayload = {
  kpis: Kpis;
  spend_by_category?: { category: string; amount: string }[];
  savings_by_month?: { period: string; baseline: string; actual: string; savings: string }[];
  recent_rfqs?: RFQSummary[];
  activity?: AgentRun[];
  approvals?: Approval[];
};

export type AgentRun = {
  id: string;
  kind: string;
  status: string;
  model: string;
  ref_type: string;
  ref_id: string;
  input_summary: string;
  output_summary: string;
  reasoning?: string;
  policy_decision?: Record<string, unknown>;
  tokens_in?: number;
  tokens_out?: number;
  cost_usd?: string;
  latency_ms?: number;
  created_at: string;
  steps?: AgentStep[];
};

export type AgentStep = {
  id: string;
  step_no: number;
  node: string;
  status: string;
  reasoning?: string;
  latency_ms?: number;
  created_at: string;
};
