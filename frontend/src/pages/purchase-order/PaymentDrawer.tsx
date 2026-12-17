import { useMutation } from "@tanstack/react-query";
import { Banknote } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Drawer, InlineError, Spinner, useToast } from "@/components/ui";
import { api, errorMessage } from "@/lib/api";
import { money } from "@/lib/format";
import type { AppLang } from "@/i18n";
import type { SupplierInvoice } from "@/lib/types";

export function PaymentDrawer({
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
  const suggestion = invoice?.payment_suggestion;
  const [amount, setAmount] = useState("");
  const [method, setMethod] = useState("");
  const [reference, setReference] = useState("");
  const [note, setNote] = useState("");

  const effectiveAmount = amount || invoice?.outstanding || "0";
  const effectiveMethod = method || suggestion?.method || "bank_transfer";
  const currency = invoice?.currency ?? "EGP";
  // What is about to be booked, in the invoice's own currency. A bare number here is a number the
  // user cannot check.
  const outstandingAmount = Number(invoice?.outstanding ?? 0);
  const typedAmount = Number(effectiveAmount);
  // The service refuses only above outstanding + 0.01 (invoicing.py), a cent of tolerance for
  // decimal noise. The form sits on the same line rather than a cent inside it, so it never refuses
  // something the API would accept.
  const amountProblem =
    !Number.isFinite(typedAmount) || typedAmount <= 0
      ? t("purchaseOrders.payment.amountInvalid")
      : outstandingAmount > 0 && typedAmount > outstandingAmount + 0.01
        ? t("purchaseOrders.payment.amountOverOutstanding")
        : null;

  const pay = useMutation({
    mutationFn: () =>
      api.post(`/api/v1/invoices/${invoice?.id}/payments`, {
        amount: effectiveAmount,
        method: effectiveMethod,
        reference,
        note,
      }),
    onSuccess: async () => {
      setAmount("");
      setReference("");
      setNote("");
      await onDone();
    },
    onError: (error) => toast.push(errorMessage(error), "danger"),
  });

  return (
    <Drawer
      open={Boolean(invoice)}
      onClose={onClose}
      title={`${t("purchaseOrders.payment.recordTitle")} · ${invoice?.number ?? ""}`}
      description={t("purchaseOrders.payment.recordHint")}
      footer={
        <div className="flex justify-end gap-2">
          <button type="button" className="btn-ghost" onClick={onClose}>
            {t("common.cancel")}
          </button>
          <button
            type="button"
            className="btn-primary"
            onClick={() => pay.mutate()}
            disabled={pay.isPending || !reference.trim() || Boolean(amountProblem)}
          >
            {pay.isPending ? <Spinner /> : <Banknote className="size-4" aria-hidden />}
            {t("purchaseOrders.payment.submit")}
          </button>
        </div>
      }
    >
      <div className="space-y-3">
        {suggestion?.method ? (
          <div className="rounded-md border border-line bg-surface-raised/50 px-3 py-2">
            <p className="text-2xs font-semibold text-ink">
              {t("purchaseOrders.payment.title")}:{" "}
              {(lang === "ar" ? suggestion.method_label_ar : suggestion.method_label_en) ?? suggestion.method} ·{" "}
              {suggestion.terms}
            </p>
            <ul className="mt-1 space-y-0.5">
              {(suggestion.reasons ?? []).map((reason) => (
                <li key={reason.code} className="text-2xs text-ink-muted">
                  {lang === "ar" ? reason.text_ar : reason.text_en}
                </li>
              ))}
            </ul>
          </div>
        ) : null}
        <label className="block">
          <span className="label">{t("purchaseOrders.payment.amountDue")}</span>
          <div className="flex items-center gap-2">
            <input
              className="input tabular"
              inputMode="decimal"
              value={effectiveAmount}
              onChange={(event) => setAmount(event.target.value)}
              /* The label around this field also carries the outstanding hint, so the field needs
                 its own name rather than a name assembled from both. */
              aria-label={t("purchaseOrders.payment.amountDue")}
              aria-invalid={Boolean(amountProblem)}
              aria-describedby={amountProblem ? "payment-amount-error" : undefined}
            />
            <span className="shrink-0 rounded-md border border-line bg-surface-raised px-2 py-1 text-2xs font-semibold text-ink-muted">
              {currency}
            </span>
          </div>
          {amountProblem ? (
            <span id="payment-amount-error">
              <InlineError message={amountProblem} />
            </span>
          ) : (
            <span className="mt-1 block text-2xs text-ink-subtle">
              {t("purchaseOrders.payment.amountDue")}: {money(invoice?.outstanding ?? "0", currency, lang)}
            </span>
          )}
        </label>
        <label className="block">
          <span className="label">{t("purchaseOrders.payment.method")}</span>
          <select className="input" value={effectiveMethod} onChange={(event) => setMethod(event.target.value)}>
            {["bank_transfer", "swift_wire", "letter_of_credit", "cheque"].map((option) => (
              <option key={option} value={option}>
                {t(`purchaseOrders.payment.methods.${option}`, { defaultValue: option.replaceAll("_", " ") })}
              </option>
            ))}
          </select>
        </label>
        <label className="block">
          <span className="label">{t("purchaseOrders.payment.reference")}</span>
          <input className="input" value={reference} onChange={(event) => setReference(event.target.value)} />
        </label>
        <label className="block">
          <span className="label">{t("common.notes")}</span>
          <textarea className="input min-h-20" value={note} onChange={(event) => setNote(event.target.value)} />
        </label>
      </div>
    </Drawer>
  );
}
