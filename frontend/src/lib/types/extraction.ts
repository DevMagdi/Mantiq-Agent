/**
 * API payload types (mirror of the FastAPI response models that the UI consumes).
 * Domain module: extraction. Re-exported by `src/lib/types.ts`.
 */

export type Extraction = {
  id: string;
  rfq_id: string;
  supplier_id: string;
  supplier_name: string;
  status: string;
  confidence: number;
  needs_review: boolean;
  issues: string[];
  source_kind: string;
  offer_id?: string | null;
  created_at: string;
  fields?: ExtractedField[];
  raw_text?: string;
};

export type ExtractedField = {
  id: string;
  name: string;
  label: string;
  value: string;
  currency?: string | null;
  confidence: number;
  source_span?: string;
  page?: number;
  low_confidence: boolean;
  verified_by?: string | null;
  verified_at?: string | null;
};
