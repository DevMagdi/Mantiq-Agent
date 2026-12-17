import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ClipboardCheck, Gauge, ShieldAlert, Undo2 } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Badge, ErrorState, LoadingBlock, Progress, useToast } from "@/components/ui";
import { api, errorMessage } from "@/lib/api";
import { date, num } from "@/lib/format";
import { PERM } from "@/lib/permissions";
import { useAuth } from "@/lib/session";
import type { AppLang } from "@/i18n";
import type { SupplierScorecard } from "@/lib/types";

const PERIODS = [90, 180, 365] as const;
const DECISIONS = ["approved", "watch", "probation", "suspended", "no_change"] as const;

function isoDay(offsetDays: number): string {
  const day = new Date();
  day.setUTCDate(day.getUTCDate() + offsetDays);
  return day.toISOString().slice(0, 10);
}

/**
 * What the supplier actually did: quality, on-time-in-full and invoice accuracy, measured from the
 * receipts and the three-way match rather than typed in. Every figure shows its sample size, because
 * a percentage over two deliveries is not the same claim as one over two hundred.
 */
export function SupplierPerformancePanel({ supplierId }: { supplierId: string }) {
  const { t, i18n } = useTranslation();
  const lang = (i18n.language === "ar" ? "ar" : "en") as AppLang;
  const toast = useToast();
  const queryClient = useQueryClient();
  const { can } = useAuth();
  const canWrite = can(PERM.supplierUpdate);

  const [days, setDays] = useState<number>(180);
  const [decision, setDecision] = useState<string>("no_change");
  const [notes, setNotes] = useState("");
  const [overrideValue, setOverrideValue] = useState("");
  const [overrideReason, setOverrideReason] = useState("");

  const card = useQuery({
    queryKey: ["supplier-scorecard", supplierId, days],
    queryFn: () =>
      api.get<SupplierScorecard>(
        `/api/v1/suppliers/${supplierId}/scorecard?period_start=${isoDay(-days)}&period_end=${isoDay(0)}`,
      ),
    enabled: can(PERM.supplierRead),
  });

  const refresh = async () => {
    await queryClient.invalidateQueries({ queryKey: ["supplier-scorecard", supplierId] });
  };

  const review = useMutation({
    mutationFn: () =>
      api.post(`/api/v1/suppliers/${supplierId}/reviews`, {
        period_start: isoDay(-days),
        period_end: isoDay(0),
        decision,
        notes,
      }),
    onSuccess: async () => {
      toast.push(t("suppliers.performance.reviewSaved"), "ok");
      setNotes("");
      await refresh();
    },
    onError: (error) => toast.push(errorMessage(error), "danger"),
  });

  const override = useMutation({
    mutationFn: () =>
      api.post(`/api/v1/suppliers/${supplierId}/quality-override`, {
        quality: Number(overrideValue),
        reason: overrideReason,
      }),
    onSuccess: async () => {
      toast.push(t("suppliers.performance.overrideSaved"), "ok");
      setOverrideValue("");
      setOverrideReason("");
      await refresh();
    },
    onError: (error) => toast.push(errorMessage(error), "danger"),
  });

  const clearOverride = useMutation({
    mutationFn: () =>
      api.post(
        `/api/v1/suppliers/${supplierId}/quality-override/clear?reason=${encodeURIComponent(t("suppliers.performance.clearedReason"))}`,
        {},
      ),
    onSuccess: async () => {
      toast.push(t("suppliers.performance.overrideCleared"), "ok");
      await refresh();
    },
    onError: (error) => toast.push(errorMessage(error), "danger"),
  });

  if (!can(PERM.supplierRead)) {
    return <p className="text-xs text-ink-subtle">{t("suppliers.performance.noAccess")}</p>;
  }
  if (card.isLoading) return <LoadingBlock rows={4} />;
  if (card.error) return <ErrorState message={errorMessage(card.error)} onRetry={() => void card.refetch()} />;
  if (!card.data) return null;

  const data = card.data;
  const reviews = data.reviews ?? [];
  // A number computed below the floor must not appear in the same visual language as one computed
  // above it: no bar and no percentage until the period can carry a score.
  const scoreable = data.score !== null;
  const metrics: { key: "quality" | "otif" | "invoice_accuracy"; label: string; sample: string }[] = [
    {
      key: "quality",
      label: t("suppliers.performance.quality"),
      sample: t("suppliers.performance.qualitySample", {
        accepted: data.metrics.quality.accepted_qty,
        delivered: data.metrics.quality.delivered_qty,
        count: data.metrics.quality.receipts,
      }),
    },
    {
      key: "otif",
      label: t("suppliers.performance.otif"),
      sample: t("suppliers.performance.otifSample", {
        hit: data.metrics.otif.otif_orders,
        count: data.metrics.otif.orders_measured,
      }),
    },
    {
      key: "invoice_accuracy",
      label: t("suppliers.performance.invoiceAccuracy"),
      sample: t("suppliers.performance.invoiceSample", {
        matched: data.metrics.invoice_accuracy.invoices_matched,
        count: data.metrics.invoice_accuracy.invoices_measured,
      }),
    },
  ];

  return (
    <div className="space-y-3 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        {PERIODS.map((option) => (
          <button
            key={option}
            type="button"
            onClick={() => setDays(option)}
            className={`chip ${days === option ? "border-gold text-gold" : "text-ink-muted"}`}
            aria-pressed={days === option}
          >
            {t("suppliers.performance.lastDays", { days: option })}
          </button>
        ))}
        {data.score !== null ? (
          <Badge tone={data.score >= 80 ? "ok" : data.score >= 60 ? "warn" : "danger"}>
            <Gauge className="size-3" aria-hidden /> {num(data.score, lang, 1)}
          </Badge>
        ) : data.score_withheld ? (
          <Badge tone="warn">{t("suppliers.performance.withheld")}</Badge>
        ) : (
          <Badge tone="neutral">{t("suppliers.performance.noEvidence")}</Badge>
        )}
      </div>

      <p className="text-2xs text-ink-muted" data-testid="evidence-sentence">
        {t("suppliers.performance.basedOn", {
          orders: data.evidence.orders_measured,
          receipts: data.evidence.receipts,
          invoices: data.evidence.invoices_measured,
          days: data.evidence.period_days,
        })}
      </p>
      {data.evidence.orders_without_promised_date > 0 ? (
        <p className="text-2xs text-[color:var(--warn-ink)]">
          {t("suppliers.performance.missingPromise", { count: data.evidence.orders_without_promised_date })}
        </p>
      ) : null}
      {!data.evidence.meets_floor ? (
        <p className="text-2xs text-ink-subtle">
          {t("suppliers.performance.floor", {
            orders: data.evidence.min_orders,
            receipts: data.evidence.min_receipts,
          })}
        </p>
      ) : null}

      <div className="space-y-2">
        {metrics.map((metric) => {
          const value = data.metrics[metric.key].score;
          return (
            <div key={metric.key} className="space-y-1">
              <div className="flex items-center gap-2">
                <span className="w-32 text-2xs text-ink-muted">{metric.label}</span>
                {value === null ? (
                  <span className="text-2xs text-ink-subtle">{t("suppliers.performance.unmeasured")}</span>
                ) : scoreable ? (
                  <>
                    <Progress value={value} tone={value >= 80 ? "ok" : value >= 60 ? "warn" : "danger"} />
                    <span className="tabular text-2xs">{num(value, lang, 1)}</span>
                  </>
                ) : (
                  // Below the evidence floor the metric is shown as what it is made of — the count —
                  // and not as a percentage with a bar. A perfect bar over one receipt reads as a
                  // perfect score no matter what the badge above it says, and the badge is not what a
                  // buyer scans.
                  <span className="text-2xs text-ink-subtle">{t("suppliers.performance.countOnly")}</span>
                )}
              </div>
              <p className="text-2xs text-ink-subtle">{metric.sample}</p>
            </div>
          );
        })}
      </div>

      <details className="rounded border border-line px-2 py-1.5">
        <summary className="cursor-pointer text-2xs text-ink-muted">{t("suppliers.performance.how")}</summary>
        <ul className="mt-1 space-y-1 text-2xs text-ink-subtle">
          {(["quality", "otif", "invoice_accuracy", "composite"] as const).map((key) => (
            <li key={key}>
              <span className="text-ink-muted">{t(`suppliers.performance.def.${key}`)}: </span>
              {data.definitions[key]}
            </li>
          ))}
        </ul>
      </details>

      <section className="rounded border border-line px-2 py-1.5">
        <p className="label">{t("suppliers.performance.qualityInForce")}</p>
        <p className="text-2xs text-ink-muted">
          {data.quality_in_force.source === "override"
            ? t("suppliers.performance.overrideInForce", {
                value: num(data.quality_in_force.effective, lang, 1),
                derived: data.quality_in_force.derived === null ? "—" : num(data.quality_in_force.derived, lang, 1),
                reason: data.quality_in_force.override_reason,
              })
            : t("suppliers.performance.measuredInForce", {
                value: num(data.quality_in_force.effective, lang, 1),
              })}
        </p>
        {canWrite ? (
          <div className="mt-2 space-y-1.5">
            <div className="flex flex-wrap items-center gap-1.5">
              <input
                aria-label={t("suppliers.performance.overrideValue")}
                className="input w-20"
                inputMode="decimal"
                placeholder={t("suppliers.performance.overrideValue")}
                value={overrideValue}
                onChange={(event) => setOverrideValue(event.target.value)}
              />
              <input
                aria-label={t("suppliers.performance.overrideReason")}
                className="input flex-1"
                placeholder={t("suppliers.performance.overrideReason")}
                value={overrideReason}
                onChange={(event) => setOverrideReason(event.target.value)}
              />
              <button
                type="button"
                className="btn btn-secondary"
                disabled={override.isPending || !overrideValue || overrideReason.trim().length < 8}
                onClick={() => override.mutate()}
              >
                <ShieldAlert className="size-3" aria-hidden /> {t("suppliers.performance.override")}
              </button>
              {data.quality_in_force.override !== null ? (
                <button
                  type="button"
                  className="btn btn-ghost"
                  disabled={clearOverride.isPending}
                  onClick={() => clearOverride.mutate()}
                >
                  <Undo2 className="size-3" aria-hidden /> {t("suppliers.performance.clearOverride")}
                </button>
              ) : null}
            </div>
          </div>
        ) : null}
      </section>

      <section className="rounded border border-line px-2 py-1.5">
        <p className="label">{t("suppliers.performance.review")}</p>
        {canWrite ? (
          <div className="space-y-1.5">
            <div className="flex flex-wrap items-center gap-1.5">
              <select
                aria-label={t("suppliers.performance.decision")}
                className="input w-36"
                value={decision}
                onChange={(event) => setDecision(event.target.value)}
              >
                {DECISIONS.map((option) => (
                  <option key={option} value={option}>
                    {t(`suppliers.performance.decisions.${option}`)}
                  </option>
                ))}
              </select>
              <input
                aria-label={t("common.notes")}
                className="input flex-1"
                placeholder={t("common.notes")}
                value={notes}
                onChange={(event) => setNotes(event.target.value)}
              />
              <button
                type="button"
                className="btn btn-primary"
                disabled={review.isPending}
                onClick={() => review.mutate()}
              >
                <ClipboardCheck className="size-3" aria-hidden /> {t("suppliers.performance.recordReview")}
              </button>
            </div>
          </div>
        ) : null}
        {reviews.length > 0 ? (
          <ul className="mt-2 space-y-1">
            {reviews.map((row) => (
              <li key={row.id} className="flex items-center justify-between text-2xs text-ink-muted">
                <span>
                  {date(row.period.start, lang)} – {date(row.period.end, lang)}
                </span>
                <span>
                  {t(`suppliers.performance.decisions.${row.decision}`)} ·{" "}
                  {row.score === null ? "—" : num(row.score, lang, 1)}
                </span>
              </li>
            ))}
          </ul>
        ) : (
          <p className="mt-1 text-2xs text-ink-subtle">{t("suppliers.performance.noReviews")}</p>
        )}
      </section>
    </div>
  );
}
