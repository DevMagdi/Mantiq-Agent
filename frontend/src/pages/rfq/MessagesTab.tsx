import { useTranslation } from "react-i18next";
import { Card, CardHeader, EmptyState, cn } from "@/components/ui";
import { relative } from "@/lib/format";
import type { AppLang } from "@/i18n";
import type { RFQDetail } from "@/lib/types";

export function MessagesTab({ data }: { data: RFQDetail }) {
  const { t, i18n } = useTranslation();
  const lang = (i18n.language === "ar" ? "ar" : "en") as AppLang;
  return (
      <Card>
        <CardHeader title={t("rfqs.messages")} subtitle={`${(data.messages ?? []).length}`} />
        <div className="max-h-[28rem] space-y-3 overflow-y-auto p-4">
          {(data.messages ?? []).map((message) => (
            <article
              key={message.id}
              className={cn(
                "max-w-[85%] rounded-lg border px-3 py-2 text-sm",
                message.direction === "inbound" ? "border-line bg-surface-raised" : "ms-auto border-gold/40 bg-gold/10",
              )}
            >
              <p className="mb-1 text-2xs text-ink-subtle">
                {message.channel} · {message.author_type} · {relative(message.created_at, lang)}
              </p>
              <p className="whitespace-pre-wrap text-ink">{message.body}</p>
            </article>
          ))}
          {(data.messages ?? []).length === 0 ? <EmptyState title={t("common.empty")} /> : null}
        </div>
      </Card>
  );
}
