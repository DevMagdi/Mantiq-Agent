import { useIsFetching, useIsMutating } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";

/** How long a request may take before the screen admits it is waiting. */
const SLOW_AFTER_MS = 8_000;

/**
 * A quiet line that appears when the API has been busy for a while.
 *
 * The demo runs on a free instance that sleeps, so the first load after a quiet spell takes about a
 * minute. Before this the reader saw a skeleton with no explanation, which reads as a broken page.
 * The notice disappears by itself the moment the request lands: no reload, no button to press.
 */
export function SlowConnectionNotice() {
  const { t } = useTranslation();
  const busy = useIsFetching() + useIsMutating() > 0;
  const [slow, setSlow] = useState(false);

  useEffect(() => {
    if (!busy) {
      setSlow(false);
      return;
    }
    const timer = setTimeout(() => setSlow(true), SLOW_AFTER_MS);
    return () => clearTimeout(timer);
  }, [busy]);

  if (!slow) return null;
  return (
    <div
      role="status"
      aria-live="polite"
      className="mx-3 mt-3 rounded-md border border-line bg-surface-raised/70 px-3 py-2 text-xs text-ink-muted lg:mx-6"
    >
      {t("common.slowServer")}
    </div>
  );
}
