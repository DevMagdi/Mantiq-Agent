import { ClipboardCheck, Download, Truck } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Card, CardHeader, EmptyState, StatusChip, useToast } from "@/components/ui";
import { dateTime, num } from "@/lib/format";
import type { AppLang } from "@/i18n";
import type { GoodsReceipt, PurchaseOrderDetail } from "@/lib/types";
import { downloadOrReport } from "./shared";

/** Goods receipts recorded against the order, with their document and confirmation. */
export function ReceiptsCard({
  po,
  canConfirm,
  onConfirm,
}: {
  po: PurchaseOrderDetail;
  canConfirm: boolean;
  onConfirm: (receipt: GoodsReceipt) => void;
}) {
  const { t, i18n } = useTranslation();
  const lang = (i18n.language === "ar" ? "ar" : "en") as AppLang;
  const toast = useToast();
  return (
      <Card>
        <CardHeader
          title={t("purchaseOrders.receipts.title")}
          subtitle={t("purchaseOrders.receipts.subtitle")}
          action={<span className="text-2xs text-ink-subtle">{t("purchaseOrders.receipts.confirmationNote")}</span>}
        />
        {po.receipts.length === 0 ? (
          <EmptyState title={t("purchaseOrders.receipts.empty")} icon={<Truck className="size-5" />} />
        ) : (
          <ul className="divide-y divide-line/70">
            {po.receipts.map((receipt) => (
              <li key={receipt.id} className="px-4 py-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <p className="text-[0.8125rem] font-semibold text-ink">{receipt.code}</p>
                    <p className="text-2xs text-ink-subtle">
                      {[receipt.warehouse, receipt.carrier, receipt.delivery_note_ref].filter(Boolean).join(" · ")}
                    </p>
                  </div>
                  <div className="flex items-center gap-2">
                    <StatusChip status={receipt.status} />
                    <span className="text-2xs text-ink-muted">{dateTime(receipt.received_at, lang)}</span>
                    <button
                      type="button"
                      className="btn-ghost btn-sm"
                      title={t("purchaseOrders.documents.receipt")}
                      aria-label={`${t("purchaseOrders.documents.receipt")} · ${receipt.code}`}
                      onClick={() => downloadOrReport(`/api/v1/receipts/${receipt.id}/document`,
                                                      `${receipt.code}.pdf`, toast.push)}
                    >
                      <Download className="size-3.5" aria-hidden />
                    </button>
                    {receipt.status === "received" && canConfirm ? (
                      <button type="button" className="btn-primary btn-sm" onClick={() => onConfirm(receipt)}>
                        <ClipboardCheck className="size-3.5" aria-hidden />
                        {t("purchaseOrders.actions.confirm")}
                      </button>
                    ) : null}
                  </div>
                </div>
                <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-2xs text-ink-muted">
                  {receipt.lines.map((line) => (
                    <span key={line.line_no} className="tabular">
                      #{line.line_no} · {num(line.accepted_qty, lang, 2)} / {num(line.ordered_qty, lang, 2)}{" "}
                      {line.uom}
                    </span>
                  ))}
                </div>
                {receipt.confirmation_comment ? (
                  <p className="mt-2 rounded-md border border-line/70 bg-surface-raised/40 px-2 py-1 text-2xs text-ink-muted">
                    {receipt.confirmation_comment}
                  </p>
                ) : null}
              </li>
            ))}
          </ul>
        )}
      </Card>
  );
}
