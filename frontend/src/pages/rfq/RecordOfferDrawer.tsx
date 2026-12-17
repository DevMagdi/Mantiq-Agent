import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Drawer, Spinner } from "@/components/ui";
import { api, errorMessage } from "@/lib/api";
import { money } from "@/lib/format";
import type { AppLang } from "@/i18n";
import type { RFQDetail } from "@/lib/types";

/**
 * Record an offer a buyer already has: the supplier rang with a price, or the quote came into a
 * mailbox nobody has connected. It posts the same facts the parsing pipeline produces from a
 * supplier's reply - a price per RFQ line, a currency, a lead time - and the API applies the same
 * rules, so a hand-recorded offer lands in the comparison beside the parsed ones.
 *
 * A line left blank is a line this supplier did not quote, which is normal (the bearings house does
 * not sell rebar) and is shown as an empty cell rather than filled with somebody else's price.
 */
export function RecordOfferDrawer({
  rfq,
  open,
  onClose,
  onRecorded,
}: {
  rfq: RFQDetail;
  open: boolean;
  onClose: () => void;
  onRecorded: () => Promise<void> | void;
}) {
  const { t, i18n } = useTranslation();
  const lang = (i18n.language === "ar" ? "ar" : "en") as AppLang;
  const [supplierId, setSupplierId] = useState("");
  const [prices, setPrices] = useState<Record<string, string>>({});
  const [currency, setCurrency] = useState(rfq.currency);
  const [incoterm, setIncoterm] = useState(rfq.incoterm);
  const [paymentTerms, setPaymentTerms] = useState(rfq.payment_terms);
  const [leadTime, setLeadTime] = useState("");
  const [validityDays, setValidityDays] = useState("30");
  const [notes, setNotes] = useState("");
  const [taxNo, setTaxNo] = useState("");
  const [registryNo, setRegistryNo] = useState("");
  const [error, setError] = useState("");

  // An offer belongs to an invitation, so the picker offers only suppliers this RFQ was sent to who
  // have not answered yet: recording a second offer for the same supplier is a negotiation round.
  const answered = new Set(rfq.offers.map((offer) => offer.supplier_id));
  const candidates = rfq.suppliers.filter((supplier) => !answered.has(supplier.supplier_id));
  const chosenSupplier = candidates.find((supplier) => supplier.supplier_id === supplierId);
  const quoted = Object.entries(prices).filter(([, value]) => value.trim() !== "");
  const canSubmit = supplierId !== "" && quoted.length > 0 && !Number.isNaN(Number(quoted[0]?.[1]));

  const record = useMutation({
    mutationFn: () =>
      api.post(`/api/v1/rfqs/${rfq.id}/offers`, {
        supplier_id: supplierId,
        lines: quoted.map(([rfqLineId, unitPrice]) => ({ rfq_line_id: rfqLineId, unit_price: unitPrice })),
        currency: currency || undefined,
        incoterm: incoterm || undefined,
        payment_terms: paymentTerms || undefined,
        lead_time_days: leadTime === "" ? undefined : Number(leadTime),
        validity_days: validityDays === "" ? undefined : Number(validityDays),
        notes,
        // The numbers a buyer reads off the quote. A supplier already on record carries them; a
        // number typed here that contradicts that record is refused by the API rather than stored.
        tax_registration_no: taxNo.trim() === "" ? undefined : taxNo.trim(),
        commercial_registry_no: registryNo.trim() === "" ? undefined : registryNo.trim(),
      }),
    onSuccess: async () => {
      setSupplierId("");
      setPrices({});
      setNotes("");
      setTaxNo("");
      setRegistryNo("");
      setError("");
      await onRecorded();
      onClose();
    },
    onError: (err) => setError(errorMessage(err)),
  });

  return (
    <Drawer
      open={open}
      onClose={onClose}
      title={t("rfqs.recordOffer")}
      description={t("rfqs.recordOfferHint")}
      footer={
        <div className="flex justify-end gap-2">
          <button type="button" className="btn-ghost" onClick={onClose}>
            {t("common.cancel")}
          </button>
          <button
            type="button"
            className="btn-primary"
            disabled={!canSubmit || record.isPending}
            onClick={() => {
              setError("");
              record.mutate();
            }}
          >
            {record.isPending ? <Spinner /> : null}
            {t("common.save")}
          </button>
        </div>
      }
    >
      <div className="space-y-4">
        <div>
          <label className="label" htmlFor="offer-supplier">
            {t("rfqs.recordOfferSupplier")}
          </label>
          <select
            id="offer-supplier"
            className="input"
            value={supplierId}
            onChange={(event) => setSupplierId(event.target.value)}
          >
            <option value="">—</option>
            {candidates.map((supplier) => (
              <option key={supplier.supplier_id} value={supplier.supplier_id}>
                {lang === "ar" && supplier.name_ar ? supplier.name_ar : supplier.name}
              </option>
            ))}
          </select>
          {candidates.length === 0 ? (
            <p className="mt-1 text-2xs text-[color:var(--warn-ink)]">{t("rfqs.recordOfferNoSupplier")}</p>
          ) : null}
        </div>

        {/* The numbers a quote carries on its letterhead. A supplier on record already has them, so
            they are shown rather than asked for; a firm whose record is missing them gets them here,
            once, from the quote that carried them. */}
        <div className="grid grid-cols-2 gap-3">
          <div>
            <label className="label" htmlFor="offer-tax-no">
              {t("rfqs.recordOfferTaxNo")}
            </label>
            <input
              id="offer-tax-no"
              className="input tabular"
              inputMode="numeric"
              placeholder={chosenSupplier?.tax_registration_no ?? "123-456-789"}
              disabled={Boolean(chosenSupplier?.tax_registration_no)}
              value={chosenSupplier?.tax_registration_no ?? taxNo}
              onChange={(event) => setTaxNo(event.target.value)}
            />
          </div>
          <div>
            <label className="label" htmlFor="offer-registry-no">
              {t("rfqs.recordOfferRegistryNo")}
            </label>
            <input
              id="offer-registry-no"
              className="input tabular"
              inputMode="numeric"
              placeholder={chosenSupplier?.commercial_registry_no ?? "1234567"}
              disabled={Boolean(chosenSupplier?.commercial_registry_no)}
              value={chosenSupplier?.commercial_registry_no ?? registryNo}
              onChange={(event) => setRegistryNo(event.target.value)}
            />
          </div>
        </div>

        <div>
          <p className="label">{t("rfqs.recordOfferPrices")}</p>
          <div className="space-y-2 rounded-md border border-line p-2">
            {rfq.lines.map((line) => {
              const value = prices[line.id] ?? "";
              const total = value.trim() === "" ? null : Number(value) * Number(line.quantity);
              return (
                <div key={line.id} className="flex items-end gap-2">
                  <div className="min-w-0 flex-1">
                    <p className="truncate text-xs text-ink">{`${line.line_no}. ${line.description}`}</p>
                    <p className="text-2xs text-ink-subtle">{`${line.quantity} ${line.uom}`}</p>
                  </div>
                  <input
                    aria-label={`${t("rfqs.recordOfferPrice")} ${line.line_no}`}
                    className="input w-32 tabular"
                    inputMode="decimal"
                    placeholder={t("rfqs.recordOfferNotQuoted")}
                    value={value}
                    onChange={(event) => setPrices((current) => ({ ...current, [line.id]: event.target.value }))}
                  />
                  <span className="w-28 text-end text-2xs tabular text-ink-subtle">
                    {total === null || !Number.isFinite(total) ? "—" : money(total, currency || rfq.currency, lang)}
                  </span>
                </div>
              );
            })}
          </div>
        </div>

        <div className="grid grid-cols-2 gap-3">
          <div>
            <label className="label" htmlFor="offer-currency">
              {t("common.currency")}
            </label>
            <input
              id="offer-currency"
              className="input uppercase"
              maxLength={3}
              value={currency}
              onChange={(event) => setCurrency(event.target.value.toUpperCase())}
            />
          </div>
          <div>
            <label className="label" htmlFor="offer-incoterm">
              {t("publicForm.incoterm")}
            </label>
            <input
              id="offer-incoterm"
              className="input uppercase"
              maxLength={3}
              value={incoterm}
              onChange={(event) => setIncoterm(event.target.value.toUpperCase())}
            />
          </div>
          <div>
            <label className="label" htmlFor="offer-lead">
              {t("rfqs.leadTime")}
            </label>
            <input
              id="offer-lead"
              type="number"
              min={0}
              className="input tabular"
              value={leadTime}
              onChange={(event) => setLeadTime(event.target.value)}
            />
          </div>
          <div>
            <label className="label" htmlFor="offer-validity">
              {t("rfqs.recordOfferValidityDays")}
            </label>
            <input
              id="offer-validity"
              type="number"
              min={1}
              max={365}
              className="input tabular"
              value={validityDays}
              onChange={(event) => setValidityDays(event.target.value)}
            />
          </div>
        </div>

        <div>
          <label className="label" htmlFor="offer-terms">
            {t("publicForm.payment")}
          </label>
          <input
            id="offer-terms"
            className="input"
            value={paymentTerms}
            onChange={(event) => setPaymentTerms(event.target.value)}
          />
        </div>

        <div>
          <label className="label" htmlFor="offer-notes">
            {t("common.notes")}
          </label>
          <textarea
            id="offer-notes"
            className="input min-h-20"
            maxLength={2000}
            placeholder={t("rfqs.recordOfferSource")}
            value={notes}
            onChange={(event) => setNotes(event.target.value)}
          />
        </div>

        {error ? (
          <p role="alert" className="text-sm text-[color:var(--danger-ink)]">
            {error}
          </p>
        ) : null}
      </div>
    </Drawer>
  );
}
