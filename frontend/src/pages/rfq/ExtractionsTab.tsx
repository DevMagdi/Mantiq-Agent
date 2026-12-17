import { Eye } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Card, CardHeader, EmptyState, Progress, StatusChip } from "@/components/ui";
import { percent } from "@/lib/format";
import type { Extraction, Page } from "@/lib/types";

export function ExtractionsTab({ extractions, onVerify }: { extractions: Page<Extraction> | undefined; onVerify: (extraction: Extraction) => void }) {
  const { t } = useTranslation();
  return (
      <Card className="overflow-hidden">
        <CardHeader title={t("agents.verification")} subtitle={t("summary.verifyHint", { defaultValue: "Supplier replies are parsed into offers; a buyer confirms every extracted field." })} />
        <table className="table-dense">
          <thead>
            <tr>
              <th>{t("common.supplier")}</th>
              <th>{t("common.status")}</th>
              <th>{t("requests.confidence")}</th>
              <th>{t("rfqs.tco")}</th>
              <th>{t("common.actions")}</th>
            </tr>
          </thead>
          <tbody>
            {(extractions?.items ?? []).map((row) => (
              <tr key={row.id}>
                <td className="text-sm">{row.supplier_name}</td>
                <td><StatusChip status={row.status} /></td>
                <td>
                  <div className="flex w-28 items-center gap-2">
                    <Progress value={row.confidence * 100} tone={row.confidence >= 0.85 ? "ok" : "warn"} />
                    <span className="text-2xs tabular">{percent(row.confidence * 100)}</span>
                  </div>
                </td>
                <td className="text-2xs text-ink-muted">{row.issues.length > 0 ? row.issues.join(", ") : "—"}</td>
                <td>
                  <button type="button" className="btn-secondary text-2xs" onClick={() => onVerify(row)}>
                    <Eye className="size-3" aria-hidden /> {t("agents.verify")}
                  </button>
                </td>
              </tr>
            ))}
            {(extractions?.items ?? []).length === 0 ? (
              <tr>
                <td colSpan={5}>
                  <EmptyState title={t("common.empty")} description={t("rfqs.messages")} />
                </td>
              </tr>
            ) : null}
          </tbody>
        </table>
      </Card>
  );
}
