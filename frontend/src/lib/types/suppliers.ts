/**
 * API payload types (mirror of the FastAPI response models that the UI consumes).
 * Domain module: suppliers. Re-exported by `src/lib/types.ts`.
 */

export type Supplier = {
  id: string;
  name: string;
  name_ar: string;
  country: string;
  city: string;
  city_ar?: string | null;
  address?: string;
  //: The numbers that identify the firm on a quote's letterhead. Null on a foreign supplier.
  tax_registration_no?: string | null;
  commercial_registry_no?: string | null;
  commercial_registry_office?: string | null;
  commercial_registry_office_ar?: string | null;
  //: True for a seeded demo firm: invented name, registration numbers and address.
  demo_data?: boolean;
  website?: string;
  status: string;
  categories: string[];
  overall_score: number;
  ratings?: { price: number; lead_time: number; quality: number; responsiveness: number };
  sanctions_status?: string;
  certifications?: { code: string; issuer?: string; expires_at?: string }[];
  flags?: { type: string; reason: string; at: string }[];
  created_at?: string;
};

export type SupplierMetric = {
  score: number | null;
};

export type SupplierQualityMetric = SupplierMetric & {
  accepted_qty: string;
  delivered_qty: string;
  receipts: number;
  rejected_receipts: number;
  receipts_with_rejection: number;
};

export type SupplierOtifMetric = SupplierMetric & {
  orders_measured: number;
  orders_in_period: number;
  otif_orders: number;
  on_time_orders: number;
  in_full_orders: number;
  orders_without_promised_date: number;
};

export type SupplierInvoiceMetric = SupplierMetric & {
  invoices_measured: number;
  invoices_matched: number;
  invoices_unchecked: number;
  invoices_voided: number;
  invoices_billed_before_confirmation: number;
  issue_counts: Record<string, number>;
};

export type SupplierReview = {
  id: string;
  supplier_id: string;
  decision: string;
  score: number | null;
  period: { start: string; end: string };
  metrics: Record<string, SupplierMetric>;
  reviewer_label: string;
  notes: string;
  created_at?: string | null;
};

/** The scorecard: measured from receipts and the three-way match, never typed in. */
export type SupplierScorecard = {
  supplier_id: string;
  supplier_name: string;
  period: { start: string; end: string };
  metrics: {
    quality: SupplierQualityMetric;
    otif: SupplierOtifMetric;
    invoice_accuracy: SupplierInvoiceMetric;
  };
  score: number | null;
  /** True when the period holds evidence but not enough to score: different from "no evidence". */
  score_withheld: boolean;
  evidence: {
    period_days: number;
    orders_measured: number;
    orders_in_period: number;
    orders_without_promised_date: number;
    receipts: number;
    invoices_measured: number;
    meets_floor: boolean;
    min_orders: number;
    min_receipts: number;
    sentence: string;
    gaps: string[];
  };
  weights: Record<string, number>;
  weights_applied: Record<string, number | null>;
  on_time_grace_days: number;
  definitions: Record<string, string>;
  quality_in_force: {
    derived: number | null;
    override: number | null;
    override_by: string | null;
    override_reason: string;
    override_at: string | null;
    effective: number;
    source: "override" | "receipts" | "manual";
  };
  reviews?: SupplierReview[];
};
