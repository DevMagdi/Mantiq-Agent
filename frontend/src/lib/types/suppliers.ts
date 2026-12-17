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
