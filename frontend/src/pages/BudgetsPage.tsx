import { useQuery } from "@tanstack/react-query";
import { ArrowRight, Plus, Wallet } from "lucide-react";
import { useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import { PageHeading } from "@/components/Shell";
import { BudgetFormDrawer } from "@/components/BudgetFormDrawer";
import { Card, EmptyState, ErrorState, Kpi, LoadingBlock, Progress, StatusChip, cn } from "@/components/ui";
import { api, errorMessage } from "@/lib/api";
import { scopeText, totalsByCurrency, usageTone } from "@/lib/budget";
import { date, money, num } from "@/lib/format";
import { useAuth } from "@/lib/session";
import { PERM } from "@/lib/permissions";
import type { AppLang } from "@/i18n";
import type { Budget, Page } from "@/lib/types";

type PeriodFilter = "active" | "all";
type StatusFilter = "all" | "active" | "closed";

export default function BudgetsPage() {
  const { t, i18n } = useTranslation();
  const lang = (i18n.language === "ar" ? "ar" : "en") as AppLang;
  const { can } = useAuth();
  const [period, setPeriod] = useState<PeriodFilter>("active");
  const [status, setStatus] = useState<StatusFilter>("all");
  const [creating, setCreating] = useState(false);

  const list = useQuery({
    queryKey: ["budgets", period, status],
    queryFn: () =>
      api.get<Page<Budget>>(
        `/api/v1/budgets?page_size=200&period=${period}${status === "all" ? "" : `&status=${status}`}`,
      ),
  });

  const items = useMemo(() => list.data?.items ?? [], [list.data]);
  const caps = totalsByCurrency(items, (row) => row.amount);
  const committed = totalsByCurrency(items, (row) => row.state.committed);
  const consumed = totalsByCurrency(items, (row) => row.state.consumed);
  const available = totalsByCurrency(items, (row) => row.state.available);
  const overCap = items.filter((row) => row.state.over_cap).length;

  const moneyList = (totals: { currency: string; amount: number }[]) =>
    totals.length === 0
      ? money("0", items[0]?.currency ?? "EGP", lang)
      : totals.map((total) => money(total.amount, total.currency, lang)).join(" · ");

  if (list.isLoading) return <LoadingBlock rows={8} />;
  if (list.error) {
    return <ErrorState message={errorMessage(list.error)} onRetry={() => void list.refetch()} />;
  }

  return (
    <div className="space-y-5">
      <PageHeading
        title={t("budgets.title")}
        subtitle={t("budgets.subtitle")}
        eyebrow={t("nav.groups.sourcing")}
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <div className="segmented" role="group" aria-label={t("budgets.fields.period")}>
              {(["active", "all"] as PeriodFilter[]).map((value) => (
                <button
                  key={value}
                  type="button"
                  className="segmented-item"
                  aria-pressed={period === value}
                  onClick={() => setPeriod(value)}
                >
                  {t(`budgets.periodFilter.${value}`)}
                </button>
              ))}
            </div>
            {can(PERM.budgetWrite) ? (
              <button type="button" className="btn-primary" onClick={() => setCreating(true)}>
                <Plus className="size-4" aria-hidden />
                {t("budgets.newBudget")}
              </button>
            ) : null}
          </div>
        }
      />

      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <Kpi label={t("budgets.kpi.cap")} value={moneyList(caps)} icon={<Wallet className="size-4" />}
             hint={`${t("budgets.kpi.envelopes")}: ${num(items.length, lang)}`} />
        <Kpi label={t("budgets.kpi.committed")} value={moneyList(committed)} />
        <Kpi label={t("budgets.kpi.consumed")} value={moneyList(consumed)} />
        <Kpi
          label={t("budgets.kpi.available")}
          value={moneyList(available)}
          hint={overCap > 0 ? `${t("budgets.kpi.overCap")}: ${num(overCap, lang)}` : undefined}
        />
      </div>

      <Card className="overflow-hidden">
        <div className="card-header">
          <div>
            <h2 className="text-sm font-semibold text-ink">{t("budgets.title")}</h2>
            <p className="mt-0.5 text-2xs text-ink-muted">{t("budgets.subtitle")}</p>
          </div>
          <div className="segmented" role="group" aria-label={t("budgets.fields.status")}>
            {(["all", "active", "closed"] as StatusFilter[]).map((value) => (
              <button
                key={value}
                type="button"
                className="segmented-item"
                aria-pressed={status === value}
                onClick={() => setStatus(value)}
              >
                {value === "all" ? t("common.all") : t(`budgets.statuses.${value}`)}
              </button>
            ))}
          </div>
        </div>

        {items.length === 0 ? (
          <EmptyState
            title={t("budgets.empty")}
            description={t("budgets.emptyHint")}
            icon={<Wallet className="size-5" />}
            action={
              can(PERM.budgetWrite) ? (
                <button type="button" className="btn-secondary" onClick={() => setCreating(true)}>
                  {t("budgets.newBudget")}
                </button>
              ) : undefined
            }
          />
        ) : (
          <div className="table-scroll">
            <table className="table-dense">
              <thead>
                <tr>
                  <th>{t("budgets.fields.name")}</th>
                  <th>{t("budgets.fields.scope")}</th>
                  <th>{t("budgets.fields.period")}</th>
                  <th className="text-end">{t("budgets.detail.cap")}</th>
                  <th className="text-end">{t("budgets.detail.committed")}</th>
                  <th className="text-end">{t("budgets.detail.consumed")}</th>
                  <th className="text-end">{t("budgets.detail.available")}</th>
                  <th>{t("budgets.detail.utilisation")}</th>
                  <th className="text-end">{t("common.actions")}</th>
                </tr>
              </thead>
              <tbody>
                {items.map((row) => (
                  <tr key={row.id} className="group">
                    <td>
                      <Link to={`/budgets/${row.id}`} className="block">
                        <span className="block text-[0.8125rem] font-semibold text-ink group-hover:text-gold">
                          {lang === "ar" && row.name_ar ? row.name_ar : row.name}
                        </span>
                        <span className="block font-mono text-2xs text-ink-subtle">{row.code}</span>
                      </Link>
                    </td>
                    <td className="text-2xs text-ink-muted">
                      {scopeText(row, lang) || t("budgets.detail.unscoped")}
                    </td>
                    <td className="tabular text-2xs text-ink-muted">
                      {date(row.period_start, lang)} – {date(row.period_end, lang)}
                    </td>
                    <td className="tabular text-end text-[0.8125rem] text-ink">
                      {money(row.amount, row.currency, lang)}
                    </td>
                    <td className="tabular text-end text-[0.8125rem] text-ink-muted">
                      {money(row.state.committed, row.currency, lang)}
                    </td>
                    <td className="tabular text-end text-[0.8125rem] text-ink-muted">
                      {money(row.state.consumed, row.currency, lang)}
                    </td>
                    <td
                      className={cn(
                        "tabular text-end text-[0.8125rem]",
                        row.state.over_cap ? "text-[color:var(--danger-ink)]" : "text-ink",
                      )}
                    >
                      {money(row.state.available, row.currency, lang)}
                    </td>
                    <td>
                      <div className="flex w-28 items-center gap-2">
                        <Progress value={row.state.pct_used} tone={usageTone(row.state.pct_used, row.state.over_cap)} />
                        <span className="tabular text-2xs text-ink-muted">{row.state.pct_used.toFixed(0)}%</span>
                      </div>
                    </td>
                    <td className="text-end">
                      <div className="flex items-center justify-end gap-2">
                        <StatusChip status={row.status} label={t(`budgets.statuses.${row.status}`)} />
                        <Link
                          to={`/budgets/${row.id}`}
                          className="inline-flex items-center gap-1 text-2xs font-medium text-gold hover:underline"
                        >
                          {t("common.details")}
                          <ArrowRight className="size-3 rtl:rotate-180" aria-hidden />
                        </Link>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      <BudgetFormDrawer
        open={creating}
        onClose={() => setCreating(false)}
        onSaved={() => {
          void list.refetch();
        }}
      />
    </div>
  );
}
