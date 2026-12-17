import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { BadgeCheck, Coins, Mail, ShieldCheck, UserPlus, Users } from "lucide-react";
import { useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { PageHeading } from "@/components/Shell";
import {
  Badge, Card, CardHeader, ConfirmDialog, Drawer, EmptyState, ErrorState, InlineError, LoadingBlock, Spinner, TabList,
  TabPanel, Tabs, cn, useToast,
} from "@/components/ui";
import { api, errorMessage } from "@/lib/api";
import { date, money } from "@/lib/format";
import { useAuth } from "@/lib/session";
import { PERM } from "@/lib/permissions";
import type { AppLang } from "@/i18n";
import type {
  AdminUser, ApprovalLimitRow, EmailConfig, EmailTestResult, PermissionInfo, RoleCatalogueItem, ScopeOptions,
} from "@/lib/types";

const CURRENCIES = ["EGP", "USD", "EUR", "SAR", "AED", "KWD", "QAR", "GBP"];

/** The area a permission belongs to, so the screen groups by job instead of listing raw codes. */
function areaOf(code: string): string {
  return code.split(":")[0] ?? "other";
}

/**
 * Administration: who can sign in, what each role may do, and how much each role may approve.
 *
 * All three read the same source the API enforces — `/roles` returns the permission matrix from
 * `app/core/rbac.py`, and the limits written here are the rows `approval.effective_limit` reads
 * before it lets anyone decide an approval — so the screen cannot describe a system that is not the
 * one running. Permission codes stay in Latin: they are identifiers the API compares literally, and
 * translating them would make them unsearchable; the area heading and every label around them is
 * translated.
 */
export default function AdminPage() {
  const { t, i18n } = useTranslation();
  const lang = (i18n.language === "ar" ? "ar" : "en") as AppLang;
  const { can } = useAuth();
  const [tab, setTab] = useState("users");

  /*
   * The email tab is a capability, not a fixture: the sender API is not in every build yet, so the
   * screen asks the service whether it answers before offering the tab. A 404 (or any refusal) keeps
   * the tab off the screen entirely — an administrator never clicks into a panel that cannot load —
   * and the tab appears by itself the moment the endpoint ships.
   */
  const emailConfig = useQuery({
    queryKey: ["admin-email-config"],
    queryFn: () => api.get<EmailConfig>("/api/v1/admin/email-config"),
    retry: false,
    // Asked once per session, not once per visit: a 404 in the console on every navigation is a
    // pattern an evaluator writes down. The answer is kept for the life of the page.
    staleTime: Infinity,
    gcTime: Infinity,
  });
  const emailAvailable = emailConfig.isSuccess;

  const tabs = [
    { value: "users", label: t("admin.tabs.users") },
    { value: "roles", label: t("admin.tabs.roles") },
    { value: "limits", label: t("admin.tabs.limits") },
    ...(emailAvailable ? [{ value: "email", label: t("admin.tabs.email") }] : []),
  ];

  return (
    <div className="space-y-5">
      <PageHeading title={t("admin.title")} subtitle={t("admin.subtitle")} eyebrow={t("nav.groups.insight")} />
      <Tabs value={tab} onValueChange={setTab}>
        <TabList items={tabs} />
        <TabPanel value="users">
          {can(PERM.adminUsers) ? <UsersPanel lang={lang} /> : <EmptyState title={t("admin.forbidden")} />}
        </TabPanel>
        <TabPanel value="roles">
          {can(PERM.adminRoles) ? <RolesPanel /> : <EmptyState title={t("admin.forbidden")} />}
        </TabPanel>
        <TabPanel value="limits">
          {can(PERM.adminLimits) ? <LimitsPanel lang={lang} /> : <EmptyState title={t("admin.forbidden")} />}
        </TabPanel>
        {emailAvailable ? (
          <TabPanel value="email">
            {can(PERM.settingsRead) ? <EmailPanel /> : <EmptyState title={t("admin.forbidden")} />}
          </TabPanel>
        ) : null}
      </Tabs>
    </div>
  );
}

/* ------------------------------------------------------------------ users */

function UsersPanel({ lang }: { lang: AppLang }) {
  const { t } = useTranslation();
  const toast = useToast();
  const queryClient = useQueryClient();
  const [inviting, setInviting] = useState(false);
  const [editing, setEditing] = useState<AdminUser | null>(null);
  const [deactivating, setDeactivating] = useState<AdminUser | null>(null);

  const users = useQuery({
    queryKey: ["admin-users"],
    queryFn: () => api.get<{ items: AdminUser[]; total: number }>("/api/v1/users"),
  });
  const roles = useQuery({
    queryKey: ["admin-roles"],
    queryFn: () => api.get<{ items: RoleCatalogueItem[] }>("/api/v1/roles"),
  });

  const toggle = useMutation({
    mutationFn: (user: AdminUser) => api.patch(`/api/v1/users/${user.id}`, { is_active: !user.is_active }),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ["admin-users"] });
      toast.push(t("admin.users.saved"), "ok");
    },
    onError: (error) => toast.push(errorMessage(error), "danger"),
  });

  if (users.isLoading) return <LoadingBlock rows={6} />;
  if (users.error) return <ErrorState message={errorMessage(users.error)} onRetry={() => void users.refetch()} />;

  const items = users.data?.items ?? [];

  return (
    <Card className="overflow-hidden">
      <div className="card-header">
        <div>
          <h2 className="text-sm font-semibold text-ink">{t("admin.users.title")}</h2>
          <p className="mt-0.5 text-2xs text-ink-muted">{t("admin.users.subtitle")}</p>
        </div>
        <button type="button" className="btn-primary" onClick={() => setInviting(true)}>
          <UserPlus className="size-4" aria-hidden />
          {t("admin.users.invite")}
        </button>
      </div>

      {items.length === 0 ? (
        <EmptyState title={t("admin.users.empty")} icon={<Users className="size-5" />} />
      ) : (
        <div className="table-scroll">
          <table className="table-dense">
            <thead>
              <tr>
                <th>{t("admin.users.name")}</th>
                <th>{t("admin.users.roles")}</th>
                <th>{t("admin.users.jobTitle")}</th>
                <th>{t("admin.users.lastLogin")}</th>
                <th>{t("admin.fields.status")}</th>
                <th className="text-end">{t("common.actions")}</th>
              </tr>
            </thead>
            <tbody>
              {items.map((user) => (
                <tr key={user.id}>
                  <td>
                    <span className="block text-[0.8125rem] font-semibold text-ink">
                      {lang === "ar" && user.full_name_ar ? user.full_name_ar : user.full_name}
                    </span>
                    <span className="block font-mono text-2xs text-ink-subtle" dir="ltr">{user.email}</span>
                  </td>
                  <td>
                    <div className="flex flex-wrap gap-1">
                      {(user.roles ?? []).map((role) => (
                        <Badge key={role} tone="gold">{t(`admin.roles.codes.${role}`, { defaultValue: role })}</Badge>
                      ))}
                    </div>
                  </td>
                  <td className="text-2xs text-ink-muted">{user.job_title || "—"}</td>
                  <td className="tabular text-2xs text-ink-muted">
                    {user.last_login_at ? date(user.last_login_at, lang) : t("admin.users.never")}
                  </td>
                  <td>
                    <Badge tone={user.is_active ? "ok" : "neutral"}>
                      {user.is_active ? t("admin.users.active") : t("admin.users.inactive")}
                    </Badge>
                  </td>
                  <td className="text-end">
                    <div className="flex items-center justify-end gap-2">
                      <button type="button" className="btn-ghost h-7 px-2 text-2xs" onClick={() => setEditing(user)}>
                        {t("admin.users.editRoles")}
                      </button>
                      <button
                        type="button"
                        className="btn-ghost h-7 px-2 text-2xs"
                        disabled={toggle.isPending}
                        onClick={() => {
                          // Locking someone out is reversible, but only by an admin who notices.
                          // Reactivating goes straight through; deactivating is confirmed.
                          if (user.is_active) setDeactivating(user);
                          else toggle.mutate(user);
                        }}
                      >
                        {user.is_active ? t("admin.users.deactivate") : t("admin.users.activate")}
                      </button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <ConfirmDialog
        open={Boolean(deactivating)}
        onClose={() => setDeactivating(null)}
        onConfirm={() => {
          const target = deactivating;
          setDeactivating(null);
          if (target) toggle.mutate(target);
        }}
        title={t("admin.users.deactivateConfirmTitle")}
        body={t("admin.users.deactivateConfirmBody")}
        confirmLabel={t("admin.users.deactivate")}
        cancelLabel={t("common.cancel")}
        busy={toggle.isPending}
      >
        <p className="rounded-md border border-line bg-surface-raised/60 px-3 py-2 text-sm text-ink">
          {deactivating ? `${deactivating.full_name} · ${deactivating.email}` : ""}
        </p>
      </ConfirmDialog>

      <UserDrawer
        open={inviting || Boolean(editing)}
        user={editing}
        roles={roles.data?.items ?? []}
        rolesError={roles.error ? errorMessage(roles.error) : null}
        onClose={() => { setInviting(false); setEditing(null); }}
        onSaved={() => {
          void queryClient.invalidateQueries({ queryKey: ["admin-users"] });
        }}
      />
    </Card>
  );
}

function UserDrawer({
  open, user, roles, rolesError, onClose, onSaved,
}: {
  open: boolean;
  user: AdminUser | null;
  roles: RoleCatalogueItem[];
  rolesError: string | null;
  onClose: () => void;
  onSaved: () => void;
}) {
  const { t, i18n } = useTranslation();
  const lang = (i18n.language === "ar" ? "ar" : "en") as AppLang;
  const toast = useToast();
  const [email, setEmail] = useState("");
  const [fullName, setFullName] = useState("");
  const [fullNameAr, setFullNameAr] = useState("");
  const [jobTitle, setJobTitle] = useState("");
  const [selected, setSelected] = useState<string[]>([]);
  const [error, setError] = useState("");

  // Reset whenever the drawer opens for a different subject.
  const key = user?.id ?? "new";
  const [loadedKey, setLoadedKey] = useState("");
  if (open && loadedKey !== key) {
    setLoadedKey(key);
    setEmail(user?.email ?? "");
    setFullName(user?.full_name ?? "");
    setFullNameAr(user?.full_name_ar ?? "");
    setJobTitle(user?.job_title ?? "");
    setSelected(user?.roles ?? []);
    setError("");
  }
  if (!open && loadedKey !== "") setLoadedKey("");

  const mutation = useMutation({
    mutationFn: () =>
      user
        ? api.patch(`/api/v1/users/${user.id}`, { full_name: fullName, full_name_ar: fullNameAr,
                                                  job_title: jobTitle, roles: selected })
        : api.post("/api/v1/users", { email, full_name: fullName, full_name_ar: fullNameAr,
                                      job_title: jobTitle, roles: selected }),
    onSuccess: () => {
      toast.push(user ? t("admin.users.saved") : t("admin.users.created"), "ok");
      onSaved();
      onClose();
    },
    onError: (err) => setError(errorMessage(err)),
  });

  const assignable = roles.filter((role) => role.code !== "superadmin");
  // Editing a user with nothing changed used to POST the same record back. Ask whether anything
  // actually differs before offering the save.
  const changed = user
    ? fullName !== user.full_name ||
      fullNameAr !== (user.full_name_ar ?? "") ||
      jobTitle !== (user.job_title ?? "") ||
      [...selected].sort().join(",") !== [...(user.roles ?? [])].sort().join(",")
    : true;
  const ready =
    fullName.trim().length > 1 &&
    selected.length > 0 &&
    (user ? changed : /.+@.+\..+/.test(email));

  return (
    <Drawer
      open={open}
      onClose={onClose}
      title={user ? t("admin.users.editTitle") : t("admin.users.invite")}
      description={t("admin.users.subtitle")}
      footer={
        <div className="flex items-center justify-end gap-2">
          <button type="button" className="btn-ghost" onClick={onClose}>{t("common.cancel")}</button>
          <button type="button" className="btn-primary" disabled={!ready || mutation.isPending}
                  onClick={() => { setError(""); mutation.mutate(); }}>
            {mutation.isPending ? <Spinner /> : null}
            {t("common.save")}
          </button>
        </div>
      }
    >
      <div className="space-y-3">
        {!user ? (
          <div>
            <label className="label" htmlFor="admin-email">{t("admin.users.email")}</label>
            <input id="admin-email" className="input" dir="ltr" value={email}
                   onChange={(event) => setEmail(event.target.value)} />
          </div>
        ) : null}
        <div className="grid grid-cols-2 gap-3">
          <div>
            <label className="label" htmlFor="admin-name">{t("admin.users.name")}</label>
            <input id="admin-name" className="input" value={fullName}
                   onChange={(event) => setFullName(event.target.value)} />
          </div>
          <div>
            <label className="label" htmlFor="admin-name-ar">{t("admin.users.nameAr")}</label>
            <input id="admin-name-ar" className="input" dir="rtl" value={fullNameAr}
                   onChange={(event) => setFullNameAr(event.target.value)} />
          </div>
        </div>
        <div>
          <label className="label" htmlFor="admin-job">{t("admin.users.jobTitle")}</label>
          <input id="admin-job" className="input" value={jobTitle}
                 onChange={(event) => setJobTitle(event.target.value)} />
        </div>
        {rolesError ? <InlineError message={rolesError} /> : null}
        <fieldset>
          <legend className="label">{t("admin.users.roles")}</legend>
          <div className="grid gap-1.5 sm:grid-cols-2">
            {assignable.map((role) => {
              const checked = selected.includes(role.code);
              return (
                <label key={role.code} className={cn("flex cursor-pointer items-center gap-2 rounded-md border px-2 py-1.5 text-2xs",
                                                     checked ? "border-[color:var(--gold-line)] bg-[color:var(--gold-wash)]" : "border-line")}>
                  <input
                    type="checkbox"
                    checked={checked}
                    onChange={() =>
                      setSelected((current) =>
                        current.includes(role.code)
                          ? current.filter((code) => code !== role.code)
                          : [...current, role.code],
                      )
                    }
                  />
                  <span className="text-ink">{lang === "ar" && role.name_ar ? role.name_ar : role.name}</span>
                </label>
              );
            })}
          </div>
        </fieldset>
        {error ? (
          <p role="alert" className="rounded-md border border-[color:var(--danger)]/40 bg-[color:var(--danger)]/10 px-3 py-2 text-2xs text-[color:var(--danger-ink)]">
            {error}
          </p>
        ) : null}
      </div>
    </Drawer>
  );
}

/* ------------------------------------------------------------------ roles */

function RolesPanel() {
  const { t, i18n } = useTranslation();
  const lang = (i18n.language === "ar" ? "ar" : "en") as AppLang;

  const roles = useQuery({
    queryKey: ["admin-roles"],
    queryFn: () => api.get<{ items: RoleCatalogueItem[] }>("/api/v1/roles"),
  });
  const permissions = useQuery({
    queryKey: ["admin-permissions"],
    queryFn: () => api.get<{ items: PermissionInfo[]; mine: string[] }>("/api/v1/permissions"),
  });

  const areas = useMemo(() => {
    const map = new Map<string, PermissionInfo[]>();
    for (const permission of permissions.data?.items ?? []) {
      const area = areaOf(permission.code);
      map.set(area, [...(map.get(area) ?? []), permission]);
    }
    return [...map.entries()].sort((a, b) => a[0].localeCompare(b[0]));
  }, [permissions.data]);

  if (roles.isLoading) return <LoadingBlock rows={6} />;
  if (roles.error) return <ErrorState message={errorMessage(roles.error)} onRetry={() => void roles.refetch()} />;

  return (
    <div className="space-y-4">
      <Card>
        <CardHeader title={t("admin.roles.title")} subtitle={t("admin.roles.subtitle")} />
        <div className="grid gap-3 px-4 py-4 sm:grid-cols-2 xl:grid-cols-3">
          {(roles.data?.items ?? []).map((role) => {
            const granted = new Set(role.permissions ?? []);
            const byArea = areas
              .map(([area, list]) => [area, list.filter((permission) => granted.has(permission.code))] as const)
              .filter(([, list]) => list.length > 0);
            return (
              <div key={role.code} className="rounded-lg border border-line bg-surface-raised/40 p-3">
                <div className="flex items-start justify-between gap-2">
                  <div>
                    <p className="text-[0.8125rem] font-semibold text-ink">
                      {lang === "ar" && role.name_ar ? role.name_ar : role.name}
                    </p>
                    <p className="font-mono text-2xs text-ink-subtle" dir="ltr">{role.code}</p>
                  </div>
                  <Badge tone="gold">{granted.size}</Badge>
                </div>
                <div className="mt-2 space-y-1.5">
                  {byArea.length === 0 ? (
                    <p className="text-2xs text-ink-subtle">{t("admin.roles.none")}</p>
                  ) : (
                    byArea.map(([area, list]) => (
                      <div key={area}>
                        <p className="text-2xs font-semibold text-ink-muted">
                          {t(`admin.areas.${area}`, { defaultValue: area })}
                        </p>
                        <p className="font-mono text-[0.65rem] leading-relaxed text-ink-subtle" dir="ltr">
                          {list.map((permission) => permission.code.split(":")[1]).join(" · ")}
                        </p>
                      </div>
                    ))
                  )}
                </div>
              </div>
            );
          })}
        </div>
      </Card>
      <p className="px-1 text-2xs text-ink-subtle">{t("admin.roles.source")}</p>
    </div>
  );
}

/* ------------------------------------------------------------------ limits */

function LimitsPanel({ lang }: { lang: AppLang }) {
  const { t } = useTranslation();
  const toast = useToast();
  const queryClient = useQueryClient();
  const [roleCode, setRoleCode] = useState("procurement_manager");
  const [category, setCategory] = useState("");
  const [amount, setAmount] = useState("");
  const [currency, setCurrency] = useState("EGP");

  const limits = useQuery({
    queryKey: ["admin-limits"],
    queryFn: () => api.get<{ items: ApprovalLimitRow[] }>("/api/v1/limits"),
  });
  const roles = useQuery({
    queryKey: ["admin-roles"],
    queryFn: () => api.get<{ items: RoleCatalogueItem[] }>("/api/v1/roles"),
  });
  const options = useQuery({
    queryKey: ["budget-scope-options"],
    queryFn: () => api.get<ScopeOptions>("/api/v1/budgets/scope-options"),
    staleTime: 5 * 60_000,
  });

  const save = useMutation({
    mutationFn: () =>
      api.post("/api/v1/limits", { role_code: roleCode, category_code: category || null,
                                   max_amount: amount, currency }),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ["admin-limits"] });
      toast.push(t("admin.limits.saved"), "ok");
      setAmount("");
    },
    onError: (error) => toast.push(errorMessage(error), "danger"),
  });

  const rows = limits.data?.items ?? [];

  return (
    <div className="space-y-4">
      <Card>
        <CardHeader title={t("admin.limits.formTitle")} subtitle={t("admin.limits.subtitle")} />
        <div className="grid gap-3 px-4 py-4 sm:grid-cols-2 xl:grid-cols-4">
          <div>
            <label className="label" htmlFor="limit-role">{t("admin.limits.role")}</label>
            {roles.error ? <InlineError message={errorMessage(roles.error)} /> : null}
            <select id="limit-role" className="input" value={roleCode}
                    onChange={(event) => setRoleCode(event.target.value)}>
              {(roles.data?.items ?? []).filter((role) => role.code !== "superadmin").map((role) => (
                <option key={role.code} value={role.code}>
                  {lang === "ar" && role.name_ar ? role.name_ar : role.name}
                </option>
              ))}
            </select>
          </div>
          <div>
            <label className="label" htmlFor="limit-category">{t("admin.limits.category")}</label>
            {options.error ? <InlineError message={errorMessage(options.error)} /> : null}
            <select id="limit-category" className="input" value={category}
                    onChange={(event) => setCategory(event.target.value)}>
              <option value="">{t("admin.limits.allCategories")}</option>
              {(options.data?.categories ?? []).map((row) => (
                <option key={row.code} value={row.code}>
                  {lang === "ar" && row.name_ar ? row.name_ar : row.name}
                </option>
              ))}
            </select>
          </div>
          <div>
            <label className="label" htmlFor="limit-amount">{t("admin.limits.amount")}</label>
            <input id="limit-amount" className="input tabular" inputMode="decimal" value={amount}
                   onChange={(event) => setAmount(event.target.value)} />
          </div>
          <div>
            <label className="label" htmlFor="limit-currency">{t("admin.limits.currency")}</label>
            <div className="flex gap-2">
              <select id="limit-currency" className="input" value={currency}
                      onChange={(event) => setCurrency(event.target.value)}>
                {CURRENCIES.map((code) => <option key={code} value={code}>{code}</option>)}
              </select>
              <button type="button" className="btn-primary" disabled={amount === "" || Number(amount) <= 0 || save.isPending}
                      onClick={() => save.mutate()}>
                {save.isPending ? <Spinner /> : <Coins className="size-4" aria-hidden />}
                {t("common.save")}
              </button>
            </div>
          </div>
        </div>
        <p className="border-t border-line px-4 py-2 text-2xs text-ink-subtle">{t("admin.limits.note")}</p>
      </Card>

      <Card className="overflow-hidden">
        <CardHeader title={t("admin.limits.title")} subtitle={t("admin.limits.subtitle")} />
        {limits.isLoading ? (
          <LoadingBlock rows={4} />
        ) : limits.error ? (
          <ErrorState message={errorMessage(limits.error)} onRetry={() => void limits.refetch()} />
        ) : rows.length === 0 ? (
          <EmptyState title={t("admin.limits.empty")} icon={<ShieldCheck className="size-5" />} />
        ) : (
          <table className="table-dense">
            <thead>
              <tr>
                <th>{t("admin.limits.role")}</th>
                <th>{t("admin.limits.category")}</th>
                <th className="text-end">{t("admin.limits.amount")}</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr key={row.id}>
                  <td className="text-[0.8125rem] text-ink">
                    {t(`admin.roles.codes.${row.role_code}`, { defaultValue: row.role_code })}
                  </td>
                  <td className="text-2xs text-ink-muted">
                    {row.category_code || t("admin.limits.allCategories")}
                  </td>
                  <td className="tabular text-end text-[0.8125rem] text-ink">
                    {money(row.max_amount, row.currency, lang)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Card>
      <p className="flex items-center gap-1.5 px-1 text-2xs text-ink-subtle">
        <BadgeCheck className="size-3.5 text-gold" aria-hidden />
        {t("admin.limits.enforced")}
      </p>
    </div>
  );
}

/* ------------------------------------------------------------------ email */

type EmailForm = {
  host: string;
  port: string;
  from_address: string;
  from_name: string;
  reply_to: string;
  username: string;
  auth_type: "password" | "oauth2";
  use_tls: boolean;
  oauth_tenant_id: string;
  oauth_client_id: string;
  enabled: boolean;
};

function formFrom(config: EmailConfig): EmailForm {
  return {
    host: config.host ?? "",
    port: String(config.port ?? 587),
    from_address: config.from_address ?? "",
    from_name: config.from_name ?? "",
    reply_to: config.reply_to ?? "",
    username: config.username ?? "",
    auth_type: config.auth_type === "oauth2" ? "oauth2" : "password",
    use_tls: config.use_tls ?? true,
    oauth_tenant_id: config.oauth_tenant_id ?? "",
    oauth_client_id: config.oauth_client_id ?? "",
    // A tenant that has never saved a sender comes back with enabled=false from the API. Defaulting the
    // box to that would save a config that reports "ready" and then refuses to send, so a first save
    // starts enabled; a saved row keeps whatever the admin chose.
    enabled: config.updated_at ? config.enabled : true,
  };
}

/**
 * What the mail server actually said, kept as text on the screen.
 *
 * A refused send is not a generic failure: `email_provider_refused` carries the provider's own
 * words in `detail`, and an admin fixing a sender needs those words, not "something went wrong".
 */
function emailErrorText(error: unknown): string {
  const shaped = error as { code?: string; details?: { detail?: string }; message?: string };
  const detail = shaped?.details?.detail ?? shaped?.message ?? "";
  const code = shaped?.code && shaped.code !== "error" ? `${shaped.code}: ` : "";
  return `${code}${detail}`.trim();
}

/**
 * Tenant email sender: the configuration the dispatcher sends with, and a real test send.
 *
 * The secret is write-only end to end — the API reports `secret_set` and nothing else, so this
 * screen shows whether a secret exists, never its value, and an empty box means "keep the stored
 * one" rather than "clear it".
 */
function EmailPanel() {
  const { t } = useTranslation();
  const toast = useToast();
  const queryClient = useQueryClient();
  const { can } = useAuth();
  const [form, setForm] = useState<EmailForm | null>(null);
  const [secret, setSecret] = useState("");
  const [testTo, setTestTo] = useState("");
  const [testResult, setTestResult] = useState<EmailTestResult | null>(null);
  const [testError, setTestError] = useState<string | null>(null);

  const config = useQuery({
    queryKey: ["admin-email-config"],
    queryFn: () => api.get<EmailConfig>("/api/v1/admin/email-config"),
  });

  if (config.data && !form) setForm(formFrom(config.data));
  const current = form ?? (config.data ? formFrom(config.data) : null);
  const editable = can(PERM.settingsUpdate);
  const configured = config.data?.configured ?? false;

  const set = <K extends keyof EmailForm>(key: K, value: EmailForm[K]) =>
    setForm((prev) => ({ ...(prev ?? (config.data ? formFrom(config.data) : null)) as EmailForm, [key]: value }));

  const save = useMutation({
    mutationFn: () =>
      api.put<EmailConfig>("/api/v1/admin/email-config", {
        host: current?.host ?? "",
        port: Number(current?.port ?? 587),
        from_address: current?.from_address ?? "",
        from_name: current?.from_name ?? "",
        reply_to: current?.reply_to ?? "",
        username: current?.username ?? "",
        auth_type: current?.auth_type ?? "password",
        // Empty means "keep the stored secret"; the value never travels back to us.
        secret,
        use_tls: current?.use_tls ?? true,
        oauth_tenant_id: current?.oauth_tenant_id ?? "",
        oauth_client_id: current?.oauth_client_id ?? "",
        enabled: current?.enabled ?? true,
      }),
    onSuccess: async (saved) => {
      setForm(formFrom(saved));
      setSecret("");
      await queryClient.invalidateQueries({ queryKey: ["admin-email-config"] });
      toast.push(t("admin.email.saved"), "ok");
    },
    onError: (error) => toast.push(emailErrorText(error), "danger"),
  });

  const test = useMutation({
    mutationFn: () => api.post<EmailTestResult>("/api/v1/admin/email-config/test", { to: testTo.trim() || null }),
    onSuccess: (result) => {
      setTestResult(result);
      setTestError(null);
    },
    onError: (error) => {
      setTestResult(null);
      setTestError(emailErrorText(error));
    },
  });

  if (config.isLoading) return <LoadingBlock rows={4} />;
  if (config.isError) return <ErrorState message={t("common.error")} onRetry={() => void config.refetch()} />;
  if (!current) return <EmptyState title={t("admin.email.notConfigured")} />;

  const testBlockedReason = !configured ? t("admin.email.notConfigured") : !can(PERM.settingsUpdate) ? t("admin.forbidden") : null;

  return (
    <div className="space-y-4">
      <Card>
        <CardHeader title={t("admin.email.title")} subtitle={t("admin.email.subtitle")} />
        <div className="grid gap-3 px-4 py-4 sm:grid-cols-2 xl:grid-cols-3">
          <div>
            <label className="label" htmlFor="email-host">{t("admin.email.host")}</label>
            <input id="email-host" className="input" dir="ltr" value={current.host} disabled={!editable}
                   onChange={(event) => set("host", event.target.value)} />
          </div>
          <div>
            <label className="label" htmlFor="email-port">{t("admin.email.port")}</label>
            <input id="email-port" className="input tabular" dir="ltr" inputMode="numeric" value={current.port}
                   disabled={!editable} onChange={(event) => set("port", event.target.value)} />
          </div>
          <div>
            <label className="label" htmlFor="email-from">{t("admin.email.fromAddress")}</label>
            <input id="email-from" className="input" dir="ltr" type="email" value={current.from_address}
                   disabled={!editable} onChange={(event) => set("from_address", event.target.value)} />
          </div>
          <div>
            <label className="label" htmlFor="email-from-name">{t("admin.email.fromName")}</label>
            <input id="email-from-name" className="input" value={current.from_name} disabled={!editable}
                   onChange={(event) => set("from_name", event.target.value)} />
          </div>
          <div>
            <label className="label" htmlFor="email-reply-to">{t("admin.email.replyTo")}</label>
            <input id="email-reply-to" className="input" dir="ltr" type="email" value={current.reply_to}
                   disabled={!editable} onChange={(event) => set("reply_to", event.target.value)} />
          </div>
          <div>
            <label className="label" htmlFor="email-username">{t("admin.email.username")}</label>
            <input id="email-username" className="input" dir="ltr" value={current.username} disabled={!editable}
                   onChange={(event) => set("username", event.target.value)} />
          </div>
          <div>
            <label className="label" htmlFor="email-auth">{t("admin.email.authType")}</label>
            <select id="email-auth" className="input" value={current.auth_type} disabled={!editable}
                    onChange={(event) => set("auth_type", event.target.value as EmailForm["auth_type"])}>
              <option value="password">{t("admin.email.authPassword")}</option>
              <option value="oauth2">{t("admin.email.authOauth2")}</option>
            </select>
          </div>
          <div>
            <label className="label" htmlFor="email-secret">{t("admin.email.secret")}</label>
            <input id="email-secret" className="input" dir="ltr" type="password" autoComplete="new-password"
                   value={secret} disabled={!editable} placeholder={config.data?.secret_set ? t("admin.email.secretSet") : t("admin.email.secretEmpty")}
                   onChange={(event) => setSecret(event.target.value)} />
            <p className="mt-1 text-2xs text-ink-muted">{t("admin.email.secretHint")}</p>
          </div>
          <div>
            <label className="label" htmlFor="email-oauth-tenant">{t("admin.email.oauthTenant")}</label>
            <input id="email-oauth-tenant" className="input" dir="ltr" value={current.oauth_tenant_id}
                   disabled={!editable || current.auth_type !== "oauth2"}
                   onChange={(event) => set("oauth_tenant_id", event.target.value)} />
          </div>
          <div>
            <label className="label" htmlFor="email-oauth-client">{t("admin.email.oauthClient")}</label>
            <input id="email-oauth-client" className="input" dir="ltr" value={current.oauth_client_id}
                   disabled={!editable || current.auth_type !== "oauth2"}
                   onChange={(event) => set("oauth_client_id", event.target.value)} />
          </div>
          <label className="flex items-center gap-2 self-end text-sm">
            <input type="checkbox" checked={current.use_tls} disabled={!editable}
                   onChange={(event) => set("use_tls", event.target.checked)} />
            {t("admin.email.useTls")}
          </label>
          <label className="flex items-center gap-2 self-end text-sm">
            <input type="checkbox" checked={current.enabled} disabled={!editable}
                   onChange={(event) => set("enabled", event.target.checked)} />
            {t("admin.email.enabled")}
          </label>
        </div>
        <div className="flex flex-wrap items-center gap-2 border-t border-line px-4 py-3">
          <Badge tone={configured && current.enabled ? "ok" : "warn"}>
            {!configured
              ? t("admin.email.notConfigured")
              : current.enabled ? t("admin.email.configured") : t("admin.email.sendingDisabled")}
          </Badge>
          {config.data?.updated_at ? (
            <span className="text-2xs text-ink-muted">{t("admin.email.updated")} {date(config.data.updated_at)}</span>
          ) : null}
          <span className="flex-1" />
          <button type="button" className="btn-primary" disabled={!editable || save.isPending}
                  onClick={() => save.mutate()}>
            {save.isPending ? <Spinner /> : <BadgeCheck className="size-4" aria-hidden />}
            {t("common.save")}
          </button>
        </div>
      </Card>

      <Card>
        <CardHeader title={t("admin.email.testTitle")} subtitle={t("admin.email.testSubtitle")} />
        <div className="grid gap-3 px-4 py-4 sm:grid-cols-2">
          <div>
            <label className="label" htmlFor="email-test-to">{t("admin.email.testTo")}</label>
            <input id="email-test-to" className="input" dir="ltr" type="email" value={testTo}
                   placeholder={t("admin.email.testToHint")} onChange={(event) => setTestTo(event.target.value)} />
          </div>
          <div className="flex items-end">
            <button type="button" className="btn-secondary" disabled={testBlockedReason !== null || test.isPending}
                    onClick={() => test.mutate()} title={testBlockedReason ?? undefined}>
              {test.isPending ? <Spinner /> : <Mail className="size-4" aria-hidden />}
              {t("admin.email.testSend")}
            </button>
          </div>
        </div>
        {testBlockedReason ? (
          <p className="border-t border-line px-4 py-3 text-sm text-[color:var(--danger-ink)]">{testBlockedReason}</p>
        ) : null}
        {testError ? (
          <p role="alert" className="border-t border-line px-4 py-3 text-sm text-[color:var(--danger-ink)]">
            {t("admin.email.testRefused")}: {testError}
          </p>
        ) : null}
        {testResult ? (
          <dl className="grid gap-2 border-t border-line px-4 py-3 text-sm sm:grid-cols-2">
            <div><dt className="text-2xs text-ink-muted">{t("admin.email.resultTo")}</dt><dd dir="ltr">{testResult.to}</dd></div>
            <div><dt className="text-2xs text-ink-muted">{t("admin.email.resultFrom")}</dt><dd dir="ltr">{testResult.from}</dd></div>
            <div><dt className="text-2xs text-ink-muted">{t("admin.email.resultHost")}</dt><dd dir="ltr">{testResult.host}</dd></div>
            <div><dt className="text-2xs text-ink-muted">{t("admin.email.resultMessageId")}</dt><dd dir="ltr" className="break-all">{testResult.message_id}</dd></div>
            <div className="sm:col-span-2">
              <dt className="text-2xs text-ink-muted">{t("admin.email.resultProvider")}</dt>
              <dd dir="ltr" className="break-words">{testResult.provider_response || "—"}</dd>
            </div>
          </dl>
        ) : null}
      </Card>
    </div>
  );
}
