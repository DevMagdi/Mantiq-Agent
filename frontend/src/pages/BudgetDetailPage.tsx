import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Gauge, ShieldAlert, Wallet } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useParams } from "react-router-dom";
import { PageHeading } from "@/components/Shell";
import { BudgetFormDrawer } from "@/components/BudgetFormDrawer";
import { BudgetOverrideDrawer } from "@/components/BudgetOverrideDrawer";
import {
  Badge, Card, EmptyState, ErrorState, Kpi, LoadingBlock, Progress, Spinner, cn,
} from "@/components/ui";
import { api, errorMessage } from "@/lib/api";
import {
  LEDGER_KINDS, actorLabel, isOverride, kindTone, refTypeLabel, scopeText, usageTone,
} from "@/lib/budget";
import { date, dateTime, money, num } from "@/lib/format";
import { useAuth } from "@/lib/session";
import { PERM } from "@/lib/permissions";
import type { AppLang } from "@/i18n";
import type { Budget, BudgetLedgerEntry, BudgetLedgerKind, BudgetLedgerPage, BudgetOverride } from "@/lib/types";

const PAGE_SIZE = 25;

export default function BudgetDetailPage() {
  const { t, i18n } = useTranslation();
  const lang = (i18n.language === "ar" ? "ar" : "en") as AppLang;
  const { id = "" } = useParams();
  const { can } = useAuth();
  const queryClient = useQueryClient();

  const [kind, setKind] = useState<BudgetLedgerKind | "all">("all");
  const [refType, setRefType] = useState("");
  const [search, setSearch] = useState("");
  const [debounced, setDebounced] = useState("");
  const [page, setPage] = useState(1);
  const [editing, setEditing] = useState(false);
  const [overriding, setOverriding] = useState(false);

  useEffect(() => {
    const timer = setTimeout(() => setDebounced(search.trim()), 250);
    return () => clearTimeout(timer);
  }, [search]);

  useEffect(() => {
    setPage(1);
  }, [kind, refType, debounced]);

  const budget = useQuery({
    queryKey: ["budget", id],
    queryFn: () => api.get<Budget>(`/api/v1/budgets/${id}`),
    enabled: Boolean(id),
  });

  const ledger = useQuery({
    queryKey: ["budget-ledger", id, kind, refType, debounced, page],
    queryFn: () => {
      const params = new URLSearchParams({ page: String(page), page_size: String(PAGE_SIZE) });
      if (kind !== "all") params.set("kind", kind);
      if (refType) params.set("ref_type", refType);
      if (debounced) params.set("q", debounced);
      return api.get<BudgetLedgerPage>(`/api/v1/budgets/${id}/ledger?${params.toString()}`);
    },
    enabled: Boolean(id),
  });

  const pages = useMemo(() => {
    const total = ledger.data?.total ?? 0;
    return Math.max(1, Math.ceil(total / PAGE_SIZE));
  }, [ledger.data]);

  if (budget.isLoading) return <LoadingBlock rows={8} />;
  if (budget.error) {
    return <ErrorState message={errorMessage(budget.error)} onRetry={() => void budget.refetch()} />;
  }
  if (!budget.data) return null;

  const row = budget.data;
  const state = row.state;
  const scope = scopeText(row, lang);

  return (
    <div className="space-y-5">
      <Link to="/budgets" className="inline-flex items-center gap-1 text-2xs font-medium text-gold hover:underline">
        <ArrowLeft className="size-3 rtl:rotate-180" aria-hidden />
        {t("budgets.detail.back")}
      </Link>

      <PageHeading
        title={lang === "ar" && row.name_ar ? row.name_ar : row.name}
        subtitle={scope || t("budgets.detail.unscoped")}
        eyebrow={row.code}
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <Badge tone={row.status === "active" ? "ok" : "neutral"}>{t(`budgets.statuses.${row.status}`)}</Badge>
            <span className="tabular text-2xs text-ink-muted">
              {date(row.period_start, lang)} – {date(row.period_end, lang)}
            </span>
            {can(PERM.budgetOverride) && row.overrides_available ? (
              <button type="button" className="btn-secondary" onClick={() => setOverriding(true)}>
                <ShieldAlert className="size-4" aria-hidden />
                {t("budgets.override.action")}
              </button>
            ) : null}
            {can(PERM.budgetWrite) ? (
              <button type="button" className="btn-primary" onClick={() => setEditing(true)}>
                {t("budgets.editBudget")}
              </button>
            ) : null}
          </div>
        }
      />

      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <Kpi label={t("budgets.detail.cap")} value={money(state.cap, state.currency, lang)}
             icon={<Wallet className="size-4" />} />
        <Kpi label={t("budgets.detail.committed")} value={money(state.committed, state.currency, lang)}
             hint={`${state.pct_committed.toFixed(0)}% ${t("budgets.detail.ofCap")}`} />
        <Kpi label={t("budgets.detail.consumed")} value={money(state.consumed, state.currency, lang)}
             hint={`${state.pct_consumed.toFixed(0)}% ${t("budgets.detail.ofCap")}`} />
        <Kpi
          label={t("budgets.detail.available")}
          value={money(state.available, state.currency, lang)}
          hint={
            state.over_cap
              ? t("budgets.detail.overCap", { amount: money(Math.abs(Number(state.available)), state.currency, lang) })
              : `${state.pct_available.toFixed(0)}% ${t("budgets.detail.ofCap")}`
          }
          icon={<Gauge className="size-4" />}
        />
      </div>

      <Card>
        <div className="card-header">
          <div>
            <h2 className="text-sm font-semibold text-ink">{t("budgets.detail.utilisation")}</h2>
            <p className="mt-0.5 text-2xs text-ink-muted">{t("budgets.ledger.subtitle")}</p>
          </div>
          <div className="flex items-center gap-3 text-2xs text-ink-muted">
            <span className="tabular">
              {t("budgets.detail.entries")}: {num(row.ledger_entries ?? 0, lang)}
            </span>
            <span className="tabular">
              {t("budgets.detail.lastMovement")}: {row.last_movement_at ? dateTime(row.last_movement_at, lang) : t("budgets.detail.noMovement")}
            </span>
          </div>
        </div>
        <div className="space-y-2 px-4 py-4">
          <Progress value={state.pct_used} tone={usageTone(state.pct_used, state.over_cap)} />
          <div className="flex flex-wrap items-center justify-between gap-2 text-2xs text-ink-muted">
            <span className="tabular">
              {state.pct_used.toFixed(1)}% {t("budgets.detail.ofCap")}
            </span>
            <span className={cn("tabular", state.over_cap && "text-[color:var(--danger-ink)]")}>
              {money(state.committed, state.currency, lang)} + {money(state.consumed, state.currency, lang)}
            </span>
          </div>
        </div>
        {!state.enforcement_enabled ? (
          <div className="flex items-start gap-2 border-t border-line px-4 py-3 text-2xs text-[color:var(--warn-ink)]">
            <ShieldAlert className="mt-0.5 size-3.5 shrink-0" aria-hidden />
            <span>
              <strong className="font-semibold">{t("budgets.detail.enforcementOff")}.</strong>{" "}
              {t("budgets.detail.enforcementOffHint")}
            </span>
          </div>
        ) : null}
      </Card>

      <BudgetGrants
        budgetId={id}
        canRevoke={can(PERM.budgetOverride)}
        onChanged={() => {
          void budget.refetch();
          void ledger.refetch();
        }}
      />

      <Card className="overflow-hidden">
        <div className="card-header">
          <div>
            <h2 className="text-sm font-semibold text-ink">{t("budgets.ledger.title")}</h2>
            <p className="mt-0.5 text-2xs text-ink-muted">{t("budgets.ledger.subtitle")}</p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <select
              className="input h-8 py-1 text-2xs"
              value={refType}
              aria-label={t("budgets.ledger.refType")}
              onChange={(event) => setRefType(event.target.value)}
            >
              <option value="">{t("budgets.ledger.allRefTypes")}</option>
              {(["requisition", "purchase_order", "invoice", "award"] as const).map((value) => (
                <option key={value} value={value}>{t(`budgets.refTypes.${value}`)}</option>
              ))}
            </select>
            <input
              className="input h-8 w-56 py-1 text-2xs"
              value={search}
              placeholder={t("budgets.ledger.search")}
              aria-label={t("budgets.ledger.search")}
              onChange={(event) => setSearch(event.target.value)}
            />
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2 border-b border-line px-4 py-2">
          <button
            type="button"
            className="chip"
            aria-pressed={kind === "all"}
            onClick={() => setKind("all")}
          >
            {t("budgets.ledger.allKinds")}
          </button>
          {LEDGER_KINDS.map((value) => (
            <button
              key={value}
              type="button"
              className="chip"
              aria-pressed={kind === value}
              onClick={() => setKind(value)}
            >
              {t(`budgets.kinds.${value}`)}
            </button>
          ))}
          {Object.entries(ledger.data?.totals ?? {}).length > 0 ? (
            <span className="ms-auto text-2xs text-ink-muted">
              {t("budgets.ledger.totals")}:{" "}
              {Object.entries(ledger.data?.totals ?? {}).map(([movement, amount]) => (
                <span key={movement} className="tabular ms-2">
                  {t(`budgets.kinds.${movement}`)} {money(amount as string, state.currency, lang)}
                </span>
              ))}
            </span>
          ) : null}
        </div>

        {ledger.isLoading ? (
          <div className="flex items-center gap-2 p-6 text-2xs text-ink-muted"><Spinner /> {t("common.loading")}</div>
        ) : ledger.error ? (
          <ErrorState message={errorMessage(ledger.error)} onRetry={() => void ledger.refetch()} />
        ) : (ledger.data?.items.length ?? 0) === 0 ? (
          <EmptyState title={t("budgets.ledger.empty")} description={t("budgets.ledger.emptyHint")} />
        ) : (
          <div className="table-scroll">
            <table className="table-dense">
              <thead>
                <tr>
                  <th>{t("budgets.ledger.when")}</th>
                  <th>{t("budgets.ledger.kind")}</th>
                  <th>{t("budgets.ledger.document")}</th>
                  <th>{t("budgets.ledger.reason")}</th>
                  <th className="text-end">{t("budgets.ledger.amount")}</th>
                  <th className="text-end">{t("budgets.ledger.amountBase")}</th>
                  <th>{t("budgets.ledger.actor")}</th>
                </tr>
              </thead>
              <tbody>
                {ledger.data?.items.map((entry: BudgetLedgerEntry) => (
                  <tr key={entry.id}>
                    <td className="tabular text-2xs text-ink-muted">{dateTime(entry.created_at, lang)}</td>
                    <td>
                      <div className="flex flex-wrap items-center gap-1">
                        <Badge tone={kindTone(entry.kind)}>{t(`budgets.kinds.${entry.kind}`)}</Badge>
                        {isOverride(entry) ? <Badge tone="warn">{t("budgets.override.badge")}</Badge> : null}
                      </div>
                    </td>
                    <td className="text-2xs text-ink-muted">
                      <span className="block">{refTypeLabel(entry.ref_type, t)}</span>
                      <span className="block font-mono text-ink-subtle">{entry.ref_id.slice(0, 8)}</span>
                    </td>
                    <td className="max-w-[24rem] text-2xs text-ink">
                      {entry.override ? entry.override.reason : entry.reason.replace(/^OVERRIDE:\s*/, "") || "—"}
                      {entry.override ? (
                        <span className="mt-0.5 block text-ink-subtle">
                          {t("budgets.override.grantedBy")}: {entry.override.granted_by.slice(0, 8)}
                        </span>
                      ) : null}
                    </td>
                    <td className="tabular text-end text-[0.8125rem] text-ink">
                      {money(entry.amount, entry.currency, lang)}
                    </td>
                    <td className="tabular text-end text-2xs text-ink-muted">
                      {money(entry.amount_base, state.currency, lang)}
                      {entry.currency !== state.currency ? (
                        <span className="ms-1 text-ink-subtle">@ {Number(entry.rate_to_base).toFixed(4)}</span>
                      ) : null}
                    </td>
                    <td className="text-2xs text-ink-muted">{actorLabel(entry, t)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-line px-4 py-2 text-2xs text-ink-muted">
          <span className="tabular">
            {t("budgets.ledger.showing", {
              from: ledger.data?.total ? (page - 1) * PAGE_SIZE + 1 : 0,
              to: Math.min(page * PAGE_SIZE, ledger.data?.total ?? 0),
              total: ledger.data?.total ?? 0,
            })}
          </span>
          <div className="flex items-center gap-2">
            <span className="tabular">{t("budgets.ledger.page", { page, pages })}</span>
            <button type="button" className="btn-ghost h-7 px-2 text-2xs" disabled={page <= 1}
                    onClick={() => setPage((current) => Math.max(1, current - 1))}>
              {t("budgets.ledger.prev")}
            </button>
            <button type="button" className="btn-ghost h-7 px-2 text-2xs" disabled={page >= pages}
                    onClick={() => setPage((current) => Math.min(pages, current + 1))}>
              {t("budgets.ledger.next")}
            </button>
          </div>
        </div>
      </Card>

      <BudgetFormDrawer
        open={editing}
        onClose={() => setEditing(false)}
        budget={row}
        onSaved={() => {
          void budget.refetch();
          void ledger.refetch();
        }}
      />

      <BudgetOverrideDrawer
        open={overriding}
        onClose={() => setOverriding(false)}
        budget={row}
        onGranted={() => {
          void budget.refetch();
          void ledger.refetch();
          // The grant must appear without a reload: a grant you cannot see is not auditable.
          void queryClient.invalidateQueries({ queryKey: ["budget-overrides", id] });
        }}
      />
    </div>
  );
}

/**
 * The grants on this budget.
 *
 * A grant is only auditable if a person can read it back without opening the database, so this lists
 * every grant with the document it names, the ceiling, who granted it, why, and its state. Revoking
 * keeps the row: the history of who was let through, and who stopped it, is the point.
 */
function BudgetGrants({ budgetId, canRevoke, onChanged }: {
  budgetId: string;
  canRevoke: boolean;
  onChanged: () => void;
}) {
  const { t, i18n } = useTranslation();
  const lang = (i18n.language === "ar" ? "ar" : "en") as AppLang;
  const queryClient = useQueryClient();
  const [revoking, setRevoking] = useState<string | null>(null);
  const [reason, setReason] = useState("");

  const grants = useQuery({
    queryKey: ["budget-overrides", budgetId],
    queryFn: () => api.get<{ items: BudgetOverride[]; total: number }>(`/api/v1/budgets/${budgetId}/overrides`),
    enabled: Boolean(budgetId),
  });

  const revoke = useMutation({
    mutationFn: (overrideId: string) =>
      api.post(`/api/v1/budgets/${budgetId}/overrides/${overrideId}/revoke`, { reason }),
    onSuccess: async () => {
      setRevoking(null);
      setReason("");
      await queryClient.invalidateQueries({ queryKey: ["budget-overrides", budgetId] });
      onChanged();
    },
  });

  const items = grants.data?.items ?? [];
  if (items.length === 0) return null;

  return (
    <Card className="overflow-hidden">
      <div className="card-header">
        <div>
          <h2 className="text-sm font-semibold text-ink">{t("budgets.override.grants")}</h2>
          <p className="mt-0.5 text-2xs text-ink-muted">{t("budgets.override.subtitle")}</p>
        </div>
      </div>
      <div className="table-scroll">
        <table className="table-dense">
          <thead>
            <tr>
              <th>{t("budgets.ledger.document")}</th>
              <th className="text-end">{t("budgets.override.amount")}</th>
              <th>{t("budgets.override.reason")}</th>
              <th>{t("budgets.override.grantedBy")}</th>
              <th>{t("budgets.fields.status")}</th>
              <th className="text-end">{t("common.actions")}</th>
            </tr>
          </thead>
          <tbody>
            {items.map((grant) => (
              <tr key={grant.override_id}>
                <td className="text-2xs text-ink-muted">
                  <span className="block">{refTypeLabel(grant.ref_type, t)}</span>
                  <span className="block font-mono text-ink-subtle">{grant.ref_id.slice(0, 8)}</span>
                </td>
                <td className="tabular text-end text-[0.8125rem] text-ink">
                  {money(grant.amount, grant.currency, lang)}
                </td>
                <td className="max-w-[22rem] text-2xs text-ink">{grant.reason}</td>
                <td className="text-2xs text-ink-muted">
                  <span className="block font-mono">{grant.granted_by.slice(0, 8)}</span>
                  <span className="block text-ink-subtle">{grant.granted_at ? date(grant.granted_at, lang) : "—"}</span>
                </td>
                <td>
                  <Badge tone={grant.status === "revoked" ? "neutral" : "warn"}>
                    {grant.status === "revoked" ? t("budgets.override.revoked") : t("budgets.override.badge")}
                  </Badge>
                </td>
                <td className="text-end">
                  {canRevoke && grant.status !== "revoked" ? (
                    revoking === grant.override_id ? (
                      <span className="flex items-center justify-end gap-1">
                        <input
                          className="input h-7 w-40 py-1 text-2xs"
                          placeholder={t("budgets.override.revokeReason")}
                          aria-label={t("budgets.override.revokeReason")}
                          value={reason}
                          onChange={(event) => setReason(event.target.value)}
                        />
                        <button
                          type="button"
                          className="btn-ghost h-7 px-2 text-2xs"
                          disabled={revoke.isPending}
                          onClick={() => revoke.mutate(grant.override_id)}
                        >
                          {revoke.isPending ? <Spinner /> : t("common.confirm")}
                        </button>
                      </span>
                    ) : (
                      <button
                        type="button"
                        className="btn-ghost h-7 px-2 text-2xs"
                        onClick={() => { setRevoking(grant.override_id); setReason(""); }}
                      >
                        {t("budgets.override.revoke")}
                      </button>
                    )
                  ) : null}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  );
}
