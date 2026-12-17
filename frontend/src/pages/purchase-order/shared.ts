import { api, errorMessage } from "@/lib/api";
import type { PurchaseOrderDetail } from "@/lib/types";

export const STEPS = ["issued", "in_transit", "received", "confirmed", "closed"] as const;

/**
 * A download that fails is invisible: the browser just does nothing. Every document button goes
 * through here so a refused export says so instead of looking like a dead button.
 */
export function downloadOrReport(path: string, filename: string, report: (message: string) => void) {
  void api.download(path, filename).catch((error) => report(errorMessage(error)));
}

export function stepIndex(status: PurchaseOrderDetail["status"]): number {
  if (status === "partially_received") return 2;
  return STEPS.indexOf(status as (typeof STEPS)[number]);
}
