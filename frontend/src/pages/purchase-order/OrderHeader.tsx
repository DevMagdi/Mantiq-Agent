import { Ban, CheckCircle2, FileText, PackageCheck, Ship } from "lucide-react";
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
  canShip,
  canReceipt,
  canInvoice,
  canExport,
  canCancel,
  shipPending,
  closePending,
  cancelPending,
  onShip,
  onReceive,
  onInvoice,
  onClose,
  onCancel,
  download,
}: {
  po: PurchaseOrderDetail;
  canUpdate: boolean;
  canShip: boolean;
  canReceipt: boolean;
  canInvoice: boolean;
  canExport: boolean;
  canCancel: boolean;
  shipPending: boolean;
  closePending: boolean;
  cancelPending: boolean;
  onShip: () => void;
  onReceive: () => void;
  onInvoice: () => void;
  onClose: () => void;
  onCancel: () => void;
  download: (path: string, filename: string) => void;
}) {
  const { t, i18n } = useTranslation();
  const lang = (i18n.language === "ar" ? "ar" : "en") as AppLang;
  const cancelled = po.status === "cancelled";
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
        {/* The order is cancellable, so the copy says how and by whom rather than claiming it is final.
            What cancelling costs is spelled out in the dialog, from the same figures the server
            derives, before anything is confirmed. */}
        <span className="text-xs text-ink-muted">
          {cancelled ? t("purchaseOrders.cancelNote") : t("purchaseOrders.finalNote")}
        </span>
        {/* Two flags on purpose, and neither replaces the other: `po.can_cancel` is the server's
            answer for *this order and this caller* (the award's authority, the limit, whether it is
            already cancelled), and `canCancel` is whether the caller holds `po:cancel` at all. The
            permission alone renders a button the API will refuse; the server flag alone renders it
            for a caller who was never given the site. */}
        {canCancel && po.can_cancel ? (
          <button
            type="button"
            className="btn-secondary btn-sm text-[color:var(--danger-ink)]"
            onClick={() => onCancel()}
            disabled={cancelPending}
          >
            {cancelPending ? <Spinner /> : <Ban className="size-3.5" aria-hidden />}
            {t("purchaseOrders.actions.cancel")}
          </button>
        ) : null}
        {/* The caller holds `po:cancel` and the server still refuses this order. Without the reason
            on screen that reads as the feature being missing rather than as a refusal, and one of the
            refusals tells the reader something only the server knows - that an administrator has to
            record which approval authorised the order before it can be cancelled. The sentence is
            the server's own, never rebuilt here. */}
        {canCancel && !po.can_cancel && !cancelled && po.cancel_blocked_reason ? (
          <span className="text-xs text-ink-muted" data-testid="cancel-blocked-reason">
            {po.cancel_blocked_reason}
          </span>
        ) : null}
        {!cancelled && canShip && po.status === "issued" ? (
          <button type="button" className="btn-secondary btn-sm" onClick={() => onShip()} disabled={shipPending}>
            {shipPending ? <Spinner /> : <Ship className="size-3.5" aria-hidden />}
            {t("purchaseOrders.actions.ship")}
          </button>
        ) : null}
        {!cancelled && canReceipt && po.status !== "closed" ? (
          <button type="button" className="btn-secondary btn-sm" onClick={() => onReceive()}>
            <PackageCheck className="size-3.5" aria-hidden />
            {t("purchaseOrders.actions.receive")}
          </button>
        ) : null}
        {!cancelled && canInvoice && po.status !== "closed" ? (
          <button type="button" className="btn-secondary btn-sm" onClick={() => onInvoice()}>
            <FileText className="size-3.5" aria-hidden />
            {t("purchaseOrders.actions.invoice")}
          </button>
        ) : null}
        {!cancelled && canUpdate && po.can_close ? (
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
