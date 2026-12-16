import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Spinner, useToast } from "@/components/ui";
import { Drawer } from "@/components/ui";
import { api } from "@/lib/api";
import { budgetErrorMessage } from "@/lib/budget";
import type { AppLang } from "@/i18n";
import type { Budget, ScopeOptions } from "@/lib/types";

const CURRENCIES = ["EGP", "USD", "EUR", "SAR", "AED", "KWD", "QAR", "GBP"];

function isoDate(value: string): string {
  // A date input gives `yyyy-mm-dd`; the API stores an instant, and a period is a calendar day.
  return value ? `${value}T00:00:00Z` : "";
}

function dayValue(value: string | undefined): string {
  return value ? value.slice(0, 10) : "";
}

/**
 * Create or edit an envelope.
 *
 * Editing cannot move the scope, the period or the currency: the ledger's meaning is "this scope, this
 * period, this currency", so changing them would rewrite history rather than correct a typo. The
 * fields are therefore only shown on create, and the API refuses the same things.
 */
export function BudgetFormDrawer({
  open,
  onClose,
  budget,
  onSaved,
}: {
  open: boolean;
  onClose: () => void;
  budget?: Budget | null;
  onSaved: (saved: Budget) => Promise<void> | void;
}) {
  const { t, i18n } = useTranslation();
  const lang = (i18n.language === "ar" ? "ar" : "en") as AppLang;
  const toast = useToast();
  const queryClient = useQueryClient();
  const editing = Boolean(budget);

  const [name, setName] = useState("");
  const [nameAr, setNameAr] = useState("");
  const [code, setCode] = useState("");
  const [amount, setAmount] = useState("");
  const [currency, setCurrency] = useState("EGP");
  const [status, setStatus] = useState<"active" | "closed">("active");
  const [notes, setNotes] = useState("");
  const [periodStart, setPeriodStart] = useState("");
  const [periodEnd, setPeriodEnd] = useState("");
  const [costCenter, setCostCenter] = useState("");
  const [category, setCategory] = useState("");
  const [error, setError] = useState("");

  const options = useQuery({
    queryKey: ["budget-scope-options"],
    queryFn: () => api.get<ScopeOptions>("/api/v1/budgets/scope-options"),
    enabled: open,
    staleTime: 5 * 60_000,
  });

  useEffect(() => {
    if (!open) return;
    setError("");
    setName(budget?.name ?? "");
    setNameAr(budget?.name_ar ?? "");
    setCode(budget?.code ?? "");
    setAmount(budget?.amount ?? "");
    setCurrency(budget?.currency ?? "EGP");
    setStatus(budget?.status ?? "active");
    setNotes(budget?.notes ?? "");
    setPeriodStart(dayValue(budget?.period_start));
    setPeriodEnd(dayValue(budget?.period_end));
    setCostCenter(budget?.cost_center_id ?? "");
    setCategory(budget?.category_code ?? "");
  }, [open, budget]);

  const mutation = useMutation({
    mutationFn: async () => {
      if (editing && budget) {
        return api.patch<Budget>(`/api/v1/budgets/${budget.id}`, {
          name, name_ar: nameAr, amount, status, notes,
        });
      }
      return api.post<Budget>("/api/v1/budgets", {
        code, name, name_ar: nameAr, amount, currency, notes,
        period_start: isoDate(periodStart), period_end: isoDate(periodEnd),
        cost_center_id: costCenter || null, category_code: category || null,
      });
    },
    onSuccess: async (saved) => {
      await queryClient.invalidateQueries({ queryKey: ["budgets"] });
      await queryClient.invalidateQueries({ queryKey: ["budget", saved.id] });
      toast.push(editing ? t("common.save") : t("budgets.newBudget"), "ok");
      await onSaved(saved);
      onClose();
    },
    onError: (err) => setError(budgetErrorMessage(err, t)),
  });

  const ready = name.trim().length >= 2 && Number(amount) >= 0 && amount !== ""
    && (editing || (periodStart !== "" && periodEnd !== ""));

  return (
    <Drawer
      open={open}
      onClose={onClose}
      title={editing ? t("budgets.editBudget") : t("budgets.newBudget")}
      description={t("budgets.subtitle")}
      footer={
        <div className="flex items-center justify-end gap-2">
          <button type="button" className="btn-ghost" onClick={onClose}>{t("common.cancel")}</button>
          <button
            type="button"
            className="btn-primary"
            disabled={!ready || mutation.isPending}
            onClick={() => { setError(""); mutation.mutate(); }}
          >
            {mutation.isPending ? <Spinner /> : null}
            {t("common.save")}
          </button>
        </div>
      }
    >
      <div className="space-y-3">
        <div className="grid grid-cols-2 gap-3">
          <div>
            <label className="label" htmlFor="budget-name">{t("budgets.fields.name")}</label>
            <input id="budget-name" className="input" value={name} onChange={(event) => setName(event.target.value)} />
          </div>
          <div>
            <label className="label" htmlFor="budget-name-ar">{t("budgets.fields.nameAr")}</label>
            <input id="budget-name-ar" className="input" dir="rtl" value={nameAr}
                   onChange={(event) => setNameAr(event.target.value)} />
          </div>
        </div>

        {!editing ? (
          <>
            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className="label" htmlFor="budget-code">{t("budgets.fields.code")}</label>
                <input id="budget-code" className="input" value={code} onChange={(event) => setCode(event.target.value)} />
              </div>
              <div>
                <label className="label" htmlFor="budget-currency">{t("budgets.fields.currency")}</label>
                <select id="budget-currency" className="input" value={currency}
                        onChange={(event) => setCurrency(event.target.value)}>
                  {CURRENCIES.map((item) => <option key={item} value={item}>{item}</option>)}
                </select>
              </div>
            </div>
            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className="label" htmlFor="budget-start">{t("budgets.fields.periodStart")}</label>
                <input id="budget-start" type="date" className="input" value={periodStart}
                       onChange={(event) => setPeriodStart(event.target.value)} />
              </div>
              <div>
                <label className="label" htmlFor="budget-end">{t("budgets.fields.periodEnd")}</label>
                <input id="budget-end" type="date" className="input" value={periodEnd}
                       onChange={(event) => setPeriodEnd(event.target.value)} />
              </div>
            </div>
            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className="label" htmlFor="budget-centre">{t("budgets.fields.costCenter")}</label>
                <select id="budget-centre" className="input" value={costCenter}
                        onChange={(event) => setCostCenter(event.target.value)}>
                  <option value="">{t("budgets.fields.allScopes")}</option>
                  {(options.data?.cost_centers ?? []).map((row) => (
                    <option key={row.id} value={row.id}>
                      {lang === "ar" && row.name_ar ? row.name_ar : row.name} · {row.code}
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <label className="label" htmlFor="budget-category">{t("budgets.fields.category")}</label>
                <select id="budget-category" className="input" value={category}
                        onChange={(event) => setCategory(event.target.value)}>
                  <option value="">{t("budgets.fields.allScopes")}</option>
                  {(options.data?.categories ?? []).map((row) => (
                    <option key={row.code} value={row.code}>
                      {lang === "ar" && row.name_ar ? row.name_ar : row.name}
                    </option>
                  ))}
                </select>
              </div>
            </div>
          </>
        ) : null}

        <div className="grid grid-cols-2 gap-3">
          <div>
            <label className="label" htmlFor="budget-amount">{t("budgets.fields.amount")}</label>
            <input id="budget-amount" className="input tabular" inputMode="decimal" value={amount}
                   onChange={(event) => setAmount(event.target.value)} />
          </div>
          {editing ? (
            <div>
              <label className="label" htmlFor="budget-status">{t("budgets.fields.status")}</label>
              <select id="budget-status" className="input" value={status}
                      onChange={(event) => setStatus(event.target.value as "active" | "closed")}>
                <option value="active">{t("budgets.statuses.active")}</option>
                <option value="closed">{t("budgets.statuses.closed")}</option>
              </select>
            </div>
          ) : null}
        </div>

        <div>
          <label className="label" htmlFor="budget-notes">{t("budgets.fields.notes")}</label>
          <textarea id="budget-notes" className="input min-h-20" value={notes}
                    onChange={(event) => setNotes(event.target.value)} />
        </div>

        {error ? (
          <p role="alert" className="rounded-md border border-[color:var(--danger)]/40 bg-[color:var(--danger)]/10 px-3 py-2 text-2xs text-[color:var(--danger-ink)]">
            {error}
          </p>
        ) : null}
      </div>
    </Drawer>
  );
}
