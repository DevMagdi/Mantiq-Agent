import { lazy, Suspense, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { Navigate, Route, Routes, useLocation } from "react-router-dom";
import { Shell } from "./components/Shell";
import { RequirePermission } from "./components/Guard";
import { PERM } from "./lib/permissions";
import { NAV_GROUPS } from "./lib/nav";
import i18n from "./i18n";
import { useAuth } from "./lib/session";
import { ErrorState } from "./components/ui";
import LoginPage from "./pages/LoginPage";
import DashboardPage from "./pages/DashboardPage";
import RequestsPage from "./pages/RequestsPage";
import RfqBoardPage from "./pages/RfqBoardPage";
import RfqDetailPage from "./pages/RfqDetailPage";
import ApprovalsPage from "./pages/ApprovalsPage";
import SuppliersPage from "./pages/SuppliersPage";
import ActivityPage from "./pages/ActivityPage";
import SettingsPage from "./pages/SettingsPage";
import InboxPage from "./pages/InboxPage";
import TemplatesPage from "./pages/TemplatesPage";
import BudgetsPage from "./pages/BudgetsPage";
import AdminPage from "./pages/AdminPage";
import VoiceCallsPage from "./pages/VoiceCallsPage";
import AssistantPage from "./pages/AssistantPage";
import PublicFormPage from "./pages/PublicFormPage";
import PublicPortalPage from "./pages/PublicPortalPage";
import NotFoundPage, { NotFoundContent } from "./pages/NotFoundPage";

// Charts, the post-award screens and the ledger are not on the first paint. They load when the
// route is opened so the shell stays small.
const PurchaseOrdersPage = lazy(() => import("./pages/PurchaseOrdersPage"));
const PurchaseOrderDetailPage = lazy(() => import("./pages/PurchaseOrderDetailPage"));
const JournalPage = lazy(() => import("./pages/JournalPage"));
const AccountingReportsPage = lazy(() => import("./pages/AccountingReportsPage"));
const AccountingSetupPage = lazy(() => import("./pages/AccountingSetupPage"));
const AnalyticsPage = lazy(() => import("./pages/AnalyticsPage"));
const AuditPage = lazy(() => import("./pages/AuditPage"));
const BudgetDetailPage = lazy(() => import("./pages/BudgetDetailPage"));

function Lazy({ children }: { children: ReactNode }) {
  return (
    <Suspense
      fallback={
        <div className="flex items-center gap-3 p-8 text-sm text-ink-muted">
          <span className="size-4 animate-spin rounded-full border-2 border-line border-t-gold" />
        </div>
      }
    >
      {children}
    </Suspense>
  );
}

/**
 * A screen that only exists when the deployment has the capability behind it.
 *
 * Accounting is a deployment-level switch, not a tenant permission: when it is off the API has no
 * accounting route at all, so the three screens must behave exactly like an unknown URL — the normal
 * 404 — instead of a permission panel or a "coming soon" placeholder. The flag arrives through the
 * existing capability mechanism (`/auth/me` → permissions), so one build serves both modes.
 */
function CapabilityRoute({ permission, children }: { permission: string; children: ReactNode }) {
  const { can } = useAuth();
  if (!can(permission)) return <NotFoundPage />;
  return <>{children}</>;
}

/**
 * Where a role lands when it opens the app.
 *
 * The dashboard is a spend screen, and it belongs to the roles that read spend. A role without it
 * used to arrive at "/" and be told it had no permission - the first thing a warehouse keeper saw
 * was a refusal. Each role now opens the first screen it actually owns, in the order the rail shows
 * them, so the layers are visible from the first click.
 */
function Home() {
  const { can } = useAuth();
  if (can(PERM.reportRead)) return <DashboardPage />;
  const first = NAV_GROUPS
    .flatMap((group) => group.items)
    .find((item) => item.to !== "/" && can(item.permission));
  if (!first) return <NotFoundPage />;
  return <Navigate to={first.to} replace />;
}

function Protected({ children }: { children: ReactNode }) {
  const { status, refreshUser } = useAuth();
  // Subscribed rather than read from the singleton: this panel is shown while the API is
  // unreachable, which is exactly when the user might switch language.
  const { t } = useTranslation();
  const location = useLocation();
  if (status === "loading") {
    return (
      <div className="flex min-h-screen items-center justify-center bg-surface">
        <div className="flex items-center gap-3 text-sm text-ink-muted">
          <span className="size-4 animate-spin rounded-full border-2 border-line border-t-gold" />
          {i18n.t("app.loading")}
        </div>
      </div>
    );
  }
  if (status === "anonymous") return <Navigate to="/login" replace state={{ from: location.pathname }} />;
  // The API could not answer. Say so and offer the retry; do not pretend the session ended, which
  // would send the user to a login screen that would succeed and drop them at the dashboard.
  if (status === "unavailable") {
    return (
      <div className="flex min-h-screen items-center justify-center bg-surface px-4">
        <div className="w-full max-w-lg">
          <ErrorState message={t("auth.unavailable")} onRetry={() => void refreshUser()} />
        </div>
      </div>
    );
  }
  return <>{children}</>;
}

export default function App() {
  return (
    <Routes>
      <Route path="/login" element={<LoginPage />} />
      {/* No-login supplier surfaces: token in the URL is the credential. */}
      <Route path="/form/:token" element={<PublicFormPage />} />
      <Route path="/portal/:token" element={<PublicPortalPage />} />
      <Route
        element={
          <Protected>
            <Shell />
          </Protected>
        }
      >
        <Route index element={<Home />} />
        <Route path="/requests" element={
            <RequirePermission permission={PERM.prRead}>
              <RequestsPage />
            </RequirePermission>
          } />
        <Route path="/rfqs" element={
            <RequirePermission permission={PERM.rfqRead}>
              <RfqBoardPage />
            </RequirePermission>
          } />
        <Route path="/rfqs/:id" element={
            <RequirePermission permission={PERM.rfqRead}>
              <RfqDetailPage />
            </RequirePermission>
          } />
        <Route path="/approvals" element={
            <RequirePermission permission={PERM.approvalRead}>
              <ApprovalsPage />
            </RequirePermission>
          } />
        <Route path="/admin" element={
            <RequirePermission permission={PERM.adminUsers}>
              <AdminPage />
            </RequirePermission>
          } />
        <Route path="/budgets" element={
            <RequirePermission permission={PERM.budgetRead}>
              <BudgetsPage />
            </RequirePermission>
          } />
        <Route path="/budgets/:id" element={
            <RequirePermission permission={PERM.budgetRead}>
              <Lazy><BudgetDetailPage /></Lazy>
            </RequirePermission>
          } />
        <Route path="/purchase-orders" element={
            <RequirePermission permission={PERM.poRead}>
              <Lazy><PurchaseOrdersPage /></Lazy>
            </RequirePermission>
          } />
        <Route path="/purchase-orders/:id" element={
            <RequirePermission permission={PERM.poRead}>
              <Lazy><PurchaseOrderDetailPage /></Lazy>
            </RequirePermission>
          } />
        <Route path="/suppliers" element={
            <RequirePermission permission={PERM.supplierRead}>
              <SuppliersPage />
            </RequirePermission>
          } />
        {/* Hidden with ACCOUNTING_ENABLED=false: a 404, exactly like an unknown URL. */}
        <Route path="/accounting" element={
            <CapabilityRoute permission={PERM.accountingRead}>
              <Lazy><JournalPage /></Lazy>
            </CapabilityRoute>
          } />
        <Route path="/accounting/reports" element={
            <CapabilityRoute permission={PERM.costRead}>
              <Lazy><AccountingReportsPage /></Lazy>
            </CapabilityRoute>
          } />
        <Route path="/accounting/setup" element={
            <CapabilityRoute permission={PERM.accountingRead}>
              <Lazy><AccountingSetupPage /></Lazy>
            </CapabilityRoute>
          } />
        <Route path="/analytics" element={
            <RequirePermission permission={PERM.reportRead}>
              <Lazy><AnalyticsPage /></Lazy>
            </RequirePermission>
          } />
        <Route path="/audit" element={
            <RequirePermission permission={PERM.auditRead}>
              <Lazy><AuditPage /></Lazy>
            </RequirePermission>
          } />
        <Route path="/activity" element={
            <RequirePermission permission={PERM.auditRead}>
              <ActivityPage />
            </RequirePermission>
          } />
        <Route path="/inbox" element={
            <RequirePermission permission={PERM.inboxRead}>
              <InboxPage />
            </RequirePermission>
          } />
        <Route path="/templates" element={
            <RequirePermission permission={PERM.rfqRead}>
              <TemplatesPage />
            </RequirePermission>
          } />
        <Route path="/voice" element={
            <RequirePermission permission={PERM.voiceCall}>
              <VoiceCallsPage />
            </RequirePermission>
          } />
        <Route path="/assistant" element={
            <RequirePermission permission={PERM.assistantUse}>
              <AssistantPage />
            </RequirePermission>
          } />
        <Route path="/settings" element={
            <RequirePermission permission={PERM.settingsRead}>
              <SettingsPage />
            </RequirePermission>
          } />
        {/* Unknown URLs keep the shell (nav stays usable); anonymous ones fall through to login. */}
        <Route path="*" element={<NotFoundContent />} />
      </Route>
      <Route path="*" element={<NotFoundPage />} />
    </Routes>
  );
}
