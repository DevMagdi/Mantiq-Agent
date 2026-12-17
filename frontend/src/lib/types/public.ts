/**
 * API payload types (mirror of the FastAPI response models that the UI consumes).
 * Domain module: public. Re-exported by `src/lib/types.ts`.
 */
import type { RFQSummary } from "./sourcing";

export type Board = { columns: Record<string, RFQSummary[]> };

export type PublicForm = {
  rfq: { code: string; title: string; currency: string; deadline: string | null; incoterm: string; payment_terms: string };
  supplier: { name: string; name_ar: string };
  contact_name: string;
  lines: { id: string; line_no: number; description: string; quantity: string; uom: string }[];
  expires_at: string;
  fields: string[];
};

export type PublicPortal = {
  supplier: { name: string; name_ar: string; country: string; city: string; website: string; status: string; categories: string[] };
  contacts: { name: string; role: string; email: string; phone: string; is_primary: boolean }[];
  requested: string;
  expires_at: string;
  message: string;
};
