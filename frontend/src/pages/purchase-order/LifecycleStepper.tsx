import { Check } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Card, cn } from "@/components/ui";
import type { PurchaseOrderDetail } from "@/lib/types";
import { STEPS } from "./shared";

export function LifecycleStepper({ po, activeStep }: { po: PurchaseOrderDetail; activeStep: number }) {
  const { t } = useTranslation();
  return (
    <Card className="px-4 py-3">
      <ol className="flex flex-wrap items-center gap-x-2 gap-y-2">
        {STEPS.map((step, index) => {
          const done = index <= activeStep;
          const current = index === activeStep;
          return (
            <li key={step} className="flex items-center gap-2">
              <span
                className={cn(
                  "stepper-dot",
                  done
                    ? "border-gold/60 bg-gold/15 text-[color:var(--gold-300)]"
                    : "border-line bg-surface-raised text-ink-subtle",
                  current && "ring-2 ring-[color:var(--focus-ring)]",
                )}
                aria-current={current ? "step" : undefined}
              >
                {done ? <Check className="size-3.5" aria-hidden /> : index + 1}
              </span>
              <span className={cn("text-2xs", done ? "text-ink" : "text-ink-subtle")}>
                {t(`purchaseOrders.steps.${step}`)}
              </span>
              {index < STEPS.length - 1 ? (
                <span className={cn("h-px w-6", index < activeStep ? "bg-gold/50" : "bg-line")} aria-hidden />
              ) : null}
            </li>
          );
        })}
        <li className="ms-auto text-2xs text-ink-subtle">
          {po.next_status ? `${t("common.next")}: ${t(`purchaseOrders.statuses.${po.next_status}`)}` : null}
        </li>
      </ol>
    </Card>
  );
}
