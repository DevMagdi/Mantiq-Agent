import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { useParams } from "react-router-dom";
import { Badge, Card, CardHeader, ConfirmDialog, ErrorState, LoadingBlock, useToast } from "@/components/ui";
import { AuditPackageCard } from "@/components/AuditPackageCard";
import { P2PRail } from "@/components/P2PRail";
import { PostingsCard } from "@/components/PostingsCard";
import { api, errorMessage } from "@/lib/api";
import { dateTime, money } from "@/lib/format";
import { useAuth } from "@/lib/session";
import { PERM } from "@/lib/permissions";
import type { AppLang } from "@/i18n";
import type { GoodsReceipt, Lifecycle, PurchaseOrderDetail, SupplierInvoice } from "@/lib/types";
import { ApproveDrawer } from "./purchase-order/ApproveDrawer";
import { ConfirmDrawer } from "./purchase-order/ConfirmDrawer";
import { InvoiceDrawer } from "./purchase-order/InvoiceDrawer";
import { InvoicesCard } from "./purchase-order/InvoicesCard";
import { LifecycleStepper } from "./purchase-order/LifecycleStepper";
import { OrderHeader } from "./purchase-order/OrderHeader";
import { OrderLinesCard } from "./purchase-order/OrderLinesCard";
import { OrderTimelineCard } from "./purchase-order/OrderTimelineCard";
import { PaymentDrawer } from "./purchase-order/PaymentDrawer";
import { ReceiptDrawer } from "./purchase-order/ReceiptDrawer";
import { ReceiptsCard } from "./purchase-order/ReceiptsCard";
import { SupplierBalanceCard } from "./purchase-order/SupplierBalanceCard";
import { downloadOrReport, stepIndex } from "./purchase-order/shared";

/** One purchase order: its lines, what arrived, what was invoiced, and the actions that move it on. */
export default function PurchaseOrderDetailPage() {
  const { id = "" } = useParams();
  const { t, i18n } = useTranslation();
  const lang = (i18n.language === "ar" ? "ar" : "en") as AppLang;
  const { can } = useAuth();
  const toast = useToast();
  const queryClient = useQueryClient();

  const [receiptOpen, setReceiptOpen] = useState(false);
  const [confirmTarget, setConfirmTarget] = useState<GoodsReceipt | null>(null);
  const [invoiceOpen, setInvoiceOpen] = useState(false);
  const [approveTarget, setApproveTarget] = useState<SupplierInvoice | null>(null);
  const [payTarget, setPayTarget] = useState<SupplierInvoice | null>(null);
  const [closeOpen, setCloseOpen] = useState(false);
  const [shipOpen, setShipOpen] = useState(false);
  const [cancelOpen, setCancelOpen] = useState(false);
  const [cancelReason, setCancelReason] = useState("");
  const [carrier, setCarrier] = useState("");

  const query = useQuery({
    queryKey: ["purchase-order", id],
    queryFn: () => api.get<PurchaseOrderDetail>(`/api/v1/purchase-orders/${id}`),
    enabled: Boolean(id),
  });

  // The lifecycle rail is part of the accounting module (its last two stages are "ready for audit"
  // and "posted to accounts"), so it is only fetched when the deployment serves that module. With
  // ACCOUNTING_ENABLED=false the route is a 404 and the page falls back to the plain delivery stepper.
  const accounting = can(PERM.accountingRead);
  const lifecycleQuery = useQuery({
    queryKey: ["lifecycle", id],
    queryFn: () => api.get<Lifecycle>(`/api/v1/purchase-orders/${id}/lifecycle`),
    enabled: Boolean(id) && accounting,
  });

  const invalidate = async () => {
    await queryClient.invalidateQueries({ queryKey: ["purchase-order", id] });
    await queryClient.invalidateQueries({ queryKey: ["lifecycle", id] });
    await queryClient.invalidateQueries({ queryKey: ["po-accounting", id] });
    await queryClient.invalidateQueries({ queryKey: ["audit-package", id] });
    await queryClient.invalidateQueries({ queryKey: ["purchase-orders"] });
    await queryClient.invalidateQueries({ queryKey: ["supplier-balances"] });
  };

  const download = (path: string, filename: string) => downloadOrReport(path, filename, toast.push);

  const ship = useMutation({
    // The carrier used to be sent as an empty string on every shipment, so the record of who moved
    // the goods was always blank. It is asked for now, and stays optional because a collection can
    // be arranged after dispatch.
    mutationFn: () => api.post(`/api/v1/purchase-orders/${id}/ship?carrier=${encodeURIComponent(carrier.trim())}`),
    onSuccess: async () => {
      setCarrier("");
      toast.push(t("purchaseOrders.toast.shipped"), "ok");
      await invalidate();
    },
    onError: (error) => toast.push(errorMessage(error), "danger"),
  });

  const close = useMutation({
    mutationFn: () => api.post(`/api/v1/purchase-orders/${id}/close`),
    onSuccess: async () => {
      toast.push(t("purchaseOrders.toast.closed"), "ok");
      await invalidate();
    },
    onError: (error) => toast.push(errorMessage(error), "danger"),
  });

  const cancel = useMutation({
    mutationFn: () => api.post(`/api/v1/purchase-orders/${id}/cancel`, { reason: cancelReason.trim() }),
    onSuccess: async () => {
      setCancelOpen(false);
      setCancelReason("");
      toast.push(t("purchaseOrders.toast.cancelled"), "ok");
      await invalidate();
    },
    onError: (error) => toast.push(errorMessage(error), "danger"),
  });

  const rematch = useMutation({
    mutationFn: (invoiceId: string) => api.post(`/api/v1/invoices/${invoiceId}/match`),
    onSuccess: async () => {
      await invalidate();
    },
    onError: (error) => toast.push(errorMessage(error), "danger"),
  });

  if (query.isLoading) return <LoadingBlock rows={8} />;
  if (query.error || !query.data) {
    return <ErrorState message={errorMessage(query.error)} onRetry={() => void query.refetch()} />;
  }

  const po = query.data;
  const cancelled = po.status === "cancelled";
  const obligations = po.cancellation_obligations;
  const activeStep = stepIndex(po.status);
  const payableInvoices = po.invoices.filter((row) => ["matched", "mismatched"].includes(row.status));

  return (
    <div className="space-y-5">
      <OrderHeader
        po={po}
        canUpdate={can(PERM.poUpdate)}
        canShip={can(PERM.shipmentUpdate)}
        canReceipt={can(PERM.receiptCreate)}
        canInvoice={can(PERM.invoiceCreate)}
        canExport={can(PERM.poExport)}
        canCancel={can(PERM.poCancel)}
        shipPending={ship.isPending}
        closePending={close.isPending}
        cancelPending={cancel.isPending}
        onShip={() => setShipOpen(true)}
        onReceive={() => setReceiptOpen(true)}
        onInvoice={() => setInvoiceOpen(true)}
        onClose={() => setCloseOpen(true)}
        onCancel={() => setCancelOpen(true)}
        download={download}
      />

      {lifecycleQuery.data ? (
        <Card className="overflow-hidden">
          <CardHeader
            title={t("accounting.rail.title")}
            subtitle={t("accounting.rail.subtitle")}
            action={
              <Badge tone="gold">
                {lang === "ar" ? lifecycleQuery.data.current_label_ar : lifecycleQuery.data.current_label_en}
              </Badge>
            }
          />
          <P2PRail lifecycle={lifecycleQuery.data} />
        </Card>
      ) : cancelled ? null : (
        /* A cancelled order has no delivery progress to show: the cancellation panel below says what
           happened and what is outstanding, instead of a stepper frozen at whichever stage it reached. */
        <LifecycleStepper po={po} activeStep={activeStep} />
      )}

      <div className="grid gap-4 xl:grid-cols-3">
        <div className="space-y-4 xl:col-span-2">
          <OrderLinesCard po={po} />
          <ReceiptsCard po={po} canConfirm={can(PERM.receiptConfirm)} onConfirm={setConfirmTarget} />
          <InvoicesCard
            po={po}
            canApprove={can(PERM.invoiceApprove) && !cancelled}
            canPay={can(PERM.paymentRecord) && !cancelled}
            onApprove={setApproveTarget}
            onPay={setPayTarget}
            onRematch={(invoiceId) => rematch.mutate(invoiceId)}
            rematchPendingId={rematch.isPending ? rematch.variables : undefined}
            payableIds={payableInvoices.map((row) => row.id)}
          />
        </div>

        <div className="space-y-4">
          {accounting && po.supplier_balance ? <SupplierBalanceCard po={po} /> : null}

          {accounting ? <PostingsCard po={po} onChanged={invalidate} /> : null}

          {accounting ? <AuditPackageCard poId={po.id} onChanged={invalidate} /> : null}

          <OrderTimelineCard po={po} />
        </div>
      </div>

      {cancelled ? (
        <Card className="overflow-hidden">
          <CardHeader
            title={t("purchaseOrders.cancelled.title")}
            subtitle={`${t("purchaseOrders.cancelled.by")} ${po.cancellation?.cancelled_by_label || po.cancelled_by || ""} · ${dateTime(
              po.cancelled_at ?? po.cancellation?.cancelled_at ?? null,
              lang,
            )}`}
            action={<Badge tone="danger">{t("purchaseOrders.statuses.cancelled")}</Badge>}
          />
          <div className="space-y-3 px-4 pb-4">
            <p className="text-sm text-ink">
              {t("purchaseOrders.cancelled.reason")}: <span className="font-semibold">{po.cancel_reason || "-"}</span>
            </p>
            <p className="text-2xs text-ink-muted">
              {t("purchaseOrders.cancelled.fromStatus")}:{" "}
              {t(`purchaseOrders.statuses.${po.cancelled_from_status || "issued"}`, {
                defaultValue: po.cancelled_from_status || "issued",
              })}
            </p>
            {/* The route, in words: goods that arrived and paper that was issued are settled by a
                return or a credit, never by pretending the order never happened. */}
            <p className="text-sm text-ink">
              {t("purchaseOrders.cancelled.released")}:{" "}
              <span className="tabular font-semibold">
                {money(
                  String(po.cancellation?.budget?.released ?? "0"),
                  String(po.cancellation?.budget?.currency ?? po.currency),
                  lang,
                )}
              </span>
            </p>
            <p className="rounded-md border border-line bg-surface-raised/60 px-3 py-2 text-sm text-ink">
              {obligations?.route === "return_goods_and_credit_invoice"
                ? t("purchaseOrders.cancelled.routeBoth")
                : obligations?.route === "return_goods"
                  ? t("purchaseOrders.cancelled.routeReturn")
                  : obligations?.route === "credit_invoice"
                    ? t("purchaseOrders.cancelled.routeCredit")
                    : t("purchaseOrders.cancelled.routeNothing")}
            </p>
            {obligations && obligations.goods_returns.length > 0 ? (
              <div>
                <p className="text-2xs font-semibold uppercase tracking-wide text-ink-muted">
                  {t("purchaseOrders.cancelled.goods")}
                </p>
                <ul className="mt-1 space-y-1">
                  {obligations.goods_returns.map((row) => (
                    <li key={row.receipt_id} className="flex items-center justify-between gap-2 text-2xs">
                      <span className="text-ink">
                        {t("purchaseOrders.cancelled.receipt")} {row.code}
                      </span>
                      <span className="tabular text-ink-muted">
                        {t("purchaseOrders.cancelled.value")} {money(row.value, row.currency, lang)}
                      </span>
                    </li>
                  ))}
                </ul>
              </div>
            ) : null}
            {obligations && obligations.invoice_credits.length > 0 ? (
              <div>
                <p className="text-2xs font-semibold uppercase tracking-wide text-ink-muted">
                  {t("purchaseOrders.cancelled.credits")}
                </p>
                <ul className="mt-1 space-y-1">
                  {obligations.invoice_credits.map((row) => (
                    <li key={row.invoice_id} className="text-2xs">
                      <span className="flex items-center justify-between gap-2">
                        <span className="text-ink">
                          {t("purchaseOrders.cancelled.invoice")} {row.number}
                        </span>
                        <span className="tabular text-ink-muted">
                          {t("purchaseOrders.cancelled.openCredit")} {money(row.open_credit, row.currency, lang)}
                        </span>
                      </span>
                      {row.refund ? (
                        <span className="block text-[color:var(--warn-ink)]">
                          {t("purchaseOrders.cancelled.refundNote")}
                        </span>
                      ) : null}
                    </li>
                  ))}
                </ul>
              </div>
            ) : null}
          </div>
        </Card>
      ) : null}

      <ConfirmDialog
        open={cancelOpen}
        onClose={() => setCancelOpen(false)}
        onConfirm={() => {
          setCancelOpen(false);
          cancel.mutate();
        }}
        title={t("purchaseOrders.cancelTitle")}
        body={t("purchaseOrders.cancelBody")}
        confirmLabel={t("purchaseOrders.cancelConfirm")}
        cancelLabel={t("common.cancel")}
        confirmDisabled={!cancelReason.trim() || !obligations}
      >
        <div className="space-y-3">
          <p className="rounded-md border border-line bg-surface-raised/60 px-3 py-2 text-sm text-ink">
            {po.code} · {po.supplier?.name ?? ""} · {money(po.amount, po.currency, lang)} ·{" "}
            {lang === "ar" ? po.status_label_ar : po.status_label}
          </p>
          {/* What cancelling does, in figures, before anyone confirms: what comes back, what stays
              spent, and the returns and credits the cancellation will create. */}
          <div className="rounded-md border border-line px-3 py-2">
            <p className="text-2xs font-semibold uppercase tracking-wide text-ink-muted">
              {t("purchaseOrders.cancelWhatHappens")}
            </p>
            <ul className="mt-1 space-y-1 text-2xs text-ink">
              <li>
                {t("purchaseOrders.cancelRelease")}:{" "}
                <span className="tabular">
                  {money(
                    obligations?.open_commitment ?? "0",
                    obligations?.open_commitment_currency ?? po.currency,
                    lang,
                  )}
                </span>
              </li>
              {Number(obligations?.goods_return_value ?? 0) > 0 ? (
                <li>
                  {t("purchaseOrders.cancelKeeps")}:{" "}
                  <span className="tabular">{money(obligations?.goods_return_value ?? "0", po.currency, lang)}</span>
                </li>
              ) : null}
              {obligations?.goods_returns.length ? (
                <li>
                  {t("purchaseOrders.cancelGoodsReturn")}: {obligations.goods_returns.map((row) => row.code).join(", ")}
                </li>
              ) : null}
              {obligations?.invoice_credits.length ? (
                <li>
                  {t("purchaseOrders.cancelInvoiceCredit")}:{" "}
                  {obligations.invoice_credits
                    .map((row) => `${row.number} (${money(row.open_credit, row.currency, lang)})`)
                    .join(", ")}
                </li>
              ) : null}
              {obligations && obligations.budgeted === false ? (
                <li className="text-ink-subtle">{t("purchaseOrders.cancelNotBudgeted")}</li>
              ) : null}
              {obligations?.nothing_to_unwind ? <li>{t("purchaseOrders.cancelNothing")}</li> : null}
            </ul>
          </div>
          <label className="block">
            <span className="label">{t("purchaseOrders.cancelReason")}</span>
            <textarea
              className="input min-h-20"
              value={cancelReason}
              onChange={(event) => setCancelReason(event.target.value)}
            />
            <span className="mt-1 block text-2xs text-ink-subtle">{t("purchaseOrders.cancelReasonHint")}</span>
          </label>
        </div>
      </ConfirmDialog>

      <ConfirmDialog
        open={shipOpen}
        onClose={() => setShipOpen(false)}
        onConfirm={() => {
          setShipOpen(false);
          ship.mutate();
        }}
        title={t("purchaseOrders.shipConfirmTitle")}
        body={t("purchaseOrders.shipConfirmBody")}
        confirmLabel={t("purchaseOrders.actions.ship")}
        cancelLabel={t("common.cancel")}
        tone="primary"
      >
        <label className="block">
          <span className="label">{t("purchaseOrders.receipts.carrier")}</span>
          <input className="input" value={carrier} onChange={(event) => setCarrier(event.target.value)} />
        </label>
      </ConfirmDialog>

      <ConfirmDialog
        open={closeOpen}
        onClose={() => setCloseOpen(false)}
        onConfirm={() => {
          setCloseOpen(false);
          close.mutate();
        }}
        title={t("purchaseOrders.closeConfirmTitle")}
        body={t("purchaseOrders.closeConfirmBody")}
        confirmLabel={t("purchaseOrders.closeConfirmAction")}
        cancelLabel={t("common.cancel")}
      >
        <p className="rounded-md border border-line bg-surface-raised/60 px-3 py-2 text-sm text-ink">
          {po.code} · {po.supplier?.name ?? ""} · {money(po.amount, po.currency, lang)}
        </p>
      </ConfirmDialog>
      <ReceiptDrawer
        open={receiptOpen}
        onClose={() => setReceiptOpen(false)}
        po={po}
        onDone={async () => {
          setReceiptOpen(false);
          toast.push(t("purchaseOrders.toast.received"), "ok");
          await invalidate();
        }}
      />
      <ConfirmDrawer
        receipt={confirmTarget}
        onClose={() => setConfirmTarget(null)}
        onDone={async (message) => {
          setConfirmTarget(null);
          toast.push(message, "ok");
          await invalidate();
        }}
      />
      <InvoiceDrawer
        open={invoiceOpen}
        onClose={() => setInvoiceOpen(false)}
        po={po}
        onDone={async () => {
          setInvoiceOpen(false);
          toast.push(t("purchaseOrders.toast.invoiced"), "ok");
          await invalidate();
        }}
      />
      <ApproveDrawer
        invoice={approveTarget}
        onClose={() => setApproveTarget(null)}
        onDone={async () => {
          setApproveTarget(null);
          toast.push(t("purchaseOrders.toast.approved"), "ok");
          await invalidate();
        }}
      />
      <PaymentDrawer
        invoice={payTarget}
        onClose={() => setPayTarget(null)}
        onDone={async () => {
          setPayTarget(null);
          toast.push(t("purchaseOrders.toast.paid"), "ok");
          await invalidate();
        }}
      />
    </div>
  );
}
