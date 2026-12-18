/** Shared vocabulary for the budget screens: error codes, tones and labels.
 *
 * The API refuses with a stable `code` (budget_overlap, requisition_already_committed, ...) rather
 * than only an English sentence, so the Arabic UI can say the same thing in Arabic instead of
 * printing the server's prose. Anything unrecognised falls back to a generic sentence: a raw token
 * never reaches a screen.
 */
import type { TFunction } from "i18next";
import { ApiError } from "@/lib/api";
import type { AppLang } from "@/i18n";
import type { Tone } from "@/components/ui";
import type { Budget, BudgetLedgerEntry, BudgetLedgerKind } from "@/lib/types";

const KNOWN_ERRORS = new Set([
  "budget_overlap",
  "budget_invalid_period",
  "budget_negative_amount",
  "budget_unknown_currency",
  "budget_unknown_kind",
  "budget_unknown_cost_center",
  "budget_unknown_category",
  "requisition_already_committed",
  "budget_rule",
  "budget_exceeded",
  "budget_uncoded",
  "budget_no_envelope",
  "budget_amount_missing",
  "budget_unknown_mode",
]);

/** A translated sentence for a budget refusal, never the server's raw detail. */
export function budgetErrorMessage(error: unknown, t: TFunction): string {
  if (error instanceof ApiError && KNOWN_ERRORS.has(error.code)) {
    return t(`budgets.errors.${error.code}`);
  }
  return t("budgets.errors.generic");
}

const KIND_TONE: Record<string, Tone> = {
  commit: "gold",
  consume: "info",
  release: "ok",
  adjust: "warn",
};

export function kindTone(kind: string): Tone {
  return KIND_TONE[kind] ?? "neutral";
}

const REF_TYPES = new Set(["requisition", "purchase_order", "invoice", "award"]);

/** "Requisition" / "طلب شراء"; an unknown reference type is described, not printed as a token. */
export function refTypeLabel(refType: string, t: TFunction): string {
  return REF_TYPES.has(refType) ? t(`budgets.refTypes.${refType}`) : t("budgets.refTypes.none");
}

export function actorLabel(entry: BudgetLedgerEntry, t: TFunction): string {
  const kind = ["user", "agent", "system"].includes(entry.actor_type) ? entry.actor_type : "system";
  const label = t(`budgets.actors.${kind}`);
  return entry.actor_id ? `${label} · ${entry.actor_id.slice(0, 8)}` : label;
}

/** An override shows on the movement it authorised, so a reader can see who let it through. */
export function isOverride(entry: BudgetLedgerEntry): boolean {
  return Boolean(entry.override) || entry.reason.startsWith("OVERRIDE:");
}

export function scopeText(budget: Budget | { cost_center_name: string; cost_center_name_ar: string; cost_center_code: string | null; category_name: string; category_name_ar: string; category_code: string | null }, lang: AppLang): string {
  const centre = lang === "ar" && budget.cost_center_name_ar ? budget.cost_center_name_ar : budget.cost_center_name;
  const category = lang === "ar" && budget.category_name_ar ? budget.category_name_ar : budget.category_name;
  const centreText = centre || budget.cost_center_code || "";
  const parts = [centreText, category || budget.category_code || ""].filter(Boolean);
  return parts.join(" · ");
}

export type MoneyTotal = { currency: string; amount: number };

/** Caps in different currencies are never added together; each currency keeps its own total. */
export function totalsByCurrency(items: Budget[], pick: (budget: Budget) => string): MoneyTotal[] {
  const totals = new Map<string, number>();
  for (const item of items) {
    const value = Number(pick(item) || 0);
    if (!Number.isFinite(value)) continue;
    totals.set(item.currency, (totals.get(item.currency) ?? 0) + value);
  }
  return [...totals.entries()]
    .map(([currency, amount]) => ({ currency, amount }))
    .sort((a, b) => b.amount - a.amount);
}

export function usageTone(pctUsed: number, overCap: boolean): Tone {
  if (overCap || pctUsed > 100) return "danger";
  if (pctUsed >= 85) return "warn";
  return "gold";
}

export const LEDGER_KINDS: BudgetLedgerKind[] = ["commit", "consume", "release", "adjust"];
