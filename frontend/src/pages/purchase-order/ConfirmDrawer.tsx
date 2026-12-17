import { useMutation } from "@tanstack/react-query";
import { CheckCircle2 } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Drawer, Spinner, useToast } from "@/components/ui";
import { api, errorMessage } from "@/lib/api";
import type { GoodsReceipt } from "@/lib/types";

export function ConfirmDrawer({
  receipt,
  onClose,
  onDone,
}: {
  receipt: GoodsReceipt | null;
  onClose: () => void;
  onDone: (message: string) => Promise<void>;
}) {
  const { t } = useTranslation();
  const toast = useToast();
  const [checks, setChecks] = useState({ quantity_ok: true, quality_ok: true, spec_ok: true, documents_ok: false });
  const [comment, setComment] = useState("");

  const decide = useMutation({
    mutationFn: (decision: "confirm" | "reject") =>
      api.post(`/api/v1/receipts/${receipt?.id}/confirm`, { decision, ...checks, comment }),
    onSuccess: async (_data, decision) => {
      setComment("");
      await onDone(decision === "confirm" ? t("purchaseOrders.toast.confirmed") : t("purchaseOrders.toast.rejected"));
    },
    onError: (error) => toast.push(errorMessage(error), "danger"),
  });

  return (
    <Drawer
      open={Boolean(receipt)}
      onClose={onClose}
      title={`${t("purchaseOrders.actions.confirm")} · ${receipt?.code ?? ""}`}
      description={t("purchaseOrders.receipts.confirmationNote")}
      footer={
        <div className="flex justify-end gap-2">
          <button type="button" className="btn-ghost" onClick={onClose}>
            {t("common.cancel")}
          </button>
          <button
            type="button"
            className="btn-danger"
            onClick={() => decide.mutate("reject")}
            disabled={decide.isPending || !comment.trim()}
          >
            {t("purchaseOrders.actions.reject")}
          </button>
          <button type="button" className="btn-primary" onClick={() => decide.mutate("confirm")} disabled={decide.isPending}>
            {decide.isPending ? <Spinner /> : <CheckCircle2 className="size-4" aria-hidden />}
            {t("purchaseOrders.actions.confirm")}
          </button>
        </div>
      }
    >
      <div className="space-y-3">
        {(
          [
            ["quantity_ok", t("purchaseOrders.receipts.checks.quantity")],
            ["quality_ok", t("purchaseOrders.receipts.checks.quality")],
            ["spec_ok", t("purchaseOrders.receipts.checks.spec")],
            ["documents_ok", t("purchaseOrders.receipts.checks.documents")],
          ] as const
        ).map(([key, label]) => (
          <label key={key} className="flex items-center gap-2 text-sm text-ink">
            <input
              type="checkbox"
              className="size-4 accent-[color:var(--gold)]"
              checked={checks[key]}
              onChange={(event) => setChecks({ ...checks, [key]: event.target.checked })}
            />
            {label}
          </label>
        ))}
        <label className="block">
          <span className="label">{t("purchaseOrders.receipts.comment")}</span>
          <textarea
            className="input min-h-24"
            value={comment}
            onChange={(event) => setComment(event.target.value)}
            placeholder={t("purchaseOrders.receipts.comment")}
          />
        </label>
      </div>
    </Drawer>
  );
}
