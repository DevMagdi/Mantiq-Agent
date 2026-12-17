import { Check } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Card, CardHeader } from "@/components/ui";
import { dateTime } from "@/lib/format";
import type { AppLang } from "@/i18n";
import type { PurchaseOrderDetail } from "@/lib/types";

/** What has happened to this order, oldest first. */
export function OrderTimelineCard({ po }: { po: PurchaseOrderDetail }) {
  const { t, i18n } = useTranslation();
  const lang = (i18n.language === "ar" ? "ar" : "en") as AppLang;
  return (
      <Card>
        <CardHeader title={t("purchaseOrders.lifecycle")} />
        <ol className="space-y-3 p-4">
          {po.timeline.map((event, index) => (
            <li key={`${event.kind}-${index}`} className="flex gap-3">
              <span className="mt-1 flex size-6 shrink-0 items-center justify-center rounded-full border border-gold/40 bg-gold/10 text-gold">
                <Check className="size-3" aria-hidden />
              </span>
              <div className="min-w-0">
                <p className="text-2xs font-medium text-ink">
                  {lang === "ar" ? event.label_ar : event.label_en}
                </p>
                <p className="text-3xs text-ink-subtle">{dateTime(event.at, lang)}</p>
              </div>
            </li>
          ))}
        </ol>
      </Card>
  );
}
