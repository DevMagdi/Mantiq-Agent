import { useMutation } from "@tanstack/react-query";
import { ShieldAlert } from "lucide-react";
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Drawer, Spinner, useToast } from "@/components/ui";
import { api } from "@/lib/api";
import { budgetErrorMessage } from "@/lib/budget";
import { money } from "@/lib/format";
import type { AppLang } from "@/i18n";
import type { Budget, BudgetOverride } from "@/lib/types";

const DOCUMENT_TYPES = ["requisition", "purchase_order", "award"] as const;
const MIN_REASON = 10;

/**
 * Granting an override is a deliberate act, not a one-click bypass.
 *
 * The drawer states the consequence before anything is typed, names the one document the grant
 * applies to, requires a ceiling and a written reason, and will not submit until the reason is long
 * enough to be a reason. What it writes is recorded under the signed-in user and stays visible on the
 * budget afterwards.
 */
export function BudgetOverrideDrawer({
  open,
  onClose,
  budget,
  onGranted,
}: {
  open: boolean;
  onClose: () => void;
  budget: Budget;
  onGranted: () => void;
}) {
  const { t, i18n } = useTranslation();
  const lang = (i18n.language === "ar" ? "ar" : "en") as AppLang;
  const toast = useToast();

  const [refType, setRefType] = useState<(typeof DOCUMENT_TYPES)[number]>("requisition");
  const [refId, setRefId] = useState("");
  const [amount, setAmount] = useState("");
  const [reason, setReason] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    if (!open) return;
    setRefType("requisition");
    setRefId("");
    setAmount("");
    setReason("");
    setError("");
  }, [open]);

  const reasonOk = reason.trim().length >= MIN_REASON;
  const ready = refId.trim().length > 0 && amount !== "" && Number(amount) > 0 && reasonOk;

  const mutation = useMutation({
    mutationFn: () =>
      api.post<BudgetOverride>(`/api/v1/budgets/${budget.id}/overrides`, {
        ref_type: refType,
        ref_id: refId.trim(),
        amount,
        reason: reason.trim(),
      }),
    onSuccess: () => {
      toast.push(t("budgets.override.granted"), "info");
      onGranted();
      onClose();
    },
    onError: (err) => setError(budgetErrorMessage(err, t)),
  });

  return (
    <Drawer
      open={open}
      onClose={onClose}
      title={t("budgets.override.title")}
      description={t("budgets.override.subtitle")}
      width="max-w-lg"
      footer={
        <div className="flex items-center justify-end gap-2">
          <button type="button" className="btn-ghost" onClick={onClose}>{t("budgets.override.cancel")}</button>
          <button
            type="button"
            className="btn-danger"
            disabled={!ready || mutation.isPending}
            onClick={() => { setError(""); mutation.mutate(); }}
          >
            {mutation.isPending ? <Spinner /> : <ShieldAlert className="size-4" aria-hidden />}
            {t("budgets.override.confirm")}
          </button>
        </div>
      }
    >
      <div className="space-y-3">
        <div className="flex items-start gap-2 rounded-md border border-[color:var(--warn)]/40 bg-[color:var(--warn)]/10 px-3 py-2 text-2xs text-[color:var(--warn-ink)]">
          <ShieldAlert className="mt-0.5 size-3.5 shrink-0" aria-hidden />
          <span>{t("budgets.override.warning")}</span>
        </div>

        <div className="rounded-md border border-line bg-surface-raised/40 px-3 py-2 text-2xs text-ink-muted">
          <span className="font-mono text-ink">{budget.code}</span> ·{" "}
          {money(budget.state.available, budget.state.currency, lang)} {t("budgets.detail.available")}
        </div>

        <div className="grid grid-cols-2 gap-3">
          <div>
            <label className="label" htmlFor="override-type">{t("budgets.override.documentType")}</label>
            <select
              id="override-type"
              className="input"
              value={refType}
              onChange={(event) => setRefType(event.target.value as (typeof DOCUMENT_TYPES)[number])}
            >
              {DOCUMENT_TYPES.map((value) => (
                <option key={value} value={value}>{t(`budgets.refTypes.${value}`)}</option>
              ))}
            </select>
          </div>
          <div>
            <label className="label" htmlFor="override-amount">{t("budgets.override.amount")}</label>
            <input
              id="override-amount"
              className="input tabular"
              inputMode="decimal"
              value={amount}
              onChange={(event) => setAmount(event.target.value)}
            />
            <p className="mt-1 text-2xs text-ink-subtle">
              {t("budgets.override.amountHint", { currency: budget.state.currency })}
            </p>
          </div>
        </div>

        <div>
          <label className="label" htmlFor="override-ref">{t("budgets.override.documentId")}</label>
          <input
            id="override-ref"
            className="input font-mono text-xs"
            value={refId}
            onChange={(event) => setRefId(event.target.value)}
          />
          <p className="mt-1 text-2xs text-ink-subtle">{t("budgets.override.documentIdHint")}</p>
        </div>

        <div>
          <label className="label" htmlFor="override-reason">{t("budgets.override.reason")}</label>
          <textarea
            id="override-reason"
            className="input min-h-24"
            value={reason}
            aria-describedby="override-reason-hint"
            onChange={(event) => setReason(event.target.value)}
          />
          <p
            id="override-reason-hint"
            className={reason.length > 0 && !reasonOk ? "mt-1 text-2xs text-[color:var(--warn-ink)]" : "mt-1 text-2xs text-ink-subtle"}
          >
            {reason.length > 0 && !reasonOk ? t("budgets.override.reasonTooShort") : t("budgets.override.reasonHint")}
          </p>
        </div>

        {error ? (
          <p role="alert" className="rounded-md border border-[color:var(--danger)]/40 bg-[color:var(--danger)]/10 px-3 py-2 text-2xs text-[color:var(--danger-ink)]">
            {error}
          </p>
        ) : null}
      </div>
    </Drawer>
  );
}
