import { BadgeCheck, Banknote, Download, RefreshCw, ShieldCheck, XCircle } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Badge, Spinner, StatusChip, cn, useToast } from "@/components/ui";
import { date, money, num } from "@/lib/format";
import type { AppLang } from "@/i18n";
import type { MatchResult, SupplierInvoice } from "@/lib/types";
import { downloadOrReport } from "./shared";

export function InvoiceRow({
  invoice,
  lang,
  canApprove,
  canPay,
  onApprove,
  onPay,
  onRematch,
  busy,
  payable,
}: {
  invoice: SupplierInvoice;
  lang: AppLang;
  canApprove: boolean;
  canPay: boolean;
  onApprove: () => void;
  onPay: () => void;
  onRematch: () => void;
  busy: boolean;
  payable: boolean;
}) {
  const { t } = useTranslation();
  const toast = useToast();
  const match = invoice.match_result as Partial<MatchResult>;
  const suggestion = invoice.payment_suggestion;
  const tone = match.status === "matched" ? "ok" : match.status === "mismatch" ? "danger" : "warn";
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <p className="text-[0.8125rem] font-semibold text-ink">{invoice.number}</p>
          <p className="text-2xs text-ink-subtle">
            {money(invoice.total, invoice.currency, lang)} · {t("purchaseOrders.invoices.due")}:{" "}
            {invoice.due_date ? date(invoice.due_date, lang) : t("common.none")}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Badge tone={tone}>{match.status ? t(`purchaseOrders.invoices.${match.status === "matched" ? "matched" : match.status === "mismatch" ? "mismatch" : "incomplete"}`) : "—"}</Badge>
          <StatusChip status={invoice.status} />
          <button
            type="button"
            className="btn-ghost btn-sm"
            title={t("purchaseOrders.documents.invoice")}
            aria-label={`${t("purchaseOrders.documents.invoice")} · ${invoice.number}`}
            onClick={() => downloadOrReport(`/api/v1/invoices/${invoice.id}/document`,
                                            `${invoice.number}.pdf`, toast.push)}
          >
            <Download className="size-3.5" aria-hidden />
          </button>
          <button type="button" className="btn-ghost btn-sm" onClick={onRematch} disabled={busy} title={t("purchaseOrders.actions.rematch")}>
            {busy ? <Spinner /> : <RefreshCw className="size-3.5" aria-hidden />}
          </button>
          {canApprove && payable ? (
            <button type="button" className="btn-secondary btn-sm" onClick={onApprove}>
              <ShieldCheck className="size-3.5" aria-hidden />
              {t("purchaseOrders.actions.approveInvoice")}
            </button>
          ) : null}
          {canPay && ["approved", "partially_paid"].includes(invoice.status) ? (
            <button type="button" className="btn-primary btn-sm" onClick={onPay}>
              <Banknote className="size-3.5" aria-hidden />
              {t("purchaseOrders.actions.pay")}
            </button>
          ) : null}
        </div>
      </div>

      {match.lines && match.lines.length > 0 ? (
        <div className="overflow-x-auto rounded-md border border-line/70">
          <table className="table-dense">
            <thead>
              <tr>
                <th>{t("purchaseOrders.match.line")}</th>
                <th className="text-end">{t("purchaseOrders.match.received")}</th>
                <th className="text-end">{t("purchaseOrders.match.invoiced")}</th>
                <th className="text-end">{t("purchaseOrders.match.available")}</th>
                <th className="text-end">{t("purchaseOrders.match.variance")}</th>
                <th>{t("purchaseOrders.match.state.ok")}</th>
              </tr>
            </thead>
            <tbody>
              {match.lines.map((line) => (
                <tr key={line.line_no}>
                  <td className="max-w-[16rem] truncate text-2xs text-ink-muted">#{line.line_no} {line.description}</td>
                  <td className="tabular text-end text-2xs">{num(line.received_qty, lang, 2)}</td>
                  <td className="tabular text-end text-2xs">{num(line.invoiced_qty, lang, 2)}</td>
                  <td className="tabular text-end text-2xs">{line.available_qty ? num(line.available_qty, lang, 2) : "—"}</td>
                  <td
                    className={cn(
                      "tabular text-end text-2xs",
                      line.price_variance_pct && Math.abs(line.price_variance_pct) > 0.5
                        ? "text-[color:var(--danger-ink)]"
                        : "text-ink-muted",
                    )}
                  >
                    {line.price_variance_pct === undefined ? "—" : `${line.price_variance_pct.toFixed(2)}%`}
                  </td>
                  <td>
                    {line.status === "ok" ? (
                      <BadgeCheck className="size-4 text-[color:var(--ok-ink)]" aria-label={t("purchaseOrders.match.state.ok")} />
                    ) : (
                      <XCircle className="size-4 text-[color:var(--danger-ink)]" aria-label={t("purchaseOrders.match.state.mismatch")} />
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}

      {match.issues && match.issues.length > 0 ? (
        <div className="rounded-md border border-[color:var(--danger)]/30 bg-[color:var(--danger)]/10 px-3 py-2">
          <p className="text-2xs font-semibold text-[color:var(--danger-ink)]">{t("purchaseOrders.invoices.mismatchTitle")}</p>
          <ul className="mt-1 space-y-0.5">
            {match.issues.map((issue, index) => (
              <li key={`${issue.code}-${index}`} className="text-2xs text-ink-muted">
                {lang === "ar" ? issue.message_ar : issue.message}
                {issue.line_no ? ` (#${issue.line_no})` : ""}
              </li>
            ))}
          </ul>
        </div>
      ) : match.status === "matched" ? (
        <p className="text-2xs text-[color:var(--ok-ink)]">{t("purchaseOrders.invoices.noIssues")}</p>
      ) : null}

      {suggestion?.method ? (
        <p className="text-2xs text-ink-subtle">
          {t("purchaseOrders.payment.title")}: {lang === "ar" ? suggestion.method_label_ar : suggestion.method_label_en} ·{" "}
          {suggestion.terms} · {money(suggestion.amount_due ?? "0", invoice.currency, lang)}
        </p>
      ) : null}
    </div>
  );
}
