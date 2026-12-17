import { FileText } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Card, CardHeader, EmptyState } from "@/components/ui";
import type { AppLang } from "@/i18n";
import type { PurchaseOrderDetail, SupplierInvoice } from "@/lib/types";
import { InvoiceRow } from "./InvoiceRow";

/** Supplier invoices with their three-way match, approval and payment. */
export function InvoicesCard({
  po,
  canApprove,
  canPay,
  onApprove,
  onPay,
  onRematch,
  rematchPendingId,
  payableIds,
}: {
  po: PurchaseOrderDetail;
  canApprove: boolean;
  canPay: boolean;
  onApprove: (invoice: SupplierInvoice) => void;
  onPay: (invoice: SupplierInvoice) => void;
  onRematch: (invoiceId: string) => void;
  rematchPendingId: string | undefined;
  payableIds: string[];
}) {
  const { t, i18n } = useTranslation();
  const lang = (i18n.language === "ar" ? "ar" : "en") as AppLang;
  return (
      <Card>
        <CardHeader title={t("purchaseOrders.invoices.title")} subtitle={t("purchaseOrders.invoices.subtitle")} />
        {po.invoices.length === 0 ? (
          <EmptyState title={t("purchaseOrders.invoices.empty")} icon={<FileText className="size-5" />} />
        ) : (
          <ul className="divide-y divide-line/70">
            {po.invoices.map((invoice) => (
              <li key={invoice.id} className="px-4 py-3">
                <InvoiceRow
                  invoice={invoice}
                  lang={lang}
                  canApprove={canApprove}
                  canPay={canPay}
                  onApprove={() => onApprove(invoice)}
                  onPay={() => onPay(invoice)}
                  onRematch={() => onRematch(invoice.id)}
                  busy={rematchPendingId === invoice.id}
                  payable={payableIds.includes(invoice.id)}
                />
              </li>
            ))}
          </ul>
        )}
      </Card>
  );
}
