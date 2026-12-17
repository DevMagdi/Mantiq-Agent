/**
 * API payload types (mirror of the FastAPI response models that the UI consumes).
 *
 * Split by domain: each module holds one area's payloads, and this file re-exports all of them so
 * every existing `import type { ... } from "@/lib/types"` keeps working unchanged. The split is
 * structural only — the shapes, names and optionality are exactly as they were.
 */

export * from "./types/common";
export * from "./types/sourcing";
export * from "./types/requests";
export * from "./types/suppliers";
export * from "./types/governance";
export * from "./types/dashboard";
export * from "./types/extraction";
export * from "./types/integrations";
export * from "./types/public";
export * from "./types/purchase-orders";
export * from "./types/accounting";
export * from "./types/channels";
export * from "./types/budgets";
export * from "./types/admin";
