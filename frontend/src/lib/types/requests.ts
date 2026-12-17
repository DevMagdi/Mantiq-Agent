/**
 * API payload types (mirror of the FastAPI response models that the UI consumes).
 * Domain module: requests. Re-exported by `src/lib/types.ts`.
 */

export type PRStatus = "draft" | "clarifying" | "ready" | "rfq_created" | "cancelled";

export type PurchaseRequest = {
  id: string;
  code: string;
  title: string;
  status: PRStatus;
  source: string;
  currency: string;
  total_estimate: string;
  confidence: number;
  needed_by: string | null;
  plant_id: string | null;
  clarification_resolved: boolean;
  created_at: string;
  lines?: PRLine[];
  clarifications?: Clarification[];
};

export type TaxonomyCandidate = {
  taxonomy_code: string;
  name: string;
  name_ar?: string;
  confidence: number;
  reason?: string;
};

export type PRLine = {
  id: string;
  line_no: number;
  description: string;
  quantity: string;
  uom: string;
  taxonomy_code: string | null;
  category_code?: string | null;
  target_price?: string | null;
  currency?: string | null;
  confidence?: number;
  normalization_confidence?: number;
  needs_review?: boolean;
  candidates?: TaxonomyCandidate[];
  quoted_text?: string;
};

export type Clarification = {
  id: string;
  field: string;
  question: string;
  question_ar?: string;
  answer?: string | null;
  status: "open" | "answered" | "waived";
};
