import { useTranslation } from "react-i18next";
import { Badge, Card, CardHeader, cn } from "@/components/ui";
import { money, num } from "@/lib/format";
import type { AppLang } from "@/i18n";
import type { PurchaseOrderDetail } from "@/lib/types";

/** The ordered lines with what has arrived against each one. */
export function OrderLinesCard({ po }: { po: PurchaseOrderDetail }) {
  const { t, i18n } = useTranslation();
  const lang = (i18n.language === "ar" ? "ar" : "en") as AppLang;
  return (
      <Card className="overflow-hidden">
        <CardHeader
          title={t("purchaseOrders.lines")}
          // `ordered_total` and `received_total` are quantities, not money: printing them through
          // `money()` put a currency on a count ("700.00 EGP") and read as a spend figure.
          subtitle={`${t("purchaseOrders.match.ordered")} ${num(po.discrepancy.ordered_total, lang, 2)} · ${t(
            "purchaseOrders.match.received",
          )} ${num(po.discrepancy.received_total, lang, 2)}`}
          action={po.discrepancy.short_delivery ? <Badge tone="warn">{t("purchaseOrders.statuses.partially_received")}</Badge> : <Badge tone="ok">{t("purchaseOrders.match.state.ok")}</Badge>}
        />
        <table className="table-dense">
          <thead>
            <tr>
              <th>{t("purchaseOrders.match.line")}</th>
              <th className="text-end">{t("purchaseOrders.match.ordered")}</th>
              <th className="text-end">{t("purchaseOrders.match.received")}</th>
              <th className="text-end">{t("purchaseOrders.match.available")}</th>
              <th className="text-end">{t("purchaseOrders.match.unitPrice")}</th>
              <th className="text-end">{t("common.total")}</th>
            </tr>
          </thead>
          <tbody>
            {po.discrepancy.lines.map((line) => (
              <tr key={line.line_no}>
                <td className="max-w-[22rem]">
                  <span className="block truncate text-[0.8125rem] text-ink">{line.description}</span>
                  <span className="text-2xs text-ink-subtle">{line.uom}</span>
                </td>
                <td className="tabular text-end text-[0.8125rem]">{num(line.ordered_qty, lang, 2)}</td>
                <td className="tabular text-end text-[0.8125rem]">{num(line.received_qty, lang, 2)}</td>
                <td
                  className={cn(
                    "tabular text-end text-[0.8125rem]",
                    line.status === "outstanding" ? "text-[color:var(--warn-ink)]" : "text-ink-muted",
                  )}
                >
                  {num(line.outstanding_qty, lang, 2)}
                </td>
                <td className="tabular text-end text-[0.8125rem]">
                  {money(po.lines.find((row) => row.line_no === line.line_no)?.unit_price, po.currency, lang)}
                </td>
                <td className="tabular text-end text-[0.8125rem]">
                  {money(po.lines.find((row) => row.line_no === line.line_no)?.line_total, po.currency, lang)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </Card>
  );
}
