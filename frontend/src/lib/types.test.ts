import { readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

/**
 * The payload types live in `src/lib/types/` and are re-exported by `src/lib/types.ts`.
 *
 * The barrel is `export *`, and that has a sharp edge: when two modules export the same name, the
 * barrel silently drops it instead of failing, and the only symptom is an import somewhere reading
 * `undefined`. TypeScript cannot see the collision through the barrel either. These tests hold the
 * structure the split relies on: every module is re-exported, no name is exported twice, every
 * cross-module import names something that exists, and the set of names is exactly the 118 the
 * single-file version exported, so nothing was lost or quietly renamed in the move.
 */

const ROOT = join(process.cwd(), "src", "lib");
const TYPES_DIR = join(ROOT, "types");
const BARREL = join(ROOT, "types.ts");

const DECLARATION = /^export (?:type|interface) (\w+)/gm;
const REEXPORT = /^export \* from "\.\/types\/([\w-]+)";/gm;
// Single-line imports only. A multi-line `import type {` ... `} from "./x";` is not matched, so
// this guard examines nothing for that form; tsc is what catches a bad name there. Do not read
// more assurance into this test than it gives.
const CROSS_IMPORT = /^import type \{ ([^}]+) \} from "\.\/([\w-]+)";/gm;

/** The names the single-file `types.ts` exported before the split. Nothing may leave this list. */
const EXPECTED_NAMES = [
  "AdminUser", "AgentRun", "AgentStep", "ApiKey",
  "Approval", "ApprovalLimitRow", "AssistantAnswer", "AssistantSessionDetail",
  "AssistantSessionRow", "AssistantTurnView", "AuditPackageComponent", "AuditPackageEnvelope",
  "AuditPackageView", "Board", "Budget", "BudgetLedgerEntry",
  "BudgetLedgerKind", "BudgetLedgerPage", "BudgetOverride", "BudgetScope",
  "BudgetState", "BudgetStatus", "ChannelEventView", "ChannelLabel", "EnforcementState",
  "ChannelState", "Clarification", "Comparison", "ComparisonCell",
  "ComparisonColumn", "ComparisonRanking", "ComparisonRow", "CostCenter",
  "CostReport", "DashboardPayload", "DiscoveryCandidate", "DiscoveryJob",
  "EmailConfig", "EmailTestResult", "ExtractedField", "Extraction",
  "FeatureFlag", "GlAccount", "GoodsReceipt", "InboxList",
  "InboxMessage", "InboxThread", "InboxThreadDetail", "IntegrationField",
  "IntegrationFieldKind", "IntegrationItem", "IntegrationKind", "IntegrationProbe",
  "IntegrationProvider", "IntegrationStatus", "IntegrationsPayload", "JournalEntryView",
  "JournalLineView", "JournalList", "Kpis", "LedgerEntry",
  "Lifecycle", "LifecycleStage", "LoginResult", "MatchIssue",
  "MatchLine", "MatchResult", "MessageTemplateView", "NegotiationDraft",
  "NegotiationPolicy", "Notification", "NotificationFeed", "Offer",
  "PRLine", "PRStatus", "Page", "PaymentReason",
  "SupplierInvoiceMetric", "SupplierMetric", "SupplierOtifMetric", "SupplierQualityMetric",
  "SupplierReview", "SupplierScorecard",
  "CancellationObligations", "PoCancellation",
  "PaymentSuggestion", "PermissionInfo", "PoAccounting", "PoStatus",
  "PublicForm", "PublicPortal", "PurchaseOrderDetail", "PurchaseOrderLine",
  "PurchaseOrderSummary", "PurchaseRequest", "RFQDetail", "RFQLine",
  "RFQMessage", "RFQStatus", "RFQSummary", "RFQSupplierLink",
  "ReceiptLine", "Recommendation", "RequisitionCoding", "ResolvedChannel",
  "RfqChannelRow", "RfqChannels", "RoleCatalogueItem", "ScopeOptions",
  "Supplier", "SupplierAccountView", "SupplierBalance", "SupplierBalanceRow",
  "SupplierChannels", "SupplierInvoice", "TaxonomyCandidate", "TemplateLibrary",
  "Tenant", "TrialBalance", "Usage", "User",
  "VoiceCallDetail", "VoiceCallRow", "VoiceFeatures", "VoiceTurn",
  "EmailDeliveryState",
];

function moduleFiles(): string[] {
  return readdirSync(TYPES_DIR)
    .filter((name) => name.endsWith(".ts"))
    .map((name) => name.slice(0, -3))
    .sort();
}

function declarationsOf(source: string): string[] {
  return [...source.matchAll(DECLARATION)].map((match) => match[1] as string);
}

function readModules(): Map<string, { source: string; names: string[] }> {
  const modules = new Map<string, { source: string; names: string[] }>();
  for (const name of moduleFiles()) {
    const source = readFileSync(join(TYPES_DIR, `${name}.ts`), "utf-8");
    modules.set(name, { source, names: declarationsOf(source) });
  }
  return modules;
}

describe("the payload types are one barrel over per-domain modules", () => {
  it("re-exports every module in the directory, and only those", () => {
    const barrel = readFileSync(BARREL, "utf-8");
    const exported = [...barrel.matchAll(REEXPORT)].map((match) => match[1] as string);
    expect(exported.length).toBeGreaterThan(0);
    // A module file nobody re-exports is dead weight; a re-export with no file fails to resolve.
    expect([...exported].sort()).toEqual(moduleFiles());
    // Duplicate `export *` lines are harmless but mean someone edited the barrel by hand.
    expect(new Set(exported).size).toBe(exported.length);
  });

  it("exports every name exactly once across the modules", () => {
    const modules = readModules();
    const seen = new Map<string, string>();
    const collisions: string[] = [];
    for (const [module, { names }] of modules) {
      for (const name of names) {
        const other = seen.get(name);
        // `export *` drops a name two modules both export, silently. Never let that happen.
        if (other) collisions.push(`${name} (${other} and ${module})`);
        seen.set(name, module);
      }
    }
    expect(collisions).toEqual([]);
  });

  it("still exports exactly the names the single file did", () => {
    const modules = readModules();
    const names = [...modules.values()].flatMap((module) => module.names).sort();
    expect(names).toEqual([...EXPECTED_NAMES].sort());
  });

  it("every cross-module import names something the other module declares", () => {
    const modules = readModules();
    const broken: string[] = [];
    for (const [module, { source }] of modules) {
      for (const match of source.matchAll(CROSS_IMPORT)) {
        const imported = (match[1] as string)
          .split(",")
          .map((name) => name.trim())
          .filter(Boolean);
        const target = match[2] as string;
        const targetNames = modules.get(target)?.names ?? [];
        for (const name of imported) {
          if (!targetNames.includes(name)) broken.push(`${module} imports ${name} from ${target}`);
        }
      }
    }
    expect(broken).toEqual([]);
  });

  it("gives every module at least one declaration", () => {
    const modules = readModules();
    const empty = [...modules.entries()].filter(([, module]) => module.names.length === 0).map(([name]) => name);
    expect(empty).toEqual([]);
  });
});
