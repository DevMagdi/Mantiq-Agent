import {
  Activity,
  AudioLines,
  Inbox,
  MessagesSquare,
  BarChart3,
  BookOpen,
  Calculator,
  Landmark,
  CheckSquare,
  ClipboardList,
  Factory,
  Wallet,
  LayoutDashboard,
  PackageCheck,
  ScrollText,
  Settings,
  Sparkles,
  Truck,
  Users,
  type LucideIcon,
} from "lucide-react";
import { useEffect, useState } from "react";
import { PERM } from "./permissions";

export type NavItem = { to: string; key: string; icon: LucideIcon; permission: string };
export type NavGroup = { id: string; labelKey: string; items: NavItem[] };

/**
 * Groups that vanish completely when a capability is off for this deployment.
 *
 * `accounting` is not a permission a pilot user lacks — it is a module the API does not serve at
 * all when ACCOUNTING_ENABLED=false, and the backend strips its permissions. Filtering here too keeps
 * the sidebar honest even if a stale capability is ever cached in the browser.
 */
export const HIDDEN_GROUPS: Record<string, string> = { accounting: PERM.accountingRead };

/** Grouped so a newcomer reads the product as three jobs: buy, receive, measure. */
export const NAV_GROUPS: NavGroup[] = [
  {
    id: "overview",
    labelKey: "nav.groups.overview",
    items: [
      { to: "/", key: "dashboard", icon: LayoutDashboard, permission: PERM.reportRead },
      { to: "/requests", key: "requests", icon: ClipboardList, permission: PERM.prRead },
    ],
  },
  {
    id: "sourcing",
    labelKey: "nav.groups.sourcing",
    items: [
      { to: "/rfqs", key: "rfqs", icon: Factory, permission: PERM.rfqRead },
      { to: "/approvals", key: "approvals", icon: CheckSquare, permission: PERM.approvalRead },
      { to: "/budgets", key: "budgets", icon: Wallet, permission: PERM.budgetRead },
    ],
  },
  {
    id: "fulfilment",
    labelKey: "nav.groups.fulfilment",
    items: [
      { to: "/purchase-orders", key: "purchaseOrders", icon: PackageCheck, permission: PERM.poRead },
      { to: "/suppliers", key: "suppliers", icon: Truck, permission: PERM.supplierRead },
    ],
  },
  {
    id: "accounting",
    labelKey: "nav.groups.accounting",
    items: [
      { to: "/accounting", key: "journal", icon: BookOpen, permission: PERM.accountingRead },
      { to: "/accounting/reports", key: "costs", icon: Calculator, permission: PERM.costRead },
      { to: "/accounting/setup", key: "accountingSetup", icon: Landmark, permission: PERM.accountingRead },
    ],
  },
  {
    id: "communication",
    labelKey: "nav.groups.communication",
    items: [
      { to: "/inbox", key: "inbox", icon: Inbox, permission: PERM.inboxRead },
      { to: "/templates", key: "templates", icon: MessagesSquare, permission: PERM.rfqRead },
      { to: "/voice", key: "voiceCalls", icon: AudioLines, permission: PERM.voiceCall },
    ],
  },
  {
    id: "insight",
    labelKey: "nav.groups.insight",
    items: [
      { to: "/analytics", key: "analytics", icon: BarChart3, permission: PERM.reportRead },
      // The audit trail and the agent activity feed are two different records: one is what people
      // changed, the other is what the assistant did. Both are `audit:read`, so both sit here.
      { to: "/audit", key: "audit", icon: ScrollText, permission: PERM.auditRead },
      { to: "/activity", key: "agents", icon: Activity, permission: PERM.auditRead },
      { to: "/assistant", key: "assistant", icon: Sparkles, permission: PERM.assistantUse },
      { to: "/admin", key: "admin", icon: Users, permission: PERM.adminUsers },
      { to: "/settings", key: "settings", icon: Settings, permission: PERM.settingsRead },
    ],
  },
];

const COLLAPSE_KEY = "procureai.sidebar";

/** Collapsed state persists locally; it is a UI preference, not a tenant setting. */
export function useSidebarCollapsed() {
  const [collapsed, setCollapsed] = useState(() => localStorage.getItem(COLLAPSE_KEY) === "collapsed");
  useEffect(() => {
    localStorage.setItem(COLLAPSE_KEY, collapsed ? "collapsed" : "expanded");
  }, [collapsed]);
  return { collapsed, toggle: () => setCollapsed((value) => !value) };
}
