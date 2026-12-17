import { useMutation } from "@tanstack/react-query";
import { ShieldCheck } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Drawer, Spinner, StatusChip, useToast } from "@/components/ui";
import { api, errorMessage } from "@/lib/api";
import { money } from "@/lib/format";
import type { AppLang } from "@/i18n";
import type { SupplierInvoice } from "@/lib/types";

export function ApproveDrawer({
  invoice,
  onClose,
  onDone,
}: {
  invoice: SupplierInvoice | null;
  onClose: () => void;
  onDone: () => Promise<void>;
}) {
  const { t, i18n } = useTranslation();
  const lang = (i18n.language === "ar" ? "ar" : "en") as AppLang;
  const toast = useToast();
  const [comment, setComment] = useState("");
  const [override, setOverride] = useState("");
  const needsOverride = invoice?.match_result?.can_approve === false;

  const approve = useMutation({
    mutationFn: () =>
      api.post(`/api/v1/invoices/${invoice?.id}/approve`, { comment, override_reason: override }),
    onSuccess: async () => {
      setComment("");
      setOverride("");
      await onDone();
    },
    onError: (error) => toast.push(errorMessage(error), "danger"),
  });

  return (
    <Drawer
      open={Boolean(invoice)}
      onClose={onClose}
      title={`${t("purchaseOrders.invoices.approveTitle")} · ${invoice?.number ?? ""}`}
      description={t("purchaseOrders.invoices.approveHint")}
      footer={
        <div className="flex justify-end gap-2">
          <button type="button" className="btn-ghost" onClick={onClose}>
            {t("common.cancel")}
          </button>
          <button
            type="button"
            className="btn-primary"
            onClick={() => approve.mutate()}
            disabled={approve.isPending || (needsOverride && !override.trim())}
          >
            {approve.isPending ? <Spinner /> : <ShieldCheck className="size-4" aria-hidden />}
            {t("purchaseOrders.actions.approveInvoice")}
          </button>
        </div>
      }
    >
      <div className="space-y-3">
        <p className="text-sm text-ink">
          {money(invoice?.outstanding ?? "0", invoice?.currency ?? "EGP", lang)} ·{" "}
          <StatusChip status={invoice?.status ?? "pending"} />
        </p>
        {needsOverride ? (
          <label className="block">
            <span className="label">{t("purchaseOrders.invoices.override")}</span>
            <textarea
              className="input min-h-20"
              value={override}
              onChange={(event) => setOverride(event.target.value)}
              placeholder={t("purchaseOrders.invoices.overrideHint")}
            />
            <span className="mt-1 block text-2xs text-ink-subtle">{t("purchaseOrders.invoices.overrideHint")}</span>
          </label>
        ) : null}
        <label className="block">
          <span className="label">{t("common.notes")}</span>
          <textarea className="input min-h-20" value={comment} onChange={(event) => setComment(event.target.value)} />
        </label>
        <p className="rounded-md border border-line bg-surface-raised/50 px-3 py-2 text-2xs text-ink-muted">
          {t("purchaseOrders.payment.human")}
        </p>
      </div>
    </Drawer>
  );
}
