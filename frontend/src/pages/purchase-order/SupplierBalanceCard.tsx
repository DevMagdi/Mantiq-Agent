import { useTranslation } from "react-i18next";
import { Card, CardHeader, cn } from "@/components/ui";
import { money } from "@/lib/format";
import type { AppLang } from "@/i18n";
import type { PurchaseOrderDetail } from "@/lib/types";
import { Figure } from "./Figure";

/** The supplier's balance as this order sees it: outstanding, overdue, invoiced, paid. */
export function SupplierBalanceCard({ po }: { po: PurchaseOrderDetail }) {
  const { t, i18n } = useTranslation();
  const lang = (i18n.language === "ar" ? "ar" : "en") as AppLang;
  const balance = po.supplier_balance;
  if (!balance) return null;
  return (
      <Card>
        <CardHeader title={t("purchaseOrders.balance.title")} subtitle={t("purchaseOrders.balance.derived")} />
        <div className="grid grid-cols-2 gap-3 p-4">
          <Figure label={t("purchaseOrders.balance.outstanding")}
                  value={money(balance.outstanding, po.currency, lang)} tone="gold" />
          <Figure label={t("purchaseOrders.balance.overdue")}
                  value={money(balance.overdue, po.currency, lang)}
                  tone={Number(balance.overdue) > 0 ? "danger" : "muted"} />
          <Figure label={t("purchaseOrders.balance.invoiced")}
                  value={money(balance.invoiced_total, po.currency, lang)} />
          <Figure label={t("purchaseOrders.balance.paid")}
                  value={money(balance.paid_total, po.currency, lang)} />
        </div>
        <div className="border-t border-line px-4 py-3">
          <p className="eyebrow mb-2">{t("purchaseOrders.balance.entries")}</p>
          {balance.entries.length === 0 ? (
            <p className="text-2xs text-ink-subtle">{t("purchaseOrders.balance.empty")}</p>
          ) : (
            <ul className="space-y-1.5">
              {balance.entries.slice(0, 6).map((entry) => (
                <li key={entry.id} className="flex items-center justify-between gap-2 text-2xs">
                  <span className="text-ink-muted">
                    {entry.kind === "payment" ? t("purchaseOrders.balance.paid") : t("purchaseOrders.balance.invoiced")}
                    {entry.reference ? ` · ${entry.reference}` : ""}
                  </span>
                  <span className={cn("tabular", Number(entry.amount) < 0 ? "text-[color:var(--ok-ink)]" : "text-ink")}>
                    {money(entry.amount, entry.currency, lang)}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </div>
      </Card>
  );
}
