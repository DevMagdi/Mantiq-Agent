import { CheckCircle2, FileText, PackageCheck, Ship } from "lucide-react";
import { useTranslation } from "react-i18next";
import { PageHeading } from "@/components/Shell";
import { Spinner, StatusChip } from "@/components/ui";
import { money } from "@/lib/format";
import type { AppLang } from "@/i18n";
import type { PurchaseOrderDetail } from "@/lib/types";

/** Order heading and the action bar: every button on this order starts here. */
export function OrderHeader({
  po,
  canUpdate,
  canReceipt,
  canInvoice,
  canExport,
  shipPending,
  closePending,
  onShip,
  onReceive,
  onInvoice,
  onClose,
  download,
}: {
  po: PurchaseOrderDetail;
  canUpdate: boolean;
  canReceipt: boolean;
  canInvoice: boolean;
  canExport: boolean;
  shipPending: boolean;
  closePending: boolean;
  onShip: () => void;
  onReceive: () => void;
  onInvoice: () => void;
  onClose: () => void;
  download: (path: string, filename: string) => void;
}) {
  const { t, i18n } = useTranslation();
  const lang = (i18n.language === "ar" ? "ar" : "en") as AppLang;
  return (
  <PageHeading
    eyebrow={po.rfq ? `${po.rfq.code} · ${po.rfq.title}` : undefined}
    title={po.code}
    subtitle={`${lang === "ar" && po.supplier?.name_ar ? po.supplier.name_ar : po.supplier?.name ?? ""} · ${money(
      po.amount,
      po.currency,
      lang,
    )}`}
    actions={
      <div className="flex flex-wrap items-center gap-2">
        <StatusChip status={po.status} label={lang === "ar" ? po.status_label_ar : po.status_label} />
        {/* A purchase order that has reached a supplier cannot be un-issued, so the screen says so
            instead of leaving people to look for a cancel button that does not exist. */}
        <span className="text-xs text-ink-muted">{t("purchaseOrders.finalNote")}</span>
        {canUpdate && po.status === "issued" ? (
          <button type="button" className="btn-secondary btn-sm" onClick={() => onShip()} disabled={shipPending}>
            {shipPending ? <Spinner /> : <Ship className="size-3.5" aria-hidden />}
            {t("purchaseOrders.actions.ship")}
          </button>
        ) : null}
        {canReceipt && po.status !== "closed" ? (
          <button type="button" className="btn-secondary btn-sm" onClick={() => onReceive()}>
            <PackageCheck className="size-3.5" aria-hidden />
            {t("purchaseOrders.actions.receive")}
          </button>
        ) : null}
        {canInvoice && po.status !== "closed" ? (
          <button type="button" className="btn-secondary btn-sm" onClick={() => onInvoice()}>
            <FileText className="size-3.5" aria-hidden />
            {t("purchaseOrders.actions.invoice")}
          </button>
        ) : null}
        {canUpdate && po.can_close ? (
          <button type="button" className="btn-primary btn-sm" onClick={() => onClose()} disabled={closePending}>
            {closePending ? <Spinner /> : <CheckCircle2 className="size-3.5" aria-hidden />}
            {t("purchaseOrders.actions.close")}
          </button>
        ) : null}
        {canExport ? (
          <>
            <button type="button" className="btn-ghost btn-sm"
                    onClick={() => void download(`/api/v1/purchase-orders/${po.id}/pdf`, `${po.code}.pdf`)}>
              {t("purchaseOrders.actions.pdf")}
            </button>
            <button type="button" className="btn-ghost btn-sm"
                    onClick={() => void download(`/api/v1/purchase-orders/${po.id}/excel`, `${po.code}.xlsx`)}>
              {t("purchaseOrders.actions.excel")}
            </button>
          </>
        ) : null}
      </div>
    }
  />
  );
}
