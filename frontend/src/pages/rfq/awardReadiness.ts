import type { Comparison, Offer, RFQDetail } from "@/lib/types";

/**
 * Whether the RFQ Details screen may claim the request is ready to be awarded.
 *
 * «جاهز للترسية» is a statement about the state of the RFQ, not a label on a shortcut, so every
 * condition that would make it untrue is decided here rather than at the click. The action itself
 * only moves the buyer to the comparison matrix: the approval chain starts from that tab's own
 * Request approval, and nothing on this path talks to the approval service.
 *
 * The statuses are an allowlist on purpose. A denylist of the terminal ones reads as "ready" for any
 * status the backend adds later, and the failure that matters is a false claim, not a missing
 * shortcut - the comparison tab is still one click away.
 */
const AWARDABLE_STATUSES: ReadonlySet<string> = new Set<RFQDetail["status"]>([
  "draft",
  "sent",
  "replied",
  "negotiating",
]);

export type AwardBlocker =
  /** The caller cannot start the approval chain, so the claim would be false for them. */
  | "not-permitted"
  /** An offer is already marked selected: the award has been recorded. */
  | "awarded"
  /** Closed: awarded, or closed by hand. Either way there is nothing left to award. */
  | "closed"
  | "cancelled"
  | "expired"
  /** No supplier has answered, so there is nothing to compare or award. */
  | "no-offers"
  /** Every quote that came back was rejected, so the matrix has columns but nothing to award. */
  | "rejected-only"
  /** A price is below the confidence threshold: the matrix itself says verify before awarding. */
  | "low-confidence"
  /** The comparison has not answered yet, so the screen cannot know. */
  | "unknown";

export type AwardFacts = {
  status: RFQDetail["status"];
  /** The offers the comparison put on screen: the same list the approval bar is fed. */
  comparison?: Pick<Comparison, "columns" | "blocked_for_low_confidence">;
  comparisonLoading: boolean;
  /** The RFQ's own offers, where a recorded award shows up as `selected`. */
  offers: Pick<Offer, "status">[];
  /** The permissions the request-approval endpoint requires, held by this user. */
  canRequestApproval: boolean;
};

/** The reason not to show the action, or null when the RFQ really is ready to award. */
export function awardBlocker(facts: AwardFacts): AwardBlocker | null {
  if (!facts.canRequestApproval) return "not-permitted";
  if (facts.offers.some((offer) => offer.status === "selected")) return "awarded";
  if (facts.status === "cancelled") return "cancelled";
  if (facts.status === "expired") return "expired";
  if (facts.status === "closed") return "closed";
  if (!AWARDABLE_STATUSES.has(facts.status)) return "closed";
  if (facts.comparisonLoading || !facts.comparison) return "unknown";
  const { columns } = facts.comparison;
  if (columns.length === 0) return "no-offers";
  // The matrix keeps a rejected quote as a column so the decision that excluded it stays visible.
  // A matrix of nothing but rejected quotes is not an award waiting to happen.
  if (columns.every((column) => column.status === "rejected")) return "rejected-only";
  // The matrix says so in the same frame: at least one quoted price is below the confidence
  // threshold, so a person has to verify the extraction before comparing or awarding. Claiming the
  // request is ready two lines above that is the product arguing with itself.
  if (facts.comparison.blocked_for_low_confidence) return "low-confidence";
  return null;
}
