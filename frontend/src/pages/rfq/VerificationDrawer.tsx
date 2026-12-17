import { useQuery } from "@tanstack/react-query";
import { CheckCircle2 } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Drawer, EmptyState, LoadingBlock, Spinner, StatusChip, cn, useToast } from "@/components/ui";
import { api, errorMessage } from "@/lib/api";
import { percent } from "@/lib/format";
import type { ExtractedField, Extraction } from "@/lib/types";

export function VerificationDrawer({ extraction, onClose, onSaved }: { extraction: Extraction | null; onClose: () => void; onSaved: () => Promise<void> }) {
  const { t } = useTranslation();
  const toast = useToast();
  const detail = useQuery({
    queryKey: ["extraction", extraction?.id],
    queryFn: () => api.get<Extraction>(`/api/v1/extractions/${extraction?.id}`),
    enabled: Boolean(extraction?.id),
  });
  const [edits, setEdits] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);

  // A reply that named more than one currency carries a `currency_candidates` field. When it does,
  // the price row offers the choice, so the human sets the number and the currency in one click.
  const currencyCandidates = (detail.data?.fields ?? [])
    .find((field) => field.name === "currency_candidates")
    ?.value.split(",")
    .filter(Boolean) ?? [];
  // No preselection: the parser's guess is the thing that was ambiguous, so the human picks.
  const [currency, setCurrency] = useState<string>("");
  const currencyRequired = currencyCandidates.length > 1;
  const settledCurrency = (detail.data?.fields ?? []).find((field) => field.name === "currency")?.value;

  // Field labels arrive from the API in English (they are the extraction's own labels). The drawer
  // translates the known field names itself so the Arabic interface is not half English; an unknown
  // name still falls back to the server label rather than showing a raw key.
  const FIELD_KEYS: Record<string, string> = {
    unit_price: "unitPrice", quantity: "quantity", uom: "uom", moq: "moq",
    lead_time_days: "leadTime", validity_days: "validity", payment_terms: "paymentTerms",
    incoterm: "incoterm", delivery_terms: "deliveryTerms", notes: "notes",
    currency_candidates: "currencyCandidates",
  };
  // A canonical reading order: the price first, then the currency it is in, then the terms. The
  // server returns them in insertion order, which puts a corrected price at the bottom of the list.
  const FIELD_ORDER = ["unit_price", "currency", "quantity", "uom", "moq", "lead_time_days",
    "validity_days", "payment_terms", "incoterm", "delivery_terms", "notes"];
  const orderedFields = (fields: ExtractedField[]): ExtractedField[] =>
    [...fields].sort((left, right) => {
      const rank = (name: string) => {
        const index = FIELD_ORDER.indexOf(name);
        return index === -1 ? FIELD_ORDER.length : index;
      };
      return rank(left.name) - rank(right.name);
    });

  const fieldLabel = (field: ExtractedField): string => {
    if (field.name === "currency") return t("common.currency");
    const alternative = /^offer_(\d+)_(unit_price|lead_time_days)$/.exec(field.name);
    if (alternative) {
      const inner = alternative[2] === "unit_price" ? t("extraction.unitPrice") : t("extraction.leadTime");
      return t("extraction.alternativeOffer", { index: alternative[1], field: inner });
    }
    const rejected = /^rejected_(.+)$/.exec(field.name);
    if (rejected) {
      const rejectedName = rejected[1] ?? "";
      const innerKey = FIELD_KEYS[rejectedName];
      const inner = innerKey ? t(`extraction.${innerKey}`) : rejectedName;
      return t("extraction.rejected", { field: inner });
    }
    const key = FIELD_KEYS[field.name];
    return key ? t(`extraction.${key}`) : field.label;
  };

  const verifyField = async (field: ExtractedField) => {
    if (!extraction) return;
    setBusy(true);
    try {
      await api.post(`/api/v1/extractions/${extraction.id}/fields/${field.id}/verify`, {
        value: edits[field.id] ?? field.value,
        ...(currencyRequired && field.name === "unit_price" ? { currency } : {}),
      });
      toast.push(`${field.name} ✓`, "ok");
      await detail.refetch();
    } catch (error) {
      toast.push(errorMessage(error), "danger");
    } finally {
      setBusy(false);
    }
  };

  const verifyAll = async () => {
    if (!extraction) return;
    setBusy(true);
    try {
      await api.post(`/api/v1/extractions/${extraction.id}/verify`, {});
      await onSaved();
    } catch (error) {
      toast.push(errorMessage(error), "danger");
    } finally {
      setBusy(false);
    }
  };

  return (
    <Drawer
      open={Boolean(extraction)}
      onClose={onClose}
      title={t("agents.verification")}
      description={extraction?.supplier_name}
      footer={
        <div className="flex justify-end gap-2">
          <button type="button" className="btn-ghost" onClick={onClose}>
            {t("common.close")}
          </button>
          <button type="button" className="btn-primary" onClick={() => void verifyAll()} disabled={busy}>
            {busy ? <Spinner /> : <CheckCircle2 className="size-4" aria-hidden />}
            {t("agents.verify")}
          </button>
        </div>
      }
    >
      {detail.isLoading ? (
        <LoadingBlock rows={5} />
      ) : detail.data ? (
        <div className="space-y-3">
          <div className="flex items-center justify-between text-sm">
            <StatusChip status={detail.data.status} />
            <span className="tabular text-ink-muted">{percent(detail.data.confidence * 100)}</span>
          </div>
          {detail.data.issues.length > 0 ? (
            <ul className="rounded-md border border-[color:var(--warn)]/40 bg-[color:var(--warn)]/10 p-2 text-2xs text-[color:var(--warn-ink)]">
              {detail.data.issues.map((issue) => (
                <li key={issue}>{t(`issues.${issue}`, { defaultValue: issue })}</li>
              ))}
            </ul>
          ) : null}
          <table className="table-dense">
            <thead>
              <tr>
                <th>{t("common.details")}</th>
                <th>{t("common.price")}</th>
                <th>{t("requests.confidence")}</th>
                <th>{t("common.actions")}</th>
              </tr>
            </thead>
            <tbody>
              {orderedFields(detail.data.fields ?? []).map((field) => (
                <tr key={field.id} className={field.low_confidence ? "bg-[color:var(--warn)]/10" : undefined}>
                  <td className="text-xs text-ink-muted">
                    <p>{fieldLabel(field)}</p>
                    {field.source_span ? (
                      <p className="max-w-56 truncate font-mono text-2xs text-ink-subtle" title={field.source_span} dir="auto">
                        {field.source_span}
                      </p>
                    ) : null}
                  </td>
                  <td>
                    <div className="flex items-center gap-2">
                      <input
                        className="input py-1 text-sm"
                        value={edits[field.id] ?? field.value}
                        onChange={(event) => setEdits((current) => ({ ...current, [field.id]: event.target.value }))}
                        aria-label={fieldLabel(field)}
                      />
                      {field.name === "unit_price" && field.verified_at && settledCurrency ? (
                        // Once the buyer has confirmed, the currency is settled: a live select here
                        // would read as "still undecided".
                        <span className="rounded border border-line px-2 py-1 text-2xs text-ink-muted">
                          {settledCurrency}
                        </span>
                      ) : null}
                      {field.name === "unit_price" && currencyRequired && !field.verified_at ? (
                        <select
                          className="input py-1 text-sm"
                          value={currency}
                          onChange={(event) => setCurrency(event.target.value)}
                          aria-label={t("common.currency")}
                        >
                          <option value="">{t("common.none")}</option>
                          {currencyCandidates.map((code) => (
                            <option key={code} value={code}>{code}</option>
                          ))}
                        </select>
                      ) : null}
                    </div>
                  </td>
                  <td className="text-2xs tabular">
                    <span className={cn(field.low_confidence && "text-[color:var(--warn-ink)]")}>{percent(field.confidence * 100)}</span>
                    {field.verified_at ? <p className="text-[color:var(--ok-ink)]">{t("common.yes")}</p> : null}
                  </td>
                  <td>
                    <button
                      type="button"
                      className="btn-ghost text-2xs"
                      disabled={busy || (field.name === "unit_price" && currencyRequired && !currency)}
                      onClick={() => void verifyField(field)}
                    >
                      {t("agents.verify")}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {detail.data.raw_text ? (
            <details className="rounded-md border border-line p-2">
              <summary className="cursor-pointer text-xs text-ink-muted">{t("rfqs.messages")}</summary>
              <pre className="mt-2 max-h-48 overflow-auto whitespace-pre-wrap text-2xs text-ink" dir="auto">
                {detail.data.raw_text}
              </pre>
            </details>
          ) : null}
        </div>
      ) : (
        <EmptyState title={t("common.empty")} />
      )}
    </Drawer>
  );
}

/**
 * Export the comparison matrix as CSV. Buyers routinely need this offline for
 * tender committees; building it client-side keeps the export byte-identical to
 * what is on screen and needs no extra server round-trip.
 */
