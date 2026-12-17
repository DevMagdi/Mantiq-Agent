import { useMutation } from "@tanstack/react-query";
import { ShieldCheck } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { useNavigate } from "react-router-dom";
import { Card, Spinner, useToast } from "@/components/ui";
import { api, errorMessage } from "@/lib/api";
import { money } from "@/lib/format";
import type { AppLang } from "@/i18n";
import type { Comparison, RFQDetail } from "@/lib/types";

export function ApprovalBar({ rfq, offers, onDone }: { rfq: RFQDetail; offers: Comparison["columns"]; onDone: () => void }) {
  const { t, i18n } = useTranslation();
  const lang = (i18n.language === "ar" ? "ar" : "en") as AppLang;
  const toast = useToast();
  const navigate = useNavigate();
  const [offerId, setOfferId] = useState(offers[0]?.offer_id ?? "");
  const selected = offers.find((offer) => offer.offer_id === offerId);
  const amount = selected ? Number(selected.tco_total) : 0;

  const request = useMutation({
    mutationFn: () => api.post(`/api/v1/rfqs/${rfq.id}/request-approval`, { amount: String(amount), offer_ids: [offerId] }),
    onSuccess: () => {
      toast.push(t("approvals.title"), "ok");
      onDone();
      navigate("/approvals");
    },
    onError: (error) => toast.push(errorMessage(error), "danger"),
  });

  if (offers.length === 0) return null;

  return (
    <Card className="mt-3 flex flex-wrap items-end justify-between gap-3 p-4">
      <div className="min-w-48">
        <p className="label">{t("approvals.amount")}</p>
        <select className="input" value={offerId} onChange={(event) => setOfferId(event.target.value)}>
          {offers.map((offer) => (
            <option key={offer.offer_id} value={offer.offer_id}>
              {offer.supplier_name} — {money(offer.tco_total, rfq.currency, lang)}
            </option>
          ))}
        </select>
      </div>
      <div className="text-sm">
        <p className="label">{t("rfqs.tco")}</p>
        <p className="tabular font-semibold">{money(amount, rfq.currency, lang)}</p>
      </div>
      <button type="button" className="btn-primary" onClick={() => request.mutate()} disabled={request.isPending || !offerId}>
        {request.isPending ? <Spinner /> : <ShieldCheck className="size-4" aria-hidden />}
        {t("rfqs.requestApproval")}
      </button>
    </Card>
  );
}
