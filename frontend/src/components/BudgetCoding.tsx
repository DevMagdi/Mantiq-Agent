import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, Wallet } from "lucide-react";
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Badge, Spinner, useToast } from "@/components/ui";
import { api } from "@/lib/api";
import { budgetErrorMessage, scopeText } from "@/lib/budget";
import { money } from "@/lib/format";
import type { AppLang } from "@/i18n";
import type { RequisitionCoding, ScopeOptions } from "@/lib/types";

/**
 * The coding step: which envelope this requisition is charged to.
 *
 * Coded before submit, the request is checked against the envelope at submit time. Left uncoded it
 * is never checked at all, so the hint says so rather than letting the silence read as "fine".
 */
export function BudgetCoding({ prId, onChanged }: { prId: string; onChanged: () => Promise<void> }) {
  const { t, i18n } = useTranslation();
  const lang = (i18n.language === "ar" ? "ar" : "en") as AppLang;
  const toast = useToast();
  const queryClient = useQueryClient();

  const [costCenter, setCostCenter] = useState("");
  const [category, setCategory] = useState("");

  const coding = useQuery({
    queryKey: ["requisition-coding", prId],
    queryFn: () => api.get<RequisitionCoding>(`/api/v1/requests/${prId}/coding`),
  });

  const options = useQuery({
    queryKey: ["budget-scope-options"],
    queryFn: () => api.get<ScopeOptions>("/api/v1/budgets/scope-options"),
    staleTime: 5 * 60_000,
  });

  useEffect(() => {
    if (!coding.data) return;
    setCostCenter(coding.data.cost_center_id ?? "");
    setCategory(coding.data.category_code ?? "");
  }, [coding.data]);

  const mutation = useMutation({
    mutationFn: (body: { cost_center_id: string | null; category_code: string | null }) =>
      api.patch<RequisitionCoding>(`/api/v1/requests/${prId}/coding`, body),
    onSuccess: async (saved) => {
      queryClient.setQueryData(["requisition-coding", prId], saved);
      toast.push(t("budgets.coding.saved"), "ok");
      await onChanged();
    },
    onError: (error) => toast.push(budgetErrorMessage(error, t), "danger"),
  });

  const data = coding.data;
  const locked = data?.locked ?? false;
  const dirty = data ? costCenter !== (data.cost_center_id ?? "") || category !== (data.category_code ?? "") : false;

  const budget = data?.budget ?? null;
  const estimate = Number(data?.total_estimate ?? 0);
  // The mode decides whether any of the warnings below will actually stop anything. Rendering the
  // numbers without it is what made an enforcing tenant and a recording one look identical.
  const enforcementOff = data?.enforcement ? data.enforcement.enforced === false : false;
  const available = budget ? Number(budget.state.available) : 0;
  const shortfall = budget && estimate > available ? estimate - available : 0;

  return (
    <section className="space-y-2 rounded-lg border border-line bg-surface-raised/40 p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold text-ink">{t("budgets.coding.title")}</h3>
          <p className="mt-0.5 text-2xs text-ink-muted">{t("budgets.coding.subtitle")}</p>
        </div>
        {locked ? <Badge tone="warn">{t("budgets.coding.locked")}</Badge> : null}
      </div>

      {coding.isLoading ? (
        <div className="flex items-center gap-2 text-2xs text-ink-muted"><Spinner /> {t("common.loading")}</div>
      ) : coding.error ? (
        <p className="text-2xs text-[color:var(--danger-ink)]">{t("budgets.errors.generic")}</p>
      ) : (
        <>
          <div className="grid gap-2 sm:grid-cols-2">
            <div>
              <label className="label" htmlFor={`coding-centre-${prId}`}>{t("budgets.coding.costCenter")}</label>
              <select
                id={`coding-centre-${prId}`}
                className="input"
                value={costCenter}
                disabled={locked || mutation.isPending}
                onChange={(event) => setCostCenter(event.target.value)}
              >
                <option value="">{t("budgets.coding.none")}</option>
                {(options.data?.cost_centers ?? []).map((row) => (
                  <option key={row.id} value={row.id}>
                    {lang === "ar" && row.name_ar ? row.name_ar : row.name} · {row.code}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="label" htmlFor={`coding-category-${prId}`}>{t("budgets.coding.category")}</label>
              <select
                id={`coding-category-${prId}`}
                className="input"
                value={category}
                disabled={locked || mutation.isPending}
                onChange={(event) => setCategory(event.target.value)}
              >
                <option value="">{t("budgets.coding.none")}</option>
                {(options.data?.categories ?? []).map((row) => (
                  <option key={row.code} value={row.code}>
                    {lang === "ar" && row.name_ar ? row.name_ar : row.name}
                  </option>
                ))}
              </select>
            </div>
          </div>

          {budget ? (
            <div className="rounded-md border border-line bg-surface px-3 py-2">
              <p className="flex items-center gap-1.5 text-2xs font-semibold text-ink">
                <Wallet className="size-3.5 text-gold" aria-hidden />
                {t("budgets.coding.chargedTo", { code: budget.code })}
                {scopeText(budget, lang) ? <span className="text-ink-subtle">· {scopeText(budget, lang)}</span> : null}
              </p>
              <div className="mt-1 flex flex-wrap gap-4 text-2xs text-ink-muted">
                <span className="tabular">
                  {t("budgets.coding.availableNow")}: {money(budget.state.available, budget.state.currency, lang)}
                </span>
                <span className="tabular">
                  {t("budgets.coding.afterThis")}:{" "}
                  {money(available - estimate, budget.state.currency, lang)}
                </span>
              </div>
              {shortfall > 0 ? (
                <p className="mt-1 flex items-center gap-1.5 text-2xs text-[color:var(--warn-ink)]">
                  <AlertTriangle className="size-3.5" aria-hidden />
                  {t("budgets.coding.exceeds", { amount: money(shortfall, budget.state.currency, lang) })}
                  {enforcementOff ? <span className="text-ink-muted">{t("budgets.coding.exceedsNotRefused")}</span> : null}
                </p>
              ) : null}
            </div>
          ) : data?.coded ? (
            <p className="text-2xs text-ink-muted">{t("budgets.coding.noBudget")}</p>
          ) : (
            <p className="text-2xs text-ink-muted">{t("budgets.coding.submitHint")}</p>
          )}

          {enforcementOff ? (
            <p className="text-2xs text-ink-muted">{t("budgets.coding.enforcementOff")}</p>
          ) : null}

          {!locked ? (
            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                className="btn-secondary"
                disabled={!dirty || mutation.isPending}
                onClick={() => mutation.mutate({ cost_center_id: costCenter || null, category_code: category || null })}
              >
                {mutation.isPending ? <Spinner /> : null}
                {t("budgets.coding.save")}
              </button>
              {data?.coded ? (
                <button
                  type="button"
                  className="btn-ghost"
                  disabled={mutation.isPending}
                  onClick={() => mutation.mutate({ cost_center_id: null, category_code: null })}
                >
                  {t("budgets.coding.clearance")}
                </button>
              ) : null}
            </div>
          ) : null}
        </>
      )}
    </section>
  );
}
