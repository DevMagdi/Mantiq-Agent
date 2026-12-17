/**
 * API payload types (mirror of the FastAPI response models that the UI consumes).
 * Domain module: governance. Re-exported by `src/lib/types.ts`.
 */

export type Approval = {
  id: string;
  rfq_id: string;
  rfq_code: string;
  rfq_title: string;
  step_no: number;
  status: "pending" | "approved" | "rejected" | "revision_requested" | "queued";
  approver_role: string;
  amount?: string;
  currency?: string;
  due_at?: string | null;
  comment?: string;
  decided_at?: string | null;
  offer_id?: string | null;
  can_decide?: boolean;
  chain?: { step_no: number; role: string; status: string; decided_at?: string | null }[];
};
