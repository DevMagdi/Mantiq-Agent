import { useMutation, useQuery } from "@tanstack/react-query";
import { AlertTriangle, CheckCircle2, Lock, Send, Sparkles } from "lucide-react";
import { useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { Badge, Card, CardHeader, EmptyState, Spinner, cn, useToast } from "@/components/ui";
import { api, errorMessage } from "@/lib/api";
import { money } from "@/lib/format";
import type { AppLang } from "@/i18n";
import type { Comparison, NegotiationDraft, NegotiationPolicy, RFQDetail } from "@/lib/types";

export function NegotiationPanel({ rfq, offers, onDone }: { rfq: RFQDetail; offers: Comparison["columns"]; onDone: () => void }) {
  const { t, i18n } = useTranslation();
  const lang = (i18n.language === "ar" ? "ar" : "en") as AppLang;
  const toast = useToast();
  const [offerId, setOfferId] = useState(offers[0]?.offer_id ?? "");
  const [draft, setDraft] = useState<NegotiationDraft | null>(null);
  const policy = useQuery({ queryKey: ["policy", rfq.id], queryFn: () => api.get<{ policy: NegotiationPolicy | null }>(`/api/v1/rfqs/${rfq.id}/policy`) });
  const [form, setForm] = useState<NegotiationPolicy>({
    target_price: "20000",
    walkaway_price: "23000",
    max_rounds: 3,
    allowed_concessions: ["payment_terms", "lead_time"],
    mode: "semi_auto",
    value_threshold: "500000",
    currency: rfq.currency,
  });

  const current = policy.data?.policy ?? null;
  const effective = useMemo(() => (current ? { ...form, ...current } : form), [current, form]);

  const savePolicy = useMutation({
    mutationFn: () => api.put(`/api/v1/rfqs/${rfq.id}/policy`, effective),
    onSuccess: async () => {
      toast.push(t("rfqs.savePolicy"), "ok");
      await policy.refetch();
    },
    onError: (error) => toast.push(errorMessage(error), "danger"),
  });

  const selected = offers.find((offer) => offer.offer_id === offerId);

  const generate = useMutation({
    mutationFn: () =>
      api.post<NegotiationDraft>(`/api/v1/rfqs/${rfq.id}/negotiate`, {
        supplier_id: selected?.supplier_id,
        offer_id: offerId,
      }),
    onSuccess: setDraft,
    onError: (error) => toast.push(errorMessage(error), "danger"),
  });

  const send = useMutation({
    mutationFn: () => api.post(`/api/v1/negotiations/${draft?.message_id}/send`, {}),
    onSuccess: () => {
      toast.push(t("rfqs.send"), "ok");
      setDraft(null);
      onDone();
    },
    onError: (error) => toast.push(errorMessage(error), "danger"),
  });

  const decision = draft?.decision;
  const blocked = decision ? !decision.allowed : false;

  return (
    <div className="grid gap-4 xl:grid-cols-2">
      <Card>
        <CardHeader title={t("rfqs.fields.mode")} subtitle={t("rfqs.policyGuard")} action={current ? <Badge tone="ok">{`v${current.version ?? 1}`}</Badge> : <Badge tone="warn">{t("common.none")}</Badge>} />
        <div className="grid grid-cols-2 gap-3 p-4">
          {(
            [
              ["target_price", t("rfqs.fields.targetPrice")],
              ["walkaway_price", t("rfqs.fields.walkaway")],
              ["value_threshold", t("rfqs.fields.valueThreshold")],
              ["max_rounds", t("rfqs.fields.maxRounds")],
            ] as const
          ).map(([key, label]) => (
            <div key={key}>
              <label className="label" htmlFor={key}>
                {label}
              </label>
              <input
                id={key}
                className="input tabular"
                inputMode={key === "max_rounds" ? "numeric" : "decimal"}
                value={String(effective[key])}
                onChange={(event) =>
                  setForm((prev) => ({ ...prev, [key]: key === "max_rounds" ? Number(event.target.value) : event.target.value }))
                }
              />
            </div>
          ))}
          <div className="col-span-2">
            <label className="label" htmlFor="mode">
              {t("rfqs.fields.mode")}
            </label>
            <select id="mode" className="input" value={effective.mode} onChange={(event) => setForm((prev) => ({ ...prev, mode: event.target.value as NegotiationPolicy["mode"] }))}>
              <option value="draft_only">{t("rfqs.modes.draft_only")}</option>
              <option value="semi_auto">{t("rfqs.modes.semi_auto")}</option>
              <option value="auto">{t("rfqs.modes.auto")}</option>
            </select>
          </div>
          <div className="col-span-2">
            <p className="label">{t("rfqs.fields.concessions")}</p>
            <div className="flex flex-wrap gap-2">
              {["payment_terms", "lead_time", "packaging", "freight", "volume"].map((concession) => {
                const active = effective.allowed_concessions.includes(concession);
                return (
                  <button
                    key={concession}
                    type="button"
                    className="chip"
                    aria-pressed={active}
                    onClick={() =>
                      setForm((prev) => ({
                        ...prev,
                        allowed_concessions: active
                          ? prev.allowed_concessions.filter((item) => item !== concession)
                          : [...prev.allowed_concessions, concession],
                      }))
                    }
                  >
                    {concession.replaceAll("_", " ")}
                  </button>
                );
              })}
            </div>
          </div>
        </div>
        <div className="flex justify-end border-t border-line px-4 py-3">
          <button type="button" className="btn-primary" onClick={() => savePolicy.mutate()} disabled={savePolicy.isPending}>
            {savePolicy.isPending ? <Spinner /> : null}
            {t("rfqs.savePolicy")}
          </button>
        </div>
      </Card>

      <Card>
        <CardHeader title={t("rfqs.negotiation")} subtitle={t("rfqs.policyGuard")} />
        <div className="space-y-3 p-4">
          <div>
            <label className="label" htmlFor="offer">
              {t("common.supplier")}
            </label>
            <select id="offer" className="input" value={offerId} onChange={(event) => { setOfferId(event.target.value); setDraft(null); }}>
              {offers.map((offer) => (
                <option key={offer.offer_id} value={offer.offer_id}>
                  {offer.supplier_name} — {money(offer.tco_total, rfq.currency, lang)}
                </option>
              ))}
            </select>
          </div>
          <button type="button" className="btn-secondary w-full" onClick={() => generate.mutate()} disabled={!offerId || generate.isPending}>
            {generate.isPending ? <Spinner /> : <Sparkles className="size-4" aria-hidden />}
            {t("rfqs.draft")}
          </button>

          {draft ? (
            <div className="space-y-2">
              <div className={cn("rounded-md border p-2.5 text-xs", blocked ? "border-[color:var(--danger)]/50 bg-[color:var(--danger)]/10" : "border-[color:var(--ok)]/40 bg-[color:var(--ok)]/10")}>
                <p className="flex items-center gap-1.5 font-semibold text-ink">
                  {blocked ? <AlertTriangle className="size-4 text-[color:var(--danger-ink)]" aria-hidden /> : <CheckCircle2 className="size-4 text-[color:var(--ok-ink)]" aria-hidden />}
                  {blocked ? t("rfqs.policyBlocked") : t("rfqs.policyOk")}
                </p>
                {decision?.codes.length ? (
                  <ul className="mt-1 space-y-0.5 font-mono text-2xs text-[color:var(--danger-ink)]">
                    {decision.codes.map((code) => (
                      <li key={code}>{code}</li>
                    ))}
                  </ul>
                ) : null}
                {decision?.reasons.length ? <p className="mt-1 text-2xs text-ink-muted">{decision.reasons.join(" · ")}</p> : null}
                {decision?.warnings.length ? <p className="mt-1 text-2xs text-[color:var(--warn-ink)]">{decision.warnings.join(" · ")}</p> : null}
                {draft.proposed_price ? (
                  <p className="mt-1 tabular text-2xs text-ink-muted">
                    {`${t("rfqs.fields.targetPrice")}: ${money(draft.proposed_price, rfq.currency, lang)}`}
                  </p>
                ) : null}
                {draft.leak_violations?.length ? (
                  <p className="mt-1 text-2xs text-[color:var(--danger-ink)]">{draft.leak_violations.join(" · ")}</p>
                ) : null}
                {draft.injection?.length ? (
                  <p className="mt-1 text-2xs text-[color:var(--warn-ink)]">{`${t("agents.policy")}: ${draft.injection.join(", ")}`}</p>
                ) : null}
              </div>
              <div className="rounded-md border border-line bg-surface p-3">
                <p className="mb-1 flex items-center gap-1.5 text-2xs text-ink-subtle">
                  <Lock className="size-3" aria-hidden /> {t("agents.reasoning")}
                </p>
                <p className="whitespace-pre-wrap text-sm text-ink" dir="auto">
                  {lang === "ar" && draft.body_ar ? draft.body_ar : draft.body_en}
                </p>
              </div>
              <button type="button" className="btn-primary w-full" onClick={() => send.mutate()} disabled={blocked || send.isPending}>
                {send.isPending ? <Spinner /> : <Send className="size-4" aria-hidden />}
                {blocked ? t("rfqs.sendBlocked") : t("rfqs.send")}
              </button>
            </div>
          ) : (
            <EmptyState title={t("rfqs.negotiation")} description={t("rfqs.policyGuard")} icon={<Sparkles className="size-5" />} />
          )}
        </div>
      </Card>
    </div>
  );
}
