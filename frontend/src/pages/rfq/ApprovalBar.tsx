import { useMutation } from "@tanstack/react-query";
import { ShieldCheck, SplitSquareHorizontal } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { useNavigate } from "react-router-dom";
import { Card, Spinner, useToast } from "@/components/ui";
import { api, errorMessage } from "@/lib/api";
import { money, percent } from "@/lib/format";
import type { AppLang } from "@/i18n";
import type { Comparison, RFQDetail } from "@/lib/types";

/**
 * The award bar under the comparison matrix.
 *
 * One supplier takes the whole request, or - when the buyers want different firms for different
 * lines - a split award names a share of each quoted line per supplier, and the award issues one
 * purchase order per awarded supplier. Both paths raise the same approval chain; the split is what
 * the manager's decision looks like on the request, not a different process.
 */
export function ApprovalBar({ rfq, offers, onDone }: { rfq: RFQDetail; offers: Comparison["columns"]; onDone: () => void }) {
  const { t, i18n } = useTranslation();
  const lang = (i18n.language === "ar" ? "ar" : "en") as AppLang;
  const toast = useToast();
  const navigate = useNavigate();
  // The method and the shares survive a tab switch: coming back to the comparison reset the bar to
  // "single winner", so a manager who had just filled in a split saw a different award from the one
  // they were about to raise. Keyed by RFQ, because two requests open in two tabs are two decisions.
  const splitKey = `procureai.award.${rfq.id}`;
  const [split, setSplit] = useState(() => sessionStorage.getItem(`${splitKey}.mode`) === "split");
  const [offerId, setOfferId] = useState(offers[0]?.offer_id ?? "");
  const [shares, setShares] = useState<Record<string, string>>(() => {
    try {
      return JSON.parse(sessionStorage.getItem(`${splitKey}.shares`) ?? "{}") as Record<string, string>;
    } catch {
      return {};
    }
  });
  useEffect(() => {
    sessionStorage.setItem(`${splitKey}.mode`, split ? "split" : "single");
  }, [split, splitKey]);
  useEffect(() => {
    sessionStorage.setItem(`${splitKey}.shares`, JSON.stringify(shares));
  }, [shares, splitKey]);
  const selected = offers.find((offer) => offer.offer_id === offerId);
  const amount = selected ? Number(selected.tco_total) : 0;

  const chosen = useMemo(
    () => offers
      .map((offer) => ({ offer, share: Number(shares[offer.offer_id] ?? "") }))
      .filter((row) => row.share > 0),
    [offers, shares],
  );
  const shareTotal = chosen.reduce((sum, row) => sum + row.share, 0);
  const splitAmount = chosen.reduce((sum, row) => sum + (Number(row.offer.tco_total) * row.share) / 100, 0);
  const splitValid = chosen.length >= 1 && shareTotal <= 100.0001;

  const request = useMutation({
    mutationFn: () => split
      ? api.post(`/api/v1/rfqs/${rfq.id}/request-approval`, {
          offer_ids: chosen.map((row) => row.offer.offer_id),
          split: chosen.map((row) => ({ offer_id: row.offer.offer_id, share: row.share / 100 })),
        })
      : api.post(`/api/v1/rfqs/${rfq.id}/request-approval`, { amount: String(amount), offer_ids: [offerId] }),
    onSuccess: () => {
      // The decision is with the approvers now, so the next visit starts from a clean bar.
      sessionStorage.removeItem(`${splitKey}.mode`);
      sessionStorage.removeItem(`${splitKey}.shares`);
      toast.push(t("approvals.title"), "ok");
      onDone();
      navigate("/approvals");
    },
    onError: (error) => toast.push(errorMessage(error), "danger"),
  });

  if (offers.length === 0) return null;

  return (
    <Card className="mt-3 p-4">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2">
          <p className="label mb-0">{t("rfqs.awardMode")}</p>
          <div className="flex rounded-lg border border-[color:var(--line)] p-0.5" role="group" aria-label={t("rfqs.awardMode")}>
            <button
              type="button"
              className={split ? "btn-ghost px-3 py-1 text-xs" : "btn-primary px-3 py-1 text-xs"}
              aria-pressed={!split}
              onClick={() => setSplit(false)}
            >
              {t("rfqs.awardSingle")}
            </button>
            <button
              type="button"
              className={split ? "btn-primary px-3 py-1 text-xs" : "btn-ghost px-3 py-1 text-xs"}
              aria-pressed={split}
              onClick={() => setSplit(true)}
            >
              {t("rfqs.awardSplit")}
            </button>
          </div>
        </div>
        <div className="text-sm">
          <p className="label">{t("rfqs.tco")}</p>
          <p className="tabular font-semibold">
            {money(split ? splitAmount : amount, rfq.currency, lang)}
          </p>
        </div>
      </div>

      {split ? (
        <div className="space-y-2">
          <p className="text-xs text-[color:var(--ink-soft)]">{t("rfqs.awardSplitHint")}</p>
          <table className="table-dense w-full">
            <thead>
              <tr>
                <th scope="col">{t("suppliers.title")}</th>
                <th scope="col">{t("rfqs.tco")}</th>
                <th scope="col" className="w-32">{t("rfqs.share")}</th>
                <th scope="col">{t("rfqs.splitShare")}</th>
              </tr>
            </thead>
            <tbody>
              {offers.map((offer) => {
                const value = shares[offer.offer_id] ?? "";
                return (
                  <tr key={offer.offer_id}>
                    <td>{lang === "ar" ? offer.supplier_name_ar || offer.supplier_name : offer.supplier_name}</td>
                    <td className="tabular">{money(offer.tco_total, rfq.currency, lang)}</td>
                    <td>
                      <input
                        className="input w-24"
                        inputMode="decimal"
                        aria-label={`${t("rfqs.share")} — ${offer.supplier_name}`}
                        placeholder="0"
                        value={value}
                        onChange={(event) => setShares({ ...shares, [offer.offer_id]: event.target.value })}
                      />
                    </td>
                    <td className="tabular">
                      {Number(value) > 0 ? money((Number(offer.tco_total) * Number(value)) / 100, rfq.currency, lang) : "—"}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          <p className={splitValid ? "text-xs text-[color:var(--ink-soft)]" : "text-xs text-[color:var(--danger-ink)]"} role="status">
            {t("rfqs.splitTotal")}: {percent(shareTotal)}
            {splitValid ? "" : ` — ${t("rfqs.splitInvalid")}`}
          </p>
        </div>
      ) : (
        <div className="flex flex-wrap items-end gap-3">
          <div className="min-w-48">
            <p className="label">{t("approvals.amount")}</p>
            <select className="input" value={offerId} onChange={(event) => setOfferId(event.target.value)}>
              {offers.map((offer) => (
                <option key={offer.offer_id} value={offer.offer_id}>
                  {lang === "ar" ? offer.supplier_name_ar || offer.supplier_name : offer.supplier_name} — {money(offer.tco_total, rfq.currency, lang)}
                </option>
              ))}
            </select>
          </div>
        </div>
      )}

      <div className="mt-3 flex justify-end">
        <button
          type="button"
          className="btn-primary"
          onClick={() => request.mutate()}
          disabled={request.isPending || (split ? !splitValid : !offerId)}
        >
          {request.isPending ? <Spinner /> : split ? <SplitSquareHorizontal className="size-4" aria-hidden /> : <ShieldCheck className="size-4" aria-hidden />}
          {t("rfqs.requestApproval")}
        </button>
      </div>
    </Card>
  );
}
