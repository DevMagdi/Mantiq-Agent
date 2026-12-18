import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Copy, KeyRound, Save } from "lucide-react";
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { PageHeading } from "@/components/Shell";
import { Badge, Card, CardHeader, ConfirmDialog, EmptyState, ErrorState, LoadingBlock, Progress, Spinner, StatusChip, TabList, TabPanel, Tabs, useToast } from "@/components/ui";
import { api, errorMessage } from "@/lib/api";
import { NoAccess } from "@/components/Guard";
import { EtaProfilePanel } from "@/components/EtaProfilePanel";
import { IntegrationsPanel } from "@/components/IntegrationsPanel";
import { useAuth } from "@/lib/session";
import { PERM } from "@/lib/permissions";
import { date, formatRange, money, num } from "@/lib/format";
import type { AppLang } from "@/i18n";
import type { FeatureFlag } from "@/lib/types";
import type { ApiKey, Page, Usage } from "@/lib/types";

type LlmConfigRow = {
  id: string;
  provider: string;
  model: string;
  base_url?: string;
  is_default: boolean;
  is_self_hosted: boolean;
  monthly_token_budget: number;
  tokens_used: number;
  has_key: boolean;
};
type LlmConfigPayload = { items: LlmConfigRow[]; platform_default: { provider: string; model: string } };
type RetentionPayload = { items: { id: string; entity: string; retain_days: number }[]; defaults: Record<string, number> };
type Invoice = { id: string; number: string; amount: string; currency: string; status: string; issued_at: string; paid_at?: string | null };

const RETENTION_ENTITIES = ["procurement_records", "audit_logs", "supplier_pii", "llm_transcripts"];

export default function SettingsPage() {
  const { t } = useTranslation();
  const { i18n } = useTranslation();
  const lang = (i18n.language === "ar" ? "ar" : "en") as AppLang;
  const { can } = useAuth();

  // Each tab maps to the permission its endpoint requires, so a signed-in role only ever sees
  // (and only ever calls) the sections it can actually read.
  const tabs = [
    { value: "integrations", label: t("settings.integrations"), permission: PERM.adminIntegrations },
    { value: "eta", label: t("eta.tab"), permission: PERM.settingsRead },
    { value: "apiKeys", label: t("settings.apiKeys"), permission: PERM.adminApiKeys },
    { value: "llm", label: t("settings.llm"), permission: PERM.adminLlm },
    { value: "billing", label: t("settings.billing"), permission: PERM.adminBilling },
    // Editing retention is `settings:update`; a read-only role must not get a form whose save
    // would be refused.
    { value: "retention", label: t("settings.retention"), permission: PERM.settingsUpdate },
    // Channel and AI-voice switches: readable with settings:read, writable with settings:update.
    { value: "channels", label: t("settings.channelsTab"), permission: PERM.settingsRead },
  ].filter((item) => can(item.permission));

  const [tab, setTab] = useState(tabs[0]?.value ?? "");
  const active = tabs.some((item) => item.value === tab) ? tab : tabs[0]?.value ?? "";

  return (
    <div className="space-y-4">
      <PageHeading title={t("settings.title")} subtitle={t("settings.subtitle")} />
      {tabs.length === 0 ? (
        <NoAccess permission={PERM.adminIntegrations} />
      ) : (
        <Tabs value={active} onValueChange={setTab}>
          <TabList items={tabs.map(({ value, label }) => ({ value, label }))} />
          {can(PERM.adminIntegrations) ? <TabPanel value="integrations"><IntegrationsPanel lang={lang} /></TabPanel> : null}
          {can(PERM.settingsRead) ? <TabPanel value="eta"><EtaProfilePanel /></TabPanel> : null}
          {can(PERM.adminApiKeys) ? <TabPanel value="apiKeys"><ApiKeys lang={lang} /></TabPanel> : null}
          {can(PERM.adminLlm) ? <TabPanel value="llm"><LlmSettings lang={lang} /></TabPanel> : null}
          {can(PERM.adminBilling) ? <TabPanel value="billing"><Billing lang={lang} /></TabPanel> : null}
          {can(PERM.settingsUpdate) ? <TabPanel value="retention"><Retention /></TabPanel> : null}
          <TabPanel value="channels"><ChannelFeatures /></TabPanel>
        </Tabs>
      )}
    </div>
  );
}

function ApiKeys({ lang }: { lang: AppLang }) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const toast = useToast();
  const [name, setName] = useState("");
  // The API's default when scopes are omitted, pre-filled so a human form does not mint a key that
  // can do nothing by leaving the field blank: `[]` now means exactly that, on purpose.
  const [scopes, setScopes] = useState("po:read");
  const [created, setCreated] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [revokeTarget, setRevokeTarget] = useState<ApiKey | null>(null);
  // Which key is being revoked right now, so its row cannot open a second confirmation while the
  // first request is still in flight.
  const [revoking, setRevoking] = useState<string | null>(null);

  const { can } = useAuth();
  const keys = useQuery({
    queryKey: ["api-keys"],
    queryFn: () => api.get<Page<ApiKey>>("/api/v1/api-keys"),
    enabled: can(PERM.adminApiKeys),
  });

  const create = async () => {
    setBusy(true);
    try {
      const result = await api.post<{ id: string; api_key: string; note: string }>("/api/v1/api-keys", {
        name,
        scopes: scopes.split(",").map((item) => item.trim()).filter(Boolean),
      });
      setCreated(result.api_key);
      setName("");
      await queryClient.invalidateQueries({ queryKey: ["api-keys"] });
    } catch (error) {
      toast.push(errorMessage(error), "danger");
    } finally {
      setBusy(false);
    }
  };

  const revoke = async (id: string) => {
    setRevoking(id);
    try {
      await api.delete(`/api/v1/api-keys/${id}`);
      await queryClient.invalidateQueries({ queryKey: ["api-keys"] });
      toast.push(t("settings.keyRevoked"), "ok");
    } catch (error) {
      toast.push(errorMessage(error), "danger");
    } finally {
      setRevoking(null);
    }
  };

  return (
    <div className="grid gap-4 xl:grid-cols-2">
      <Card>
        <CardHeader title={t("settings.apiKeys")} />
        <div className="space-y-3 p-4">
          {/* The honest state belongs in the body, not a one-line subtitle: the header truncates,
              and a message that key authentication is not enabled must be readable in full. */}
          <p className="rounded-md border border-warn/40 bg-warn/10 px-3 py-2 text-2xs leading-relaxed text-ink-muted">
            {t("settings.keyOnce")}
          </p>
          <div>
            <label className="label" htmlFor="key-name">{t("settings.keyName")}</label>
            <input id="key-name" className="input" value={name} onChange={(event) => setName(event.target.value)} placeholder={t("settings.keyNameHint")} />
          </div>
          <div>
            <label className="label" htmlFor="key-scopes">{t("settings.scopes")}</label>
            <input id="key-scopes" className="input" dir="ltr" value={scopes} onChange={(event) => setScopes(event.target.value)} placeholder={t("settings.scopesHint")} />
          </div>
          <button type="button" className="btn-primary" disabled={!name.trim() || busy} onClick={() => void create()}>
            {busy ? <Spinner /> : <KeyRound className="size-4" aria-hidden />}
            {t("settings.createKey")}
          </button>
          {created ? (
            <div className="rounded-md border border-gold/50 bg-gold/10 p-3">
              <p className="text-2xs text-ink-muted">{t("settings.keyShownOnce")}</p>
              <div className="mt-1 flex items-center gap-2">
                <code className="flex-1 break-all rounded bg-surface px-2 py-1 text-2xs" dir="ltr">{created}</code>
                <button
                  type="button"
                  className="btn-ghost"
                  onClick={() =>
                    void navigator.clipboard
                      .writeText(created)
                      .then(() => toast.push(t("common.copied"), "ok"))
                      // A refused clipboard (insecure context, permission denied) used to fail
                      // without a word, leaving the admin to paste something else entirely.
                      .catch(() => toast.push(t("common.copyFailed"), "danger"))
                  }
                  aria-label={`${t("common.copy")} ${t("settings.apiKeys")}`}
                >
                  <Copy className="size-4" />
                </button>
                <button type="button" className="btn-ghost" onClick={() => setCreated(null)}>
                  {t("settings.keyDismiss")}
                </button>
              </div>
            </div>
          ) : null}
        </div>
      </Card>

      <Card>
        <CardHeader title={t("settings.apiKeys")} subtitle={keys.data ? `${keys.data.items.length}` : undefined} />
        {keys.isLoading ? (
          <LoadingBlock rows={3} />
        ) : keys.error ? (
          <ErrorState message={errorMessage(keys.error)} onRetry={() => void keys.refetch()} />
        ) : (
          <table className="table-dense">
            <thead>
              <tr>
                <th>{t("settings.keyName")}</th>
                <th>{t("settings.prefix")}</th>
                <th>{t("common.status")}</th>
                <th>{t("common.date")}</th>
                <th>{t("common.actions")}</th>
              </tr>
            </thead>
            <tbody>
              {(keys.data?.items ?? []).map((key) => (
                <tr key={key.id}>
                  <td className="text-sm">{key.name}</td>
                  <td className="font-mono text-xs" dir="ltr">{key.prefix}…</td>
                  <td><Badge tone={key.revoked_at ? "danger" : "ok"}>{key.revoked_at ? "revoked" : "active"}</Badge></td>
                  <td className="text-2xs">{date(key.created_at, lang)}</td>
                  <td>
                    {key.revoked_at ? null : (
                      <button
                        type="button"
                        className="btn-ghost text-2xs text-[color:var(--danger-ink)]"
                        onClick={() => setRevokeTarget(key)}
                        disabled={revoking === key.id}
                      >
                        {revoking === key.id ? <Spinner /> : null}
                        {t("settings.revoke")}
                      </button>
                    )}
                  </td>
                </tr>
              ))}
              {(keys.data?.items ?? []).length === 0 ? (
                <tr>
                  <td colSpan={5}>
                    <EmptyState title={t("common.empty")} />
                  </td>
                </tr>
              ) : null}
            </tbody>
          </table>
        )}
      </Card>

      <ConfirmDialog
        open={Boolean(revokeTarget)}
        onClose={() => setRevokeTarget(null)}
        onConfirm={() => {
          const target = revokeTarget;
          setRevokeTarget(null);
          if (target) void revoke(target.id);
        }}
        title={t("settings.revokeConfirmTitle")}
        body={t("settings.revokeConfirmBody")}
        confirmLabel={t("settings.revoke")}
        cancelLabel={t("common.cancel")}
      >
        {/* The name is whatever the admin typed, so it can be Arabic. Forcing the whole line to LTR
            put an Arabic name on the left, reading after the identifier; only the prefix, which is
            machine output, is isolated. */}
        <p className="rounded-md border border-line bg-surface-raised/60 px-3 py-2 text-xs text-ink">
          {revokeTarget ? (
            <>
              <span>{revokeTarget.name}</span>
              <span className="text-ink-subtle"> · </span>
              <span className="font-mono" dir="ltr">{`${revokeTarget.prefix}…`}</span>
            </>
          ) : null}
        </p>
      </ConfirmDialog>
    </div>
  );
}

function LlmSettings({ lang }: { lang: AppLang }) {
  const { t } = useTranslation();
  const toast = useToast();
  const queryClient = useQueryClient();
  const { can } = useAuth();
  const config = useQuery({
    queryKey: ["llm-config"],
    queryFn: () => api.get<LlmConfigPayload>("/api/v1/llm-config"),
    enabled: can(PERM.adminLlm),
  });
  const [form, setForm] = useState({ provider: "fake", model: "", base_url: "", api_key: "", is_self_hosted: false, monthly_token_budget: 5_000_000 });
  const [busy, setBusy] = useState(false);
  // The form takes its values from the payload in an effect, which runs after the first paint. Until
  // it has, the empty form reads as a change against the stored config and Save is live - one frame
  // in which clicking it would overwrite the stored model with nothing. The panel therefore renders
  // no form at all until the values are in it.
  const [hydrated, setHydrated] = useState(false);

  useEffect(() => {
    if (!config.data) return;
    const current = config.data.items.find((row) => row.is_default);
    setForm((state) => ({
      ...state,
      provider: current?.provider ?? config.data.platform_default.provider,
      model: current?.model ?? config.data.platform_default.model,
      base_url: current?.base_url ?? "",
      monthly_token_budget: current?.monthly_token_budget ?? state.monthly_token_budget,
    }));
    setHydrated(true);
  }, [config.data]);

  const stored = config.data?.items.find((row) => row.is_default);
  const storedKey = Boolean(stored?.has_key);
  const keyTyped = form.api_key.trim().length > 0;
  // A stored key can never be read back, so the screen cannot resend it. Saving without a new key
  // must therefore say what happens to it instead of quietly dropping it.
  const dirty =
    keyTyped ||
    !stored ||
    form.provider !== stored.provider ||
    form.model !== stored.model ||
    form.base_url !== (stored.base_url ?? "") ||
    form.monthly_token_budget !== stored.monthly_token_budget;
  const canSave = !busy && dirty && form.monthly_token_budget > 0;

  const save = async () => {
    setBusy(true);
    try {
      // Omit the key when the admin did not retype it: the stored key is kept, and an empty string
      // here used to replace a working key with nothing.
      await api.put("/api/v1/llm-config", {
        provider: form.provider,
        model: form.model,
        base_url: form.base_url,
        is_self_hosted: form.provider === "self_hosted",
        monthly_token_budget: form.monthly_token_budget,
        ...(keyTyped ? { api_key: form.api_key.trim() } : {}),
      });
      // The key has been stored; leaving it in the box would keep the panel dirty and re-send the
      // same secret on the next save that only touches the model.
      setForm((state) => ({ ...state, api_key: "" }));
      await queryClient.invalidateQueries({ queryKey: ["llm-config"] });
      await queryClient.invalidateQueries({ queryKey: ["capabilities"] });
      toast.push(t("common.save"), "ok");
    } catch (error) {
      toast.push(errorMessage(error), "danger");
    } finally {
      setBusy(false);
    }
  };

  if (config.isLoading || (config.data && !hydrated)) return <LoadingBlock rows={4} />;
  if (config.error) return <ErrorState message={errorMessage(config.error)} onRetry={() => void config.refetch()} />;

  return (
    <Card>
      <CardHeader
        title={t("settings.llm")}
        subtitle={`${config.data?.platform_default.provider ?? "—"} · ${config.data?.platform_default.model ?? "—"}`}
      />
      <div className="grid gap-3 p-4 sm:grid-cols-2">
        <div>
          <label className="label" htmlFor="provider">{t("settings.providerLabel")}</label>
          <select id="provider" className="input" value={form.provider} onChange={(event) => setForm({ ...form, provider: event.target.value })}>
            {["fake", "anthropic", "openai_compatible", "self_hosted"].map((value) => (
              <option key={value} value={value}>{value}</option>
            ))}
          </select>
        </div>
        <div>
          <label className="label" htmlFor="model">{t("settings.modelLabel")}</label>
          <input id="model" className="input" dir="ltr" value={form.model} onChange={(event) => setForm({ ...form, model: event.target.value })} />
        </div>
        <div>
          <label className="label" htmlFor="base-url">{t("settings.baseUrlLabel")}</label>
          <input id="base-url" className="input" dir="ltr" value={form.base_url} onChange={(event) => setForm({ ...form, base_url: event.target.value })} placeholder="https://api.anthropic.com" />
        </div>
        <div>
          <label className="label" htmlFor="api-key">{t("settings.apiKeyLabel")}</label>
          <input
            id="api-key"
            type="password"
            className="input"
            dir="ltr"
            autoComplete="off"
            value={form.api_key}
            onChange={(event) => setForm({ ...form, api_key: event.target.value })}
            placeholder={storedKey ? "••••••••" : ""}
          />
          {storedKey ? <p className="mt-1 text-2xs text-ink-subtle">{t("settings.apiKeyKept")}</p> : null}
        </div>
        <div>
          <label className="label" htmlFor="budget">{t("settings.tokensBudget")}</label>
          <input
            id="budget"
            className="input tabular"
            inputMode="numeric"
            value={form.monthly_token_budget}
            onChange={(event) => setForm({ ...form, monthly_token_budget: Number(event.target.value) })}
          />
        </div>
        <div className="flex items-end justify-end">
          <button
            type="button"
            className="btn-primary"
            onClick={() => void save()}
            disabled={!canSave}
            title={!dirty ? t("common.unchanged") : undefined}
          >
            {busy ? <Spinner /> : <Save className="size-4" aria-hidden />}
            {t("common.save")}
          </button>
        </div>
      </div>
      {(config.data?.items ?? []).length > 0 ? (
        <table className="table-dense">
          <thead>
            <tr>
              <th>{t("settings.providerLabel")}</th>
              <th>{t("settings.modelLabel")}</th>
              <th className="text-end">{t("agents.tokens")}</th>
              <th className="text-end">{t("common.total")}</th>
              <th>{t("common.status")}</th>
            </tr>
          </thead>
          <tbody>
            {config.data?.items.map((row) => (
              <tr key={row.id}>
                <td className="text-sm">{row.provider}</td>
                <td className="text-xs" dir="ltr">{row.model}</td>
                <td className="text-end tabular text-xs">{num(row.tokens_used, lang)}</td>
                <td className="text-end tabular text-xs">{num(row.monthly_token_budget, lang)}</td>
                <td>{row.is_default ? <Badge tone="gold">{t("settings.llm")}</Badge> : <span className="text-2xs text-ink-subtle">—</span>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}
    </Card>
  );
}

function Billing({ lang }: { lang: AppLang }) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const toast = useToast();
  const { can } = useAuth();
  const usage = useQuery({
    queryKey: ["billing-usage"],
    queryFn: () => api.get<Usage>("/api/v1/billing/usage"),
    enabled: can(PERM.adminBilling),
  });
  const invoices = useQuery({
    queryKey: ["invoices"],
    queryFn: () => api.get<Page<Invoice>>("/api/v1/billing/invoices"),
    enabled: can(PERM.adminBilling),
  });
  const [busy, setBusy] = useState(false);
  const [confirming, setConfirming] = useState(false);

  const generate = async () => {
    setBusy(true);
    try {
      await api.post("/api/v1/billing/invoices");
      await queryClient.invalidateQueries({ queryKey: ["invoices"] });
      toast.push(t("settings.invoiceIssued"), "ok");
    } catch (error) {
      toast.push(errorMessage(error), "danger");
    } finally {
      setBusy(false);
    }
  };

  if (usage.isLoading) return <LoadingBlock rows={4} />;
  if (usage.error) return <ErrorState message={errorMessage(usage.error)} onRetry={() => void usage.refetch()} />;

  const limits = usage.data?.limits ?? {};
  const used = usage.data?.usage ?? {};
  const labels: Record<string, string> = {
    users: t("users.title"),
    rfqs_per_month: t("nav.rfqs"),
    messages_per_month: t("rfqs.messages"),
    llm_tokens_per_month: t("agents.tokens"),
    voice_minutes_per_month: t("agents.voice"),
  };

  return (
    <div className="space-y-4">
      <Card>
        <CardHeader
          title={t("settings.usage")}
          subtitle={`${usage.data?.plan ?? ""} · ${usage.data?.subscription?.status ?? ""} · ${money(usage.data?.plan_price, "EGP", lang)}`}
        />
        <div className="grid gap-3 p-4 sm:grid-cols-2 xl:grid-cols-3">
          {Object.entries(limits).map(([key, limit]) => {
            const quantity = used[key.replace(/_per_month$/, "").replace(/s$/, "")] ?? used[key] ?? 0;
            const pct = limit ? Math.min(100, (Number(quantity) / Number(limit)) * 100) : 0;
            return (
              <div key={key} className="rounded-md border border-line p-3">
                <div className="flex items-center justify-between text-xs">
                  <span className="text-ink-muted">{labels[key] ?? key.replaceAll("_", " ")}</span>
                  <span className="tabular">{num(quantity, lang)} / {num(limit, lang)}</span>
                </div>
                <div className="mt-2">
                  <Progress value={pct} tone={pct > 85 ? "danger" : pct > 60 ? "warn" : "ok"} />
                </div>
              </div>
            );
          })}
        </div>
        <div className="flex items-center justify-between border-t border-line px-4 py-3 text-2xs text-ink-subtle">
          <span>{`${t("settings.billing")}: ${date(usage.data?.subscription?.period_end, lang)} · ${num(usage.data?.subscription?.seats ?? 0, lang)} ${t("users.title")}`}</span>
          <button type="button" className="btn-secondary" onClick={() => setConfirming(true)} disabled={busy}>
            {busy ? <Spinner /> : null}
            {t("settings.invoices")}
          </button>
        </div>
      </Card>

      {/* Issuing an invoice is a document the tenant will be asked to pay: it cannot be withdrawn
          from this screen, so it is confirmed before it goes out. */}
      <ConfirmDialog
        open={confirming}
        onClose={() => setConfirming(false)}
        onConfirm={() => {
          setConfirming(false);
          void generate();
        }}
        title={t("settings.invoiceConfirmTitle")}
        body={t("settings.invoiceConfirmBody")}
        confirmLabel={t("settings.invoices")}
        cancelLabel={t("common.cancel")}
        tone="primary"
      >
        <p className="rounded-md border border-line bg-surface-raised/60 px-3 py-2 text-sm text-ink">
          {`${usage.data?.plan ?? ""} · ${money(usage.data?.plan_price, "EGP", lang)}`}
        </p>
      </ConfirmDialog>

      <Card>
        <CardHeader title={t("settings.invoices")} subtitle={`${invoices.data?.items.length ?? 0}`} />
        {invoices.error ? (
          <ErrorState message={errorMessage(invoices.error)} onRetry={() => void invoices.refetch()} />
        ) : (
          <table className="table-dense">
            <thead>
              <tr>
                <th>#</th>
                <th>{t("common.total")}</th>
                <th>{t("common.status")}</th>
                <th>{t("common.date")}</th>
              </tr>
            </thead>
            <tbody>
              {(invoices.data?.items ?? []).map((invoice) => (
                <tr key={invoice.id}>
                  <td className="font-mono text-xs">{invoice.number}</td>
                  <td className="tabular text-sm">{money(invoice.amount, invoice.currency, lang)}</td>
                  <td><StatusChip status={invoice.status} /></td>
                  <td className="text-2xs">{date(invoice.issued_at, lang)}</td>
                </tr>
              ))}
              {(invoices.data?.items ?? []).length === 0 ? (
                <tr>
                  <td colSpan={4}>
                    <EmptyState title={t("common.empty")} description={t("settings.billing")} />
                  </td>
                </tr>
              ) : null}
            </tbody>
          </table>
        )}
      </Card>
    </div>
  );
}

export function Retention() {
  const { t } = useTranslation();
  const toast = useToast();
  const queryClient = useQueryClient();
  const { can } = useAuth();
  const retention = useQuery({
    queryKey: ["retention"],
    queryFn: () => api.get<RetentionPayload>("/api/v1/retention"),
    enabled: can(PERM.settingsUpdate),
  });
  const [edits, setEdits] = useState<Record<string, number>>({});
  const [busy, setBusy] = useState<string | null>(null);

  const save = async (entity: string, value: number) => {
    setBusy(entity);
    try {
      // Send the value the row is showing, not the edit buffer: an untouched row has no edit, and
      // sending `undefined` dropped the field and made the API refuse a save the screen had enabled.
      await api.put("/api/v1/retention", { entity, retain_days: value });
      await queryClient.invalidateQueries({ queryKey: ["retention"] });
      toast.push(t("settings.retentionSaved"), "ok");
    } catch (error) {
      toast.push(errorMessage(error), "danger");
    } finally {
      setBusy(null);
    }
  };

  if (retention.isLoading) return <LoadingBlock rows={4} />;
  if (retention.error) return <ErrorState message={errorMessage(retention.error)} onRetry={() => void retention.refetch()} />;

  const configured = new Map((retention.data?.items ?? []).map((row) => [row.entity, row.retain_days]));
  const entities = [...new Set([...RETENTION_ENTITIES, ...configured.keys()])];

  return (
    <Card>
      <CardHeader title={t("settings.retention")} subtitle={t("auth.trust")} />
      <table className="table-dense">
        <thead>
          <tr>
            <th>{t("settings.entity")}</th>
            <th className="text-end">{t("dashboard.days")}</th>
            <th className="text-end">{t("common.actions")}</th>
          </tr>
        </thead>
        <tbody>
          {entities.map((entity) => {
            const value = edits[entity] ?? configured.get(entity) ?? retention.data?.defaults.procurement_records_days ?? 365;
            return (
              <tr key={entity}>
                <td className="text-sm">
                  {t(`settings.retentionEntities.${entity}`, { defaultValue: entity.replaceAll("_", " ") })}
                </td>
                <td className="text-end">
                  <input
                    className="input w-24 py-1 text-end tabular"
                    inputMode="numeric"
                    min={30}
                    max={3650}
                    value={value}
                    onChange={(event) => setEdits((current) => ({ ...current, [entity]: Number(event.target.value) }))}
                    aria-label={`${entity} retention days`}
                  />
                </td>
                <td className="text-end">
                  <button
                    type="button"
                    className="btn-ghost text-2xs"
                    disabled={busy === entity || value < 30 || value > 3650}
                    onClick={() => void save(entity, value)}
                  >
                    {busy === entity ? <Spinner /> : <Save className="size-3" aria-hidden />}
                    {t("common.save")}
                  </button>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
      <div className="flex flex-wrap items-center justify-between gap-2 border-t border-line px-4 py-3 text-2xs text-ink-subtle">
        <span>{`${t("settings.retention")}: ${formatRange("30", "3650")} ${t("dashboard.days")}`}</span>
        <span>{`${t("settings.purgeAfter")}: ${retention.data?.defaults.purge_after_request_days ?? 30} ${t("dashboard.days")}`}</span>
      </div>
    </Card>
  );
}


/** Tenant switches for the channel layer and the AI voice features (never for the whole platform). */
function ChannelFeatures() {
  const { t, i18n } = useTranslation();
  const lang = (i18n.language === "ar" ? "ar" : "en") as AppLang;
  const { can } = useAuth();
  const toast = useToast();
  const queryClient = useQueryClient();
  const canWrite = can(PERM.settingsUpdate);

  const features = useQuery({
    queryKey: ["feature-flags"],
    queryFn: () => api.get<{ features: FeatureFlag[] }>("/api/v1/settings/features"),
  });

  const toggle = useMutation({
    mutationFn: (payload: { key: string; enabled: boolean }) =>
      api.patch("/api/v1/settings/features", { features: { [payload.key]: payload.enabled } }),
    onSuccess: async () => {
      toast.push(t("channels.featureSaved"), "ok");
      await queryClient.invalidateQueries({ queryKey: ["feature-flags"] });
    },
    onError: (error) => toast.push(errorMessage(error), "danger"),
  });

  return (
    <Card>
      <CardHeader title={t("channels.featuresTitle")} subtitle={t("channels.featuresHint")} />
      {features.isLoading ? (
        <LoadingBlock rows={5} />
      ) : features.error ? (
        <ErrorState message={errorMessage(features.error)} onRetry={() => void features.refetch()} />
      ) : (
        <ul className="divide-y divide-line/60">
          {(features.data?.features ?? []).map((flag) => (
            <li key={flag.key} className="flex flex-wrap items-center justify-between gap-2 px-4 py-3">
              <div className="min-w-0">
                <p className="text-sm text-ink">{lang === "ar" ? flag.label_ar : flag.label_en}</p>
                <p className="text-2xs text-ink-subtle">{flag.key}</p>
                {flag.global_enabled === false ? (
                  <p className="text-2xs text-[color:var(--warn-ink)]">{t("channels.featureGlobalOff")}</p>
                ) : null}
              </div>
              <label className="flex items-center gap-2 text-xs text-ink-muted">
                <input
                  type="checkbox"
                  checked={flag.enabled}
                  disabled={!canWrite || toggle.isPending || flag.global_enabled === false}
                  onChange={(event) => toggle.mutate({ key: flag.key, enabled: event.target.checked })}
                  aria-label={lang === "ar" ? flag.label_ar : flag.label_en}
                />
                {flag.enabled ? t("channels.featureOn") : t("channels.featureOff")}
              </label>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}
