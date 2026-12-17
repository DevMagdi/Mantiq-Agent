import { useMutation } from "@tanstack/react-query";
import { AlertTriangle, CheckCircle2, Eye, FileSpreadsheet, Sparkles, ThumbsUp } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Badge, Card, CardHeader, EmptyState, ErrorState, LoadingBlock, Progress, Spinner, StatusChip, cn, useToast } from "@/components/ui";
import { api, errorMessage } from "@/lib/api";
import { date, money, num, percent } from "@/lib/format";
import type { AppLang } from "@/i18n";
import type { Comparison, ComparisonColumn, Recommendation } from "@/lib/types";

export function ComparisonMatrix({
  data,
  loading,
  error,
  onRetry,
}: {
  data?: Comparison;
  loading: boolean;
  error: unknown;
  onRetry: () => void;
}) {
  const { t, i18n } = useTranslation();
  const lang = (i18n.language === "ar" ? "ar" : "en") as AppLang;
  const toast = useToast();
  const [recommendation, setRecommendation] = useState<Recommendation | null>(null);

  const recommend = useMutation({
    mutationFn: () => api.post<Recommendation>(`/api/v1/rfqs/${data?.rfq.id}/recommend`),
    onSuccess: (result) => setRecommendation(result),
    onError: (err) => toast.push(errorMessage(err), "danger"),
  });

  if (loading) return <LoadingBlock rows={6} />;
  if (error) return <ErrorState message={errorMessage(error)} onRetry={onRetry} />;
  if (!data || data.columns.length === 0) {
    return (
      <Card>
        <EmptyState
          title={t("common.empty")}
          description={t("rfqs.comparison")}
          icon={<FileSpreadsheet className="size-5" aria-hidden />}
        />
      </Card>
    );
  }

  // No fallback to the first column: when the API says nobody is best value (every offer is
  // low-confidence, or none is trustworthy) the matrix must not tint one anyway and leave a reader
  // thinking that column won.
  const bestOfferId = data.columns.find((column) => column.is_best_value)?.offer_id;
  const noBestValue = bestOfferId === undefined && data.columns.some((column) => column.is_low_confidence);
  const cellFor = (row: Comparison["rows"][number], offerId: string) => row.cells.find((cell) => cell.offer_id === offerId);

  const summaryRows: { label: string; render: (column: ComparisonColumn) => React.ReactNode }[] = [
    { label: t("rfqs.tco"), render: (column) => <span className="font-semibold tabular">{money(column.tco_total, data.rfq.currency, lang)}</span> },
    { label: t("rfqs.landed"), render: (column) => <span className="tabular">{money(column.landed_cost, data.rfq.currency, lang)}</span> },
    { label: t("common.total"), render: (column) => <span className="tabular">{money(column.subtotal, data.rfq.currency, lang)}</span> },
    { label: t("rfqs.leadTime"), render: (column) => <span className="tabular">{column.lead_time_days != null ? `${num(column.lead_time_days, lang)} ${t("dashboard.days")}` : "—"}</span> },
    { label: t("rfqs.validity"), render: (column) => <span className="tabular">{date(column.validity_date, lang)}</span> },
    { label: t("publicForm.payment"), render: (column) => <span>{column.payment_terms ?? "—"}</span> },
    { label: t("publicForm.incoterm"), render: (column) => <span>{column.incoterm ?? "—"}</span> },
    { label: t("common.status"), render: (column) => <StatusChip status={column.status} /> },
  ];

  return (
    <div className="space-y-3">
      {data.blocked_for_low_confidence ? (
        <div className="flex items-start gap-2 rounded-md border border-gold/40 bg-gold/10 px-3 py-2 text-xs text-ink">
          <AlertTriangle className="mt-0.5 size-4 text-gold" aria-hidden />
          <span>
            {t("rfqs.lowConfidence")}
            {noBestValue ? <span className="mt-1 block font-semibold">{t("rfqs.noBestValue")}</span> : null}
          </span>
        </div>
      ) : null}

      <Card className="overflow-x-auto">
        <CardHeader
          title={t("rfqs.comparison")}
          subtitle={`${data.rfq.code} · ${t("rfqs.tco")} · ${date(data.generated_at, lang)}`}
          action={
            <button type="button" className="btn-secondary" onClick={() => recommend.mutate()} disabled={recommend.isPending}>
              {recommend.isPending ? <Spinner /> : <Sparkles className="size-4" aria-hidden />}
              {t("rfqs.recommend")}
            </button>
          }
        />
        <table className="table-dense min-w-[52rem]">
          <thead>
            <tr>
              <th className="sticky start-0 z-10 bg-surface-alt">{t("common.details")}</th>
              {data.columns.map((column) => (
                <th key={column.offer_id} className="min-w-40 text-start">
                  <div className="flex flex-col gap-1">
                    <span className="text-sm font-semibold text-ink">
                      {lang === "ar" && column.supplier_name_ar ? column.supplier_name_ar : column.supplier_name}
                    </span>
                    <div className="flex flex-wrap items-center gap-1">
                      <Badge tone={column.is_best_value ? "gold" : "neutral"}>{`${t("rfqs.rank")} ${column.rank}`}</Badge>
                      {column.is_low_confidence ? <Badge tone="warn">{t("rfqs.lowConfidenceShort")}</Badge> : null}
                    </div>
                  </div>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {data.rows.map((row) => (
              <tr key={row.rfq_line_id}>
                <td className="sticky start-0 z-[1] bg-surface-alt/95">
                  <p className="text-xs text-ink">{`${row.line_no}. ${row.description}`}</p>
                  <p className="text-2xs text-ink-subtle">
                    {`${num(row.quantity, lang, 2)} ${row.uom}`}
                    {row.target_price ? ` · ${t("rfqs.target")} ${money(row.target_price, data.rfq.currency, lang)}` : ""}
                  </p>
                </td>
                {data.columns.map((column) => {
                  const cell = cellFor(row, column.offer_id);
                  const isBest = cell?.unit_price === row.best_unit_price;
                  return (
                    <td key={column.offer_id} className={cn("align-top text-sm", column.is_best_value && "bg-gold/5")}>
                      {cell ? (
                        <div className="flex flex-col gap-0.5">
                          <span className={cn("tabular", isBest && "font-semibold text-[color:var(--gold-300)]")}>
                            {money(cell.unit_price, cell.currency, lang)}
                            <span className="text-2xs text-ink-subtle">{` / ${row.uom}`}</span>
                          </span>
                          <span className="tabular text-2xs text-ink-subtle">{money(cell.line_total, cell.currency, lang)}</span>
                          <span className="flex items-center gap-1 text-2xs">
                            {cell.verified ? (
                              <Badge tone="ok">
                                <CheckCircle2 className="size-2.5" aria-hidden /> {t("common.yes")}
                              </Badge>
                            ) : (
                              <Badge tone="warn">
                                <Eye className="size-2.5" aria-hidden /> {t("agents.verify")}
                              </Badge>
                            )}
                            {cell.low_confidence ? <Badge tone="danger">?</Badge> : null}
                          </span>
                        </div>
                      ) : (
                        <span className="text-ink-subtle">—</span>
                      )}
                    </td>
                  );
                })}
              </tr>
            ))}
            {summaryRows.map((row) => (
              <tr key={row.label}>
                <td className="sticky start-0 z-[1] bg-surface-alt/95 text-xs text-ink-muted">{row.label}</td>
                {data.columns.map((column) => (
                  <td key={column.offer_id} className={cn("text-sm", column.offer_id === bestOfferId && "bg-gold/5")}>
                    {row.render(column)}
                  </td>
                ))}
              </tr>
            ))}
            <tr>
              <td className="sticky start-0 z-[1] bg-surface-alt/95 text-xs text-ink-muted">{t("rfqs.score")}</td>
              {data.columns.map((column) => (
                <td key={column.offer_id}>
                  <div className="w-32">
                    <Progress value={column.weighted_score} tone={column.is_best_value ? "gold" : "info"} />
                    <span className="tabular text-2xs text-ink-subtle">{percent(column.weighted_score)}</span>
                  </div>
                </td>
              ))}
            </tr>
          </tbody>
        </table>
      </Card>

      <Card>
        <CardHeader title={t("rfqs.weights")} subtitle={t("rfqs.comparison")} />
        <div className="grid gap-2 p-4 sm:grid-cols-5">
          {Object.entries(data.rfq.weights ?? {}).map(([key, weight]) => (
            <div key={key} className="rounded-md border border-line px-2 py-1.5">
              <p className="text-2xs uppercase text-ink-subtle">{key.replaceAll("_", " ")}</p>
              <p className="tabular text-sm">{percent(Number(weight) * 100, 0)}</p>
            </div>
          ))}
        </div>
      </Card>

      {recommendation ? (
        <Card className="p-4">
          <div className="flex items-start gap-3">
            {recommendation.recommended.length === 0 ? (
              <AlertTriangle className="mt-0.5 size-5 text-gold" aria-hidden />
            ) : (
              <ThumbsUp className="mt-0.5 size-5 text-gold" aria-hidden />
            )}
            <div className="min-w-0">
              {/* When nothing can be trusted the panel says that and names nobody: a supplier printed
                  as #1 under the notice above it is the screen recommending what it just disclaimed. */}
              {recommendation.recommended.length > 0 ? (
                <>
                  <p className="text-sm font-semibold text-ink">
                    {t("rfqs.recommend")}: {recommendation.recommended[0]?.supplier_name ?? "—"}
                  </p>
                  <ol className="mt-1 space-y-1 text-xs text-ink-muted">
                    {recommendation.recommended.map((entry) => (
                      <li key={entry.offer_id}>
                        {`#${entry.rank} ${entry.supplier_name} · ${percent(entry.weighted_score)} · ${money(entry.tco_total, data.rfq.currency, lang)}`}
                      </li>
                    ))}
                  </ol>
                </>
              ) : (
                <p className="text-sm font-semibold text-ink">{t("rfqs.noRecommendation")}</p>
              )}
              <p className="mt-2 whitespace-pre-wrap text-xs text-ink" dir="auto">
                {lang === "ar" ? recommendation.justification_ar : recommendation.justification_en}
              </p>
              <p className="mt-2 text-2xs text-ink-subtle">
                {`${t("agents.policy")}: ${t("rfqs.policyOk")} · ${t("approvals.subtitle")}`}
                {recommendation.number_violations?.length ? ` · ${recommendation.number_violations.length}` : ""}
              </p>
            </div>
          </div>
        </Card>
      ) : null}
    </div>
  );
}
