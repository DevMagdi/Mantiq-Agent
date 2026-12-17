import { useTranslation } from "react-i18next";
import { RfqChannelPanel } from "@/components/RfqChannelPanel";
import { Badge, Card, CardHeader, EmptyState, StatusChip, cn } from "@/components/ui";
import { date, money, num, relative } from "@/lib/format";
import type { AppLang } from "@/i18n";
import type { RFQDetail } from "@/lib/types";

export function OverviewTab({ data, onRefresh }: { data: RFQDetail; onRefresh: () => void }) {
  const { t, i18n } = useTranslation();
  const lang = (i18n.language === "ar" ? "ar" : "en") as AppLang;
  return (
    <>
        <div className="grid gap-4 xl:grid-cols-3">
          <Card className="xl:col-span-2">
            <CardHeader title={t("requests.lines")} />
            <div className="overflow-x-auto">
              <table className="table-dense">
                <thead>
                  <tr>
                    <th>#</th>
                    <th>{t("requests.lines")}</th>
                    <th className="text-end">{t("common.quantity")}</th>
                    <th className="text-end">{t("rfqs.fields.targetPrice")}</th>
                    <th>{t("common.status")}</th>
                  </tr>
                </thead>
                <tbody>
                  {data.lines.map((line) => (
                    <tr key={line.id}>
                      <td className="text-xs text-ink-subtle">{line.line_no}</td>
                      <td>
                        <p className="text-sm">{line.description}</p>
                        {line.taxonomy_code ? <p className="font-mono text-2xs text-gold">{line.taxonomy_code}</p> : null}
                      </td>
                      <td className="text-end tabular text-sm">{num(line.quantity, lang, 2)} {line.uom}</td>
                      <td className="text-end tabular text-sm">{line.target_price ? money(line.target_price, data.currency, lang) : "—"}</td>
                      <td>{data.suppliers.length > 0 ? <Badge tone="ok">{`${data.suppliers.length}`}</Badge> : <Badge>{t("common.none")}</Badge>}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Card>

          <Card>
            <CardHeader title={t("suppliers.title")} subtitle={`${data.suppliers.length}`} />
            <div className="divide-y divide-line/60">
              {data.suppliers.map((supplier) => (
                <div key={supplier.invitation_id} className="flex items-center justify-between gap-2 px-4 py-2">
                  <div className="min-w-0">
                    <p className="truncate text-sm">{lang === "ar" && supplier.name_ar ? supplier.name_ar : supplier.name}</p>
                    <p className="text-2xs text-ink-subtle">{supplier.channel} · {supplier.sent_at ? relative(supplier.sent_at, lang) : "—"}</p>
                  </div>
                  <StatusChip status={supplier.status} />
                </div>
              ))}
              {data.suppliers.length === 0 ? <EmptyState title={t("common.empty")} /> : null}
            </div>
          </Card>
        </div>
        <div className="mt-4">
          <RfqChannelPanel rfqId={data.id} onSent={() => void onRefresh()} />
        </div>
        <div className="mt-4 grid gap-4 md:grid-cols-2">
          <Card>
            <CardHeader title={t("rfqs.timeline")} />
            <ol className="space-y-3 p-4">
              {(data.messages ?? []).slice(0, 6).map((message) => (
                <li key={message.id} className="flex gap-3">
                  <span className={cn("mt-1 size-2 shrink-0 rounded-full", message.direction === "inbound" ? "bg-[color:var(--info)]" : "bg-gold")} />
                  <div className="min-w-0">
                    <p className="text-xs text-ink-muted">{message.channel} · {message.author_type} · {relative(message.created_at, lang)}</p>
                    <p className="line-clamp-2 text-sm text-ink">{message.body}</p>
                  </div>
                </li>
              ))}
              {(data.messages ?? []).length === 0 ? <EmptyState title={t("common.empty")} /> : null}
            </ol>
          </Card>
          <Card>
            <CardHeader title={t("rfqs.fields.mode")} subtitle={t("rfqs.policyGuard")} />
            <div className="space-y-2 p-4 text-sm">
              <p className="flex justify-between"><span className="text-ink-muted">{t("common.currency")}</span><span>{data.currency}</span></p>
              <p className="flex justify-between"><span className="text-ink-muted">{t("common.deadline")}</span><span className="tabular">{date(data.deadline, lang)}</span></p>
              <p className="flex justify-between"><span className="text-ink-muted">{t("rfqs.ledger.incoterm", { defaultValue: "Incoterm" })}</span><span>{data.incoterm}</span></p>
              <p className="flex justify-between"><span className="text-ink-muted">{t("publicForm.payment")}</span><span>{data.payment_terms}</span></p>
            </div>
          </Card>
        </div>
    </>
  );
}
