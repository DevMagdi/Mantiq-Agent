import { useMutation } from "@tanstack/react-query";
import { FileText } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Drawer, EmptyState, Spinner, useToast } from "@/components/ui";
import { api, errorMessage } from "@/lib/api";
import { money, num } from "@/lib/format";
import type { AppLang } from "@/i18n";
import type { PurchaseOrderDetail } from "@/lib/types";

export function InvoiceDrawer({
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
  const [number, setNumber] = useState("");
  const [dueDate, setDueDate] = useState("");
  const [tax, setTax] = useState("0");
  const [quantities, setQuantities] = useState<Record<number, string>>({});

  const confirmed = po.discrepancy.lines.filter((line) => Number(line.confirmed_qty) > 0);
  const qty = (lineNo: number) => {
    if (quantities[lineNo] !== undefined) return quantities[lineNo];
    const line = confirmed.find((row) => row.line_no === lineNo);
    return line?.confirmed_qty ?? "0";
  };

  const submit = useMutation({
    mutationFn: () =>
      api.post(`/api/v1/purchase-orders/${po.id}/invoices`, {
        number,
        due_date: dueDate ? new Date(dueDate).toISOString() : null,
        tax_amount: tax || "0",
        lines: confirmed.map((line) => ({
          line_no: line.line_no,
          description: line.description,
          uom: line.uom,
          quantity: qty(line.line_no),
          unit_price: po.lines.find((row) => row.line_no === line.line_no)?.unit_price ?? "0",
        })),
      }),
    onSuccess: async () => {
      setNumber("");
      setDueDate("");
      setTax("0");
      setQuantities({});
      await onDone();
    },
    onError: (error) => toast.push(errorMessage(error), "danger"),
  });

  return (
    <Drawer
      open={open}
      onClose={onClose}
      title={t("purchaseOrders.invoices.addTitle")}
      description={t("purchaseOrders.invoices.addHint")}
      footer={
        <div className="flex justify-end gap-2">
          <button type="button" className="btn-ghost" onClick={onClose}>
            {t("common.cancel")}
          </button>
          <button
            type="button"
            className="btn-primary"
            onClick={() => submit.mutate()}
            disabled={submit.isPending || !number.trim() || confirmed.length === 0}
          >
            {submit.isPending ? <Spinner /> : <FileText className="size-4" aria-hidden />}
            {t("purchaseOrders.invoices.submit")}
          </button>
        </div>
      }
    >
      {confirmed.length === 0 ? (
        <EmptyState title={t("purchaseOrders.invoices.empty")} description={t("purchaseOrders.receipts.confirmationNote")} />
      ) : (
        <div className="space-y-4">
          <div className="grid gap-3 sm:grid-cols-2">
            <label className="block">
              <span className="label">{t("purchaseOrders.invoices.number")}</span>
              <input className="input" value={number} onChange={(event) => setNumber(event.target.value)} />
            </label>
            <label className="block">
              <span className="label">{t("purchaseOrders.invoices.due")}</span>
              <input type="date" className="input" value={dueDate} onChange={(event) => setDueDate(event.target.value)} />
            </label>
            <label className="block">
              <span className="label">{t("purchaseOrders.invoices.tax")}</span>
              <input className="input" inputMode="decimal" value={tax} onChange={(event) => setTax(event.target.value)} />
            </label>
          </div>

          <table className="table-dense">
            <thead>
              <tr>
                <th>{t("purchaseOrders.match.line")}</th>
                <th className="text-end">{t("purchaseOrders.match.available")}</th>
                <th className="text-end">{t("purchaseOrders.match.invoiced")}</th>
                <th className="text-end">{t("purchaseOrders.match.unitPrice")}</th>
              </tr>
            </thead>
            <tbody>
              {confirmed.map((line) => (
                <tr key={line.line_no}>
                  <td className="max-w-[13rem] truncate text-2xs text-ink">{line.description}</td>
                  <td className="tabular text-end text-2xs">{num(line.confirmed_qty, lang, 2)} {line.uom}</td>
                  <td className="text-end">
                    <input
                      className="input w-24 text-end"
                      inputMode="decimal"
                      aria-label={`${line.description} ${t("purchaseOrders.match.invoiced")}`}
                      value={qty(line.line_no)}
                      onChange={(event) => setQuantities({ ...quantities, [line.line_no]: event.target.value })}
                    />
                  </td>
                  <td className="tabular text-end text-2xs">
                    {money(po.lines.find((row) => row.line_no === line.line_no)?.unit_price ?? "0", po.currency, lang)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Drawer>
  );
}
