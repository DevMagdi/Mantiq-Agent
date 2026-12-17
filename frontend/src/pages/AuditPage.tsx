import { useQuery } from "@tanstack/react-query";
import { CheckCircle2, ShieldAlert, ShieldCheck } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { PageHeading } from "@/components/Shell";
import { Badge, Card, CardHeader, Drawer, EmptyState, ErrorState, LoadingBlock, Spinner, useToast } from "@/components/ui";
import { api, errorMessage } from "@/lib/api";
import { dateTime } from "@/lib/format";
import type { AppLang } from "@/i18n";
import type { Page } from "@/lib/types";

/**
 * The audit trail, on screen.
 *
 * `/api/v1/audit` and `/audit/verify` have existed with a hash chain behind them since the platform's
 * first release, and had no screen: the only thing that looked like an audit trail was the agent
 * activity feed, which is a different record (what the assistant did, not what people changed). This
 * page is that trail plus the verification, and it presents a broken chain as the one row that broke
 * it - the row id, what it recorded and which of the two checks failed - rather than as a boolean.
 */

type AuditRow = {
  id: string;
  created_at: string;
  actor_type: string;
  actor_label: string;
  action: string;
  entity_type: string;
  entity_id: string;
  before: Record<string, unknown> | null;
  after: Record<string, unknown> | null;
  ip: string;
  request_id: string;
};

type VerifyResult = {
  ok: boolean;
  checked: number;
  total: number;
  head: string;
  broken_at?: string;
  broken_action?: string;
  broken_at_time?: string;
  reason?: string;
};

const PAGE_SIZE = 50;
const ACTOR_TYPES = ["", "user", "agent", "system", "anonymous"];

export default function AuditPage() {
  const { t, i18n } = useTranslation();
  const lang = (i18n.language === "ar" ? "ar" : "en") as AppLang;
  const toast = useToast();

  const [page, setPage] = useState(1);
  const [action, setAction] = useState("");
  const [entityType, setEntityType] = useState("");
  const [actorType, setActorType] = useState("");
  const [applied, setApplied] = useState({ action: "", entityType: "", actorType: "" });
  const [selected, setSelected] = useState<AuditRow | null>(null);
  const [verification, setVerification] = useState<VerifyResult | null>(null);
  const [verifying, setVerifying] = useState(false);

  const trail = useQuery({
    queryKey: ["audit", applied, page],
    queryFn: () => {
      const params = new URLSearchParams({ page: String(page), page_size: String(PAGE_SIZE) });
      if (applied.action) params.set("action", applied.action);
      if (applied.entityType) params.set("entity_type", applied.entityType);
      if (applied.actorType) params.set("actor_type", applied.actorType);
      return api.get<Page<AuditRow>>(`/api/v1/audit?${params.toString()}`);
    },
  });

  const verify = async () => {
    setVerifying(true);
    try {
      setVerification(await api.get<VerifyResult>("/api/v1/audit/verify"));
    } catch (error) {
      toast.push(errorMessage(error), "danger");
    } finally {
      setVerifying(false);
    }
  };

  const rows = trail.data?.items ?? [];
  const total = trail.data?.total ?? 0;
  const lastPage = Math.max(1, Math.ceil(total / PAGE_SIZE));

  return (
    <div className="space-y-4">
      <PageHeading
        title={t("audit.title")}
        subtitle={t("audit.subtitle")}
        actions={
          <button type="button" className="btn-secondary" onClick={() => void verify()} disabled={verifying}>
            {verifying ? <Spinner /> : <ShieldCheck className="size-4" aria-hidden />} {t("audit.verify")}
          </button>
        }
      />

      <Card accent>
        <CardHeader title={t("audit.verify")} subtitle={t("audit.chainHead")} />
        <div className="space-y-2 p-4 text-sm">
          {verification === null ? (
            <p className="text-xs text-ink-muted">{t("audit.notVerified")}</p>
          ) : verification.ok ? (
            <div className="space-y-2">
              <p className="flex items-center gap-2 text-[color:var(--ok-ink)]">
                <CheckCircle2 className="size-4" aria-hidden />
                {t("audit.chainOk", { checked: verification.checked, total: verification.total })}
              </p>
              <p className="break-all font-mono text-2xs text-ink-muted">{verification.head}</p>
            </div>
          ) : (
            <div className="space-y-3">
              <p className="flex items-center gap-2 font-medium text-[color:var(--danger-ink)]">
                <ShieldAlert className="size-4" aria-hidden />
                {t("audit.chainBroken")}
              </p>
              <dl className="grid gap-2 rounded-md border border-line bg-surface p-3 text-xs sm:grid-cols-2">
                <div>
                  <dt className="label">{t("audit.brokenRow")}</dt>
                  <dd className="font-mono text-ink" data-testid="audit-broken-row">{verification.broken_at ?? "—"}</dd>
                </div>
                <div>
                  <dt className="label">{t("audit.brokenAction")}</dt>
                  <dd className="text-ink">{verification.broken_action ?? "—"}</dd>
                </div>
                <div>
                  <dt className="label">{t("audit.brokenAt")}</dt>
                  <dd className="text-ink">{dateTime(verification.broken_at_time, lang)}</dd>
                </div>
                <div>
                  <dt className="label">{t("audit.reason")}</dt>
                  <dd className="text-ink">
                    {verification.reason === "prev_hash_mismatch"
                      ? t("audit.reasonPrevHash")
                      : verification.reason === "row_hash_mismatch"
                        ? t("audit.reasonRowHash")
                        : (verification.reason ?? "—")}
                  </dd>
                </div>
                <div className="sm:col-span-2">
                  <dt className="label">{t("audit.checked")}</dt>
                  <dd className="tabular text-ink">{`${verification.checked} / ${verification.total}`}</dd>
                </div>
              </dl>
            </div>
          )}
        </div>
      </Card>

      <Card>
        <CardHeader title={t("audit.title")} subtitle={t("audit.total", { count: total })} />
        <form
          className="flex flex-wrap items-end gap-2 border-b border-line p-3"
          onSubmit={(event) => {
            event.preventDefault();
            setPage(1);
            setApplied({ action, entityType, actorType });
          }}
        >
          <div>
            <label className="label" htmlFor="audit-action">{t("audit.filters.action")}</label>
            <input id="audit-action" className="input w-44" value={action} onChange={(event) => setAction(event.target.value)} />
          </div>
          <div>
            <label className="label" htmlFor="audit-entity">{t("audit.filters.entityType")}</label>
            <input id="audit-entity" className="input w-40" value={entityType} onChange={(event) => setEntityType(event.target.value)} />
          </div>
          <div>
            <label className="label" htmlFor="audit-actor">{t("audit.filters.actorType")}</label>
            <select id="audit-actor" className="input w-36" value={actorType} onChange={(event) => setActorType(event.target.value)}>
              {ACTOR_TYPES.map((value) => (
                <option key={value || "all"} value={value}>{value === "" ? t("audit.filters.all") : value}</option>
              ))}
            </select>
          </div>
          <button type="submit" className="btn-secondary">{t("audit.filters.apply")}</button>
          <button
            type="button"
            className="btn-ghost"
            onClick={() => {
              setAction("");
              setEntityType("");
              setActorType("");
              setPage(1);
              setApplied({ action: "", entityType: "", actorType: "" });
            }}
          >
            {t("audit.filters.clear")}
          </button>
        </form>

        {trail.isLoading ? (
          <LoadingBlock rows={6} />
        ) : trail.error ? (
          <ErrorState message={errorMessage(trail.error)} onRetry={() => void trail.refetch()} />
        ) : rows.length === 0 ? (
          <EmptyState title={t("common.empty")} />
        ) : (
          <div className="table-scroll">
            <table className="table-dense">
              <thead>
                <tr>
                  <th>{t("audit.columns.time")}</th>
                  <th>{t("audit.columns.actor")}</th>
                  <th>{t("audit.columns.action")}</th>
                  <th>{t("audit.columns.entity")}</th>
                  <th>{t("audit.columns.ip")}</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((row) => (
                  <tr key={row.id} className="cursor-pointer hover:bg-surface-raised" onClick={() => setSelected(row)}>
                    <td className="whitespace-nowrap text-xs text-ink-muted">{dateTime(row.created_at, lang)}</td>
                    <td className="text-xs">
                      <span className="text-ink">{row.actor_label || row.actor_type}</span>
                      <span className="ms-1 text-2xs text-ink-subtle">{row.actor_type}</span>
                    </td>
                    <td className="font-mono text-xs text-gold">{row.action}</td>
                    <td className="text-xs text-ink-muted">
                      {row.entity_type ? `${row.entity_type}${row.entity_id ? ` · ${row.entity_id.slice(0, 8)}` : ""}` : "—"}
                    </td>
                    <td className="font-mono text-2xs text-ink-subtle">{row.ip || "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        <div className="flex items-center justify-between border-t border-line px-3 py-2 text-2xs text-ink-muted">
          <span>{`${page} / ${lastPage}`}</span>
          <div className="flex gap-2">
            <button type="button" className="btn-ghost" disabled={page <= 1} onClick={() => setPage((value) => Math.max(1, value - 1))}>
              {t("common.previous")}
            </button>
            <button type="button" className="btn-ghost" disabled={page >= lastPage} onClick={() => setPage((value) => value + 1)}>
              {t("common.next")}
            </button>
          </div>
        </div>
      </Card>

      <Drawer open={Boolean(selected)} onClose={() => setSelected(null)} title={selected?.action ?? ""} description={selected?.id} width="max-w-2xl">
        {selected ? (
          <div className="space-y-3 text-sm">
            <div className="grid grid-cols-2 gap-3 text-xs">
              <div>
                <p className="label">{t("audit.columns.time")}</p>
                <p className="text-ink">{dateTime(selected.created_at, lang)}</p>
              </div>
              <div>
                <p className="label">{t("audit.columns.actor")}</p>
                <p className="text-ink">{`${selected.actor_label || selected.actor_type} (${selected.actor_type})`}</p>
              </div>
              <div>
                <p className="label">{t("audit.requestId")}</p>
                <p className="break-all font-mono text-2xs text-ink-muted">{selected.request_id || "—"}</p>
              </div>
              <div>
                <p className="label">{t("audit.columns.ip")}</p>
                <p className="font-mono text-2xs text-ink-muted">{selected.ip || "—"}</p>
              </div>
            </div>
            <section>
              <p className="label">{t("audit.before")}</p>
              <pre className="max-h-56 overflow-auto rounded-md border border-line bg-surface p-2 text-2xs" dir="ltr">
                {JSON.stringify(selected.before ?? {}, null, 2)}
              </pre>
            </section>
            <section>
              <p className="label">{t("audit.after")}</p>
              <pre className="max-h-56 overflow-auto rounded-md border border-line bg-surface p-2 text-2xs" dir="ltr">
                {JSON.stringify(selected.after ?? {}, null, 2)}
              </pre>
            </section>
            <Badge tone="info">{selected.entity_type || "—"}</Badge>
          </div>
        ) : null}
      </Drawer>
    </div>
  );
}
