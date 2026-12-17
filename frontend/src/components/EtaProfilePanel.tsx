import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Badge, Card, CardHeader, ErrorState, LoadingBlock, useToast } from "@/components/ui";
import { ShieldCheck } from "lucide-react";
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { api, errorMessage } from "@/lib/api";
import { PERM } from "@/lib/permissions";
import { useAuth } from "@/lib/session";

type Missing = { key: string; label: string };

type EtaProfile = {
  environment: string;
  taxpayer_registration_number: string;
  taxpayer_name: string;
  activity_code: string;
  branch_id: string;
  country: string;
  governate: string;
  region_city: string;
  street: string;
  building_number: string;
  postal_code: string;
  floor: string;
  room: string;
  landmark: string;
  additional_information: string;
  client_id: string;
  on_behalf_of: string;
  client_secret_masked: string;
  has_client_secret: boolean;
  has_seal_certificate: boolean;
  has_seal_private_key: boolean;
  verified_at: string;
  last_error: string;
  missing: Missing[];
  certificate?: { subject?: string; tax_id?: string; not_valid_after?: string; error?: string };
};

type ActivityCode = { code: string; description: string };

const PLAIN_FIELDS = [
  "taxpayer_registration_number",
  "taxpayer_name",
  "activity_code",
  "branch_id",
  "country",
  "governate",
  "region_city",
  "street",
  "building_number",
  "postal_code",
  "floor",
  "room",
  "landmark",
  "additional_information",
  "client_id",
  "on_behalf_of",
] as const;

const SECRET_FIELDS = [
  "client_secret",
  "seal_certificate_pem",
  "seal_private_key_pem",
  "seal_key_password",
] as const;

type PlainField = (typeof PLAIN_FIELDS)[number];
type SecretField = (typeof SECRET_FIELDS)[number];

const LABELS: Record<PlainField | SecretField, string> = {
  taxpayer_registration_number: "eta.registration",
  taxpayer_name: "eta.name",
  activity_code: "eta.activity",
  branch_id: "eta.branch",
  country: "eta.country",
  governate: "eta.governate",
  region_city: "eta.regionCity",
  street: "eta.street",
  building_number: "eta.building",
  postal_code: "eta.postal",
  floor: "eta.floor",
  room: "eta.room",
  landmark: "eta.landmark",
  additional_information: "eta.additional",
  client_id: "eta.clientId",
  on_behalf_of: "eta.onBehalf",
  client_secret: "eta.clientSecret",
  seal_certificate_pem: "eta.cert",
  seal_private_key_pem: "eta.key",
  seal_key_password: "eta.keyPassword",
};

const REQUIRED: (PlainField | SecretField)[] = [
  "taxpayer_registration_number",
  "taxpayer_name",
  "activity_code",
  "branch_id",
  "country",
  "governate",
  "region_city",
  "street",
  "building_number",
  "client_id",
  "client_secret",
  "seal_certificate_pem",
  "seal_private_key_pem",
];

const TEXTAREAS: SecretField[] = ["seal_certificate_pem", "seal_private_key_pem"];

export function EtaProfilePanel() {
  const { t } = useTranslation();
  const { can } = useAuth();
  const toast = useToast();
  const queryClient = useQueryClient();
  const canWrite = can(PERM.settingsUpdate);

  const profile = useQuery({
    queryKey: ["eta-profile"],
    queryFn: () => api.get<EtaProfile>("/api/v1/eta/profile"),
  });

  const [values, setValues] = useState<Record<string, string>>({});
  const [environment, setEnvironment] = useState("preprod");
  const [activityQuery, setActivityQuery] = useState("");

  useEffect(() => {
    if (!profile.data) return;
    const next: Record<string, string> = {};
    for (const key of PLAIN_FIELDS) next[key] = String(profile.data[key] ?? "");
    for (const key of SECRET_FIELDS) next[key] = "";
    setValues(next);
    setEnvironment(profile.data.environment || "preprod");
    setActivityQuery(profile.data.activity_code || "");
  }, [profile.data]);

  const activities = useQuery({
    queryKey: ["eta-activity-codes", activityQuery],
    queryFn: () =>
      api.get<{ items: ActivityCode[] }>(
        `/api/v1/eta/activity-codes?q=${encodeURIComponent(activityQuery)}`,
      ),
    enabled: activityQuery.trim().length >= 2,
  });

  const save = useMutation({
    mutationFn: () => {
      const body: Record<string, string> = { ...values, environment };
      return api.put<EtaProfile>("/api/v1/eta/profile", body);
    },
    onSuccess: async (data) => {
      toast.push(t("eta.saved"), "ok");
      queryClient.setQueryData(["eta-profile"], data);
      await queryClient.invalidateQueries({ queryKey: ["eta-profile"] });
    },
    onError: (error) => toast.push(errorMessage(error), "danger"),
  });

  const verify = useMutation({
    mutationFn: () => api.post<{ ok: boolean }>("/api/v1/eta/profile/verify", {}),
    onSuccess: async () => {
      toast.push(t("eta.verified"), "ok");
      await queryClient.invalidateQueries({ queryKey: ["eta-profile"] });
    },
    onError: (error) => toast.push(errorMessage(error), "danger"),
  });

  if (profile.isLoading) return <LoadingBlock rows={6} />;
  if (profile.error)
    return <ErrorState message={errorMessage(profile.error)} onRetry={() => void profile.refetch()} />;
  const data = profile.data;
  if (!data) return <ErrorState message={t("eta.loadFailed")} />;

  const missingList = data.missing ?? [];
  const missing = new Set(missingList.map((item) => item.key));

  return (
    <Card>
      <CardHeader title={t("eta.title")} subtitle={t("eta.hint")} />
      <div className="space-y-4 px-4 py-4">
        <div className="flex flex-wrap items-center gap-2">
          <Badge tone={missingList.length === 0 ? "ok" : "warn"}>
            {missingList.length === 0 ? t("eta.complete") : `${missingList.length} ${t("eta.missing")}`}
          </Badge>
          {data.verified_at ? (
            <span className="text-2xs text-ink-subtle">
              {t("eta.verifiedAt")}: {data.verified_at}
            </span>
          ) : null}
          {data.certificate?.tax_id ? (
            <span className="text-2xs text-ink-subtle" dir="ltr">
              {t("eta.certificate")}: {data.certificate.subject} · {data.certificate.not_valid_after}
            </span>
          ) : null}
          {data.last_error ? (
            <span className="text-2xs text-[color:var(--danger-ink)]">{data.last_error}</span>
          ) : null}
        </div>

        {missingList.length > 0 ? (
          <div className="rounded-lg border border-line/70 bg-surface-2/60 px-3 py-2">
            <p className="text-2xs uppercase tracking-wide text-ink-subtle">{t("eta.missing")}</p>
            <ul className="mt-1 list-inside list-disc text-xs text-ink-muted">
              {missingList.map((item) => (
                <li key={item.key}>{item.label}</li>
              ))}
            </ul>
          </div>
        ) : null}

        <div className="grid gap-3 sm:grid-cols-2">
          <label className="block text-xs text-ink-muted">
            {t("eta.environment")}
            <select
              className="input mt-1 w-full"
              value={environment}
              disabled={!canWrite}
              onChange={(event) => setEnvironment(event.target.value)}
            >
              <option value="preprod">{t("eta.preprod")}</option>
              <option value="prod">{t("eta.prod")}</option>
            </select>
          </label>
          {PLAIN_FIELDS.filter((key) => key !== "country").map((key) => (
            <label key={key} className="block text-xs text-ink-muted">
              {t(LABELS[key])}
              {REQUIRED.includes(key) ? <span className="text-[color:var(--danger-ink)]"> *</span> : null}
              <input
                className="input mt-1 w-full"
                dir={key.startsWith("client") || key === "on_behalf_of" ? "ltr" : undefined}
                value={values[key] ?? ""}
                disabled={!canWrite}
                aria-invalid={missing.has(key)}
                onChange={(event) => setValues({ ...values, [key]: event.target.value })}
              />
            </label>
          ))}
          <label className="block text-xs text-ink-muted">
            {t("eta.country")}
            <input
              className="input mt-1 w-full"
              dir="ltr"
              maxLength={2}
              value={values.country ?? "EG"}
              disabled={!canWrite}
              onChange={(event) => setValues({ ...values, country: event.target.value.toUpperCase() })}
            />
          </label>
        </div>

        <div className="rounded-lg border border-line/70 px-3 py-3">
          <p className="text-xs text-ink-muted">{t("eta.activityHint")}</p>
          <input
            className="input mt-1 w-full"
            dir="ltr"
            value={activityQuery}
            disabled={!canWrite}
            placeholder="4620"
            onChange={(event) => {
              setActivityQuery(event.target.value);
              setValues({ ...values, activity_code: event.target.value });
            }}
          />
          {activities.data && activities.data.items.length > 0 ? (
            <ul className="mt-2 space-y-1 text-2xs text-ink-subtle">
              {activities.data.items.slice(0, 5).map((item) => (
                <li key={item.code}>
                  <button
                    type="button"
                    className="text-start underline-offset-2 hover:underline"
                    onClick={() => {
                      setActivityQuery(item.code);
                      setValues({ ...values, activity_code: item.code });
                    }}
                  >
                    {item.code} — {item.description}
                  </button>
                </li>
              ))}
            </ul>
          ) : null}
        </div>

        <div className="grid gap-3">
          {SECRET_FIELDS.map((key) => (
            <label key={key} className="block text-xs text-ink-muted">
              {t(LABELS[key])}
              {REQUIRED.includes(key) ? <span className="text-[color:var(--danger-ink)]"> *</span> : null}
              {key === "client_secret" && data.has_client_secret ? (
                <span className="ms-2 text-2xs text-ink-subtle" dir="ltr">
                  {data.client_secret_masked}
                </span>
              ) : null}
              {TEXTAREAS.includes(key) ? (
                <textarea
                  className="input mt-1 w-full font-mono text-2xs"
                  dir="ltr"
                  rows={4}
                  placeholder={t("eta.keepSecret")}
                  value={values[key] ?? ""}
                  disabled={!canWrite}
                  onChange={(event) => setValues({ ...values, [key]: event.target.value })}
                />
              ) : (
                <input
                  className="input mt-1 w-full"
                  type="password"
                  dir="ltr"
                  autoComplete="new-password"
                  placeholder={t("eta.keepSecret")}
                  value={values[key] ?? ""}
                  disabled={!canWrite}
                  onChange={(event) => setValues({ ...values, [key]: event.target.value })}
                />
              )}
            </label>
          ))}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            className="btn-primary"
            disabled={!canWrite || save.isPending}
            onClick={() => save.mutate()}
          >
            {t("eta.save")}
          </button>
          <button
            type="button"
            className="btn-secondary"
            disabled={!canWrite || verify.isPending || missingList.length > 0}
            onClick={() => verify.mutate()}
          >
            <ShieldCheck className="me-1 inline size-4" aria-hidden />
            {t("eta.verify")}
          </button>
        </div>
      </div>
    </Card>
  );
}
