/**
 * API payload types (mirror of the FastAPI response models that the UI consumes).
 * Domain module: sourcing. Re-exported by `src/lib/types.ts`.
 */

//: `expired` is what the deadline sweep writes when it closes an RFQ nobody answered in time
//: (`services/rfq.py:append_stage`). It was missing here, so a screen that switched on the
//: status silently treated an expired RFQ as one of the open ones.
export type RFQStatus = "draft" | "sent" | "replied" | "negotiating" | "closed" | "cancelled" | "expired";

export type RFQSummary = {
  id: string;
  code: string;
  title: string;
  status: RFQStatus;
  mode: "draft_only" | "semi_auto" | "auto";
  currency: string;
  deadline: string | null;
  created_at?: string;
  buyer_id?: string;
  days_left?: number | null;
  offers_count?: number;
  suppliers_count?: number;
  estimated_value?: string | null;
  savings_pct?: number | null;
};

export type RFQLine = {
  id: string;
  line_no: number;
  description: string;
  quantity: string;
  uom: string;
  target_price: string | null;
  taxonomy_code?: string | null;
};

export type RFQSupplierLink = {
  invitation_id: string;
  supplier_id: string;
  name: string;
  name_ar?: string;
  channel: string;
  status: string;
  sent_at: string | null;
  reminder_count: number;
  //: The numbers that identify the firm on a quote's letterhead. Null on a foreign supplier.
  tax_registration_no?: string | null;
  commercial_registry_no?: string | null;
};

export type RFQMessage = {
  id: string;
  direction: "inbound" | "outbound";
  channel: string;
  status: string;
  body: string;
  author_type: string;
  created_at: string;
};

export type RFQDetail = RFQSummary & {
  incoterm: string;
  payment_terms: string;
  delivery_location: string;
  pr: { id: string; code: string; title: string } | null;
  lines: RFQLine[];
  suppliers: RFQSupplierLink[];
  offers: Offer[];
  messages: RFQMessage[];
  policy?: NegotiationPolicy | null;
  scoring_weights?: Record<string, number>;
};

export type Offer = {
  id: string;
  supplier_id: string;
  supplier_name: string;
  currency: string;
  subtotal: string;
  tco_total: string;
  landed_cost?: string;
  lead_time_days: number | null;
  validity_date: string | null;
  payment_terms?: string;
  incoterm?: string;
  status: string;
  confidence?: number;
  score?: number;
  rank?: number;
  score_breakdown?: Record<string, number>;
};

export type ComparisonCell = {
  offer_id: string;
  unit_price: string;
  line_total: string;
  currency: string;
  low_confidence: boolean;
  lead_time_days: number | null;
  extraction_id?: string;
  verified: boolean;
};

export type ComparisonRow = {
  rfq_line_id: string;
  line_no: number;
  description: string;
  quantity: string;
  uom: string;
  best_unit_price: string;
  target_price?: string | null;
  cells: ComparisonCell[];
};

export type ComparisonColumn = {
  offer_id: string;
  supplier_id: string;
  supplier_name: string;
  supplier_name_ar?: string;
  status: string;
  currency: string;
  incoterm?: string | null;
  payment_terms?: string | null;
  lead_time_days: number | null;
  validity_date: string | null;
  subtotal: string;
  landed_cost: string;
  tco_total: string;
  total_base?: string;
  fx_rate?: string;
  weighted_score: number;
  score_breakdown: Record<string, number>;
  rank: number;
  is_best_value: boolean;
  is_low_confidence: boolean;
  extraction_id?: string | null;
  supplier_quality?: number;
};

export type ComparisonRanking = {
  offer_id: string;
  supplier_name: string;
  tco_total: string;
  lead_time_days: number | null;
  supplier_quality: number;
  terms_score: number;
  risk_score: number;
  weighted_score: number;
  rank: number;
  score_breakdown: Record<string, number>;
};

export type Comparison = {
  rfq: { id: string; code: string; title: string; currency: string; status: string; weights: Record<string, number> };
  columns: ComparisonColumn[];
  rows: ComparisonRow[];
  ranking: ComparisonRanking[];
  blocked_for_low_confidence: boolean;
  generated_at?: string;
};

export type Recommendation = {
  recommended: ComparisonRanking[];
  justification_en: string;
  justification_ar: string;
  number_violations?: string[];
  matrix: Comparison;
};

export type NegotiationPolicy = {
  id?: string;
  target_price: string;
  walkaway_price: string;
  max_rounds: number;
  allowed_concessions: string[];
  mode: "draft_only" | "semi_auto" | "auto";
  value_threshold: string;
  tone?: string;
  currency?: string;
  version?: number;
};

export type NegotiationDraft = {
  message_id: string;
  status: string;
  body_en: string;
  body_ar?: string;
  proposed_price?: string;
  leak_violations?: string[];
  injection?: string[];
  market_hint_used?: Record<string, unknown> | null;
  decision: {
    allowed: boolean;
    action: string;
    codes: string[];
    reasons: string[];
    warnings: string[];
    proposed_price?: string | null;
  };
};
