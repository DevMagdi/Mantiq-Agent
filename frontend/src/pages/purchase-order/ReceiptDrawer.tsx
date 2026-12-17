import { useMutation } from "@tanstack/react-query";
import { PackageCheck } from "lucide-react";
import { useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { Drawer, EmptyState, InlineError, Spinner, useToast } from "@/components/ui";
import { api, errorMessage } from "@/lib/api";
import { num } from "@/lib/format";
import type { AppLang } from "@/i18n";
import type { PurchaseOrderDetail } from "@/lib/types";

export function ReceiptDrawer({
  open,
  onClose,
  po,
  onDone,
}: {
  open: boolean;
  onClose: () => void;
  po: PurchaseOrderDetail;
  onDone: () => Promise<void>;
}) {
  const { t, i18n } = useTranslation();
  const lang = (i18n.language === "ar" ? "ar" : "en") as AppLang;
  const toast = useToast();
  const [draft, setDraft] = useState<Record<number, { received: string; accepted: string; rejected: string }>>({});
  const [meta, setMeta] = useState({ warehouse: "", carrier: "", delivery_note_ref: "", notes: "" });

  const outstanding = useMemo(
    () =>
      po.discrepancy.lines.filter((line) => Number(line.outstanding_qty) > 0),
    [po],
  );

  const value = (lineNo: number, key: "received" | "accepted" | "rejected") => {
    const row = draft[lineNo];
    if (row) return row[key];
    const line = outstanding.find((item) => item.line_no === lineNo);
    if (!line) return "0";
    return key === "rejected" ? "0" : line.outstanding_qty;
  };

  // The same rules the receiving service enforces (app/services/receiving.py), and no stricter:
  // a negative quantity, accepted + rejected above what arrived (QUANTITY_OVERFLOW), or accepted
  // above what the order still owes (OVER_RECEIPT). Deliberately NOT "accepted + rejected must
  // equal received": the service allows a short acceptance, and a form that refused it would be the
  // same defect in the other direction.
  const badLines = outstanding
    .filter((line) => {
      const received = Number(value(line.line_no, "received") || 0);
      const accepted = Number(value(line.line_no, "accepted") || 0);
      const rejected = Number(value(line.line_no, "rejected") || 0);
      const outstandingQty = Number(line.outstanding_qty);
      return (
        ![received, accepted, rejected].every(Number.isFinite) ||
        received < 0 ||
        accepted < 0 ||
        rejected < 0 ||
        accepted + rejected > received + 1e-6 ||
        accepted > outstandingQty + 1e-6
      );
    })
    .map((line) => line.line_no);

  const setValue = (lineNo: number, key: "received" | "accepted" | "rejected", next: string) => {
    const line = outstanding.find((item) => item.line_no === lineNo);
    const current = draft[lineNo] ?? {
      received: line?.outstanding_qty ?? "0",
      accepted: line?.outstanding_qty ?? "0",
      rejected: "0",
    };
    setDraft({ ...draft, [lineNo]: { ...current, [key]: next } });
  };

  const submit = useMutation({
    mutationFn: () =>
      api.post(`/api/v1/purchase-orders/${po.id}/receipts`, {
        lines: outstanding.map((line) => ({
          line_no: line.line_no,
          received_qty: value(line.line_no, "received"),
          accepted_qty: value(line.line_no, "accepted"),
          rejected_qty: value(line.line_no, "rejected"),
        })),
        ...meta,
      }),
    onSuccess: async () => {
      setDraft({});
      setMeta({ warehouse: "", carrier: "", delivery_note_ref: "", notes: "" });
      await onDone();
    },
    onError: (error) => toast.push(errorMessage(error), "danger"),
  });

  return (
    <Drawer
      open={open}
      onClose={onClose}
      title={t("purchaseOrders.receipt.title")}
      description={t("purchaseOrders.receipt.hint")}
      footer={
        <div className="flex justify-end gap-2">
          <button type="button" className="btn-ghost" onClick={onClose}>
            {t("common.cancel")}
          </button>
          <button
            type="button"
            className="btn-primary"
            onClick={() => submit.mutate()}
            disabled={submit.isPending || outstanding.length === 0 || badLines.length > 0}
          >
            {submit.isPending ? <Spinner /> : <PackageCheck className="size-4" aria-hidden />}
            {t("purchaseOrders.receipt.submit")}
          </button>
        </div>
      }
    >
      {outstanding.length === 0 ? (
        <EmptyState title={t("purchaseOrders.receipts.empty")} />
      ) : (
        <div className="space-y-4">
          <table className="table-dense">
            <thead>
              <tr>
                <th>{t("purchaseOrders.match.line")}</th>
                <th className="text-end">{t("purchaseOrders.receipt.receivedQty")}</th>
                <th className="text-end">{t("purchaseOrders.receipt.acceptedQty")}</th>
                <th className="text-end">{t("purchaseOrders.receipt.rejectedQty")}</th>
              </tr>
            </thead>
            <tbody>
              {outstanding.map((line) => (
                <tr key={line.line_no}>
                  <td className="max-w-[13rem]">
                    <span className="block truncate text-2xs text-ink">{line.description}</span>
                    <span className="text-3xs text-ink-subtle">
                      {t("purchaseOrders.match.available")}: {num(line.outstanding_qty, lang, 2)} {line.uom}
                    </span>
                  </td>
                  {(["received", "accepted", "rejected"] as const).map((key) => (
                    <td key={key} className="text-end">
                      <input
                        className="input w-24 text-end"
                        inputMode="decimal"
                        aria-label={`${line.description} ${key}`}
                        value={value(line.line_no, key)}
                        onChange={(event) => setValue(line.line_no, key, event.target.value)}
                      />
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>

          {badLines.length > 0 ? (
            <InlineError message={`${t("purchaseOrders.receipt.invalidQuantities")} (#${badLines.join(", #")})`} />
          ) : null}

          <div className="grid gap-3 sm:grid-cols-2">
            <label className="block">
              <span className="label">{t("purchaseOrders.receipts.warehouse")}</span>
              <input className="input" value={meta.warehouse} onChange={(event) => setMeta({ ...meta, warehouse: event.target.value })} />
            </label>
            <label className="block">
              <span className="label">{t("purchaseOrders.receipts.carrier")}</span>
              <input className="input" value={meta.carrier} onChange={(event) => setMeta({ ...meta, carrier: event.target.value })} />
            </label>
            <label className="block">
              <span className="label">{t("purchaseOrders.receipts.deliveryNote")}</span>
              <input
                className="input"
                value={meta.delivery_note_ref}
                onChange={(event) => setMeta({ ...meta, delivery_note_ref: event.target.value })}
              />
            </label>
            <label className="block">
              <span className="label">{t("common.notes")}</span>
              <input className="input" value={meta.notes} onChange={(event) => setMeta({ ...meta, notes: event.target.value })} />
            </label>
          </div>
        </div>
      )}
    </Drawer>
  );
}
