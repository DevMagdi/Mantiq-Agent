import { ArrowRight, CheckCircle2, ShieldCheck, Sparkles } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { Navigate, useNavigate, useSearchParams } from "react-router-dom";
import { errorMessage } from "@/lib/api";
import { useAuth } from "@/lib/session";
import { Brand } from "@/components/Brand";
import { Spinner } from "@/components/ui";

/**
 * The demo's sign-in list.
 *
 * A visitor who lands on the demo has to be able to reach every role, so the screen names each
 * account and what it is for instead of describing four of them in a paragraph. The addresses are
 * the seeded ones (`services/seed.py`), the password is shared, and the administrator is listed
 * apart from the seven role accounts because it is not one of them: it stands above every layer.
 */
const DEMO_PASSWORD = "Mantiq!Demo2026";
const DEMO_ACCOUNTS: { email: string; role: string }[] = [
  { email: "manager@nile.example.com", role: "auth.demoRoles.manager" },
  { email: "buyer@nile.example.com", role: "auth.demoRoles.buyer" },
  { email: "requester@nile.example.com", role: "auth.demoRoles.requester" },
  { email: "finance@nile.example.com", role: "auth.demoRoles.finance" },
  { email: "storekeeper@nile.example.com", role: "auth.demoRoles.warehouse" },
  { email: "controller@nile.example.com", role: "auth.demoRoles.controller" },
  { email: "auditor@nile.example.com", role: "auth.demoRoles.auditor" },
];

const SSO_ERRORS: Record<string, string> = {
  unknown_user: "auth.ssoUnknown",
  mfa: "auth.ssoMfa",
};

export default function LoginPage() {
  const { t } = useTranslation();
  const { login, verifyMfa, status, challenge } = useAuth();
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [slug, setSlug] = useState("");
  const [ssoEnabled, setSsoEnabled] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    const token = params.get("sso_error");
    if (!token) return;
    const key = SSO_ERRORS[token] ?? "auth.ssoError";
    setError(t(key));
  }, [params, t]);

  useEffect(() => {
    let cancelled = false;
    fetch("/api/v1/auth/sso/config")
      .then((response) => (response.ok ? response.json() : { enabled: false }))
      .then((body: { enabled?: boolean }) => {
        if (!cancelled) setSsoEnabled(Boolean(body.enabled));
      })
      .catch(() => {
        if (!cancelled) setSsoEnabled(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  if (status === "authenticated") return <Navigate to="/" replace />;

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      const result = await login(email.trim(), password);
      if (!result.mfa) navigate("/", { replace: true });
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const submitMfa = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      await verifyMfa(code.trim());
      navigate("/", { replace: true });
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="grid min-h-screen lg:grid-cols-2">
      {/* Brand panel */}
      <section className="relative hidden flex-col justify-between overflow-hidden border-e border-[color:var(--line)] bg-[color:var(--navy-900)] p-12 text-white lg:flex">
        {/* Two soft gold pools + a faint engineering grid: depth without a photograph. */}
        <div
          className="pointer-events-none absolute inset-0 opacity-[0.16]"
          style={{
            backgroundImage:
              "radial-gradient(circle at 16% 18%, var(--gold) 0, transparent 40%), radial-gradient(circle at 84% 82%, var(--gold) 0, transparent 44%)",
          }}
          aria-hidden
        />
        <div
          className="pointer-events-none absolute inset-0 opacity-[0.35]"
          style={{
            backgroundImage:
              "linear-gradient(to right, rgba(255,255,255,0.05) 1px, transparent 1px), linear-gradient(to bottom, rgba(255,255,255,0.05) 1px, transparent 1px)",
            backgroundSize: "56px 56px",
            maskImage: "radial-gradient(ellipse at 30% 30%, black 0, transparent 72%)",
            WebkitMaskImage: "radial-gradient(ellipse at 30% 30%, black 0, transparent 72%)",
          }}
          aria-hidden
        />
        <Brand />
        <div className="relative max-w-md">
          <p className="mb-3 inline-flex items-center gap-2 rounded-full border border-gold/40 px-3 py-1 text-2xs uppercase tracking-[0.2em] text-[color:var(--gold-300)]">
            <Sparkles className="size-3" aria-hidden /> {t("app.tagline")}
          </p>
          <h1 className="text-3xl font-semibold leading-snug">{t("auth.brandTitle")}</h1>
          <p className="mt-3 text-sm text-[color:var(--ink-muted)]">{t("auth.brandSubtitle")}</p>
          <ul className="mt-8 space-y-3">
            {(t("auth.highlights", { returnObjects: true }) as unknown as string[]).map((item) => (
              <li key={item} className="flex items-start gap-2 text-sm text-white/90">
                <CheckCircle2 className="mt-0.5 size-4 shrink-0 text-gold" aria-hidden />
                <span>{item}</span>
              </li>
            ))}
          </ul>
        </div>
        <p className="relative flex items-center gap-2 text-2xs text-[color:var(--ink-subtle)]">
          <ShieldCheck className="size-4" aria-hidden />
          {t("auth.trust")}
        </p>
      </section>

      {/* Form panel */}
      <section className="relative flex items-center justify-center bg-surface px-5 py-12">
        <div className="w-full max-w-sm">
          <div className="mb-8 lg:hidden">
            <Brand />
          </div>
          <h2 className="text-2xl font-semibold text-ink">{challenge ? t("auth.mfaTitle") : t("auth.title")}</h2>
          <p className="mt-1 text-sm text-ink-muted">{t("auth.subtitle")}</p>

          {challenge ? (
            <form className="mt-6 space-y-4" onSubmit={submitMfa}>
              <div>
                <label className="label" htmlFor="code">
                  {t("auth.mfaCode")}
                </label>
                <input
                  id="code"
                  className="input tabular tracking-[0.3em]"
                  inputMode="numeric"
                  autoComplete="one-time-code"
                  value={code}
                  onChange={(event) => setCode(event.target.value)}
                  required
                />
              </div>
              {error ? (
                <p role="alert" className="text-sm text-[color:var(--danger-ink)]">
                  {error}
                </p>
              ) : null}
              <button className="btn-primary w-full" type="submit" disabled={busy}>
                {busy ? <Spinner /> : null}
                {t("auth.mfaVerify")}
              </button>
            </form>
          ) : (
            <form className="mt-6 space-y-4" onSubmit={submit}>
              <div>
                <label className="label" htmlFor="email">
                  {t("auth.email")}
                </label>
                <input
                  id="email"
                  type="email"
                  className="input"
                  autoComplete="username"
                  dir="ltr"
                  value={email}
                  onChange={(event) => setEmail(event.target.value)}
                  required
                />
              </div>
              <div>
                <label className="label" htmlFor="password">
                  {t("auth.password")}
                </label>
                <input
                  id="password"
                  type="password"
                  className="input"
                  autoComplete="current-password"
                  value={password}
                  onChange={(event) => setPassword(event.target.value)}
                  required
                  minLength={8}
                />
              </div>
              {error ? (
                <p role="alert" className="text-sm text-[color:var(--danger-ink)]">
                  {error}
                </p>
              ) : null}
              <button className="btn-primary w-full" type="submit" disabled={busy}>
                {busy ? <Spinner /> : null}
                {busy ? t("auth.signingIn") : t("auth.signIn")}
                <ArrowRight className="size-4 rtl:rotate-180" aria-hidden />
              </button>
            </form>
          )}
          {ssoEnabled && !challenge ? (
            <form
              className="mt-4 space-y-3 border-t border-[color:var(--line)] pt-4"
              onSubmit={(event) => {
                event.preventDefault();
                const company = slug.trim().toLowerCase();
                if (company) window.location.assign(`/api/v1/auth/sso/${encodeURIComponent(company)}/login`);
              }}
            >
              <label className="label" htmlFor="company">
                {t("auth.ssoSlug")}
              </label>
              <input
                id="company"
                className="input"
                dir="ltr"
                autoComplete="organization"
                value={slug}
                onChange={(event) => setSlug(event.target.value)}
                required
              />
              <button className="btn-secondary w-full" type="submit">
                {t("auth.sso")}
              </button>
            </form>
          ) : null}
          <div className="mt-6 rounded-lg border border-[color:var(--line)] bg-surface p-3">
            <p className="text-2xs leading-relaxed text-ink-subtle">{t("auth.demoHint")}</p>
            <p className="mt-1 text-2xs text-ink-subtle">
              {`${t("auth.demoPassword")}: `}
              <span className="font-medium text-ink" dir="ltr">{DEMO_PASSWORD}</span>
            </p>
            <ul className="mt-2 grid gap-x-4 gap-y-1 text-2xs text-ink-muted sm:grid-cols-2">
              {DEMO_ACCOUNTS.map((account) => (
                <li key={account.email} className="flex min-w-0 items-baseline justify-between gap-2">
                  <span className="truncate" dir="ltr" title={account.email}>{account.email}</span>
                  <span className="shrink-0 text-ink-subtle">{t(account.role)}</span>
                </li>
              ))}
            </ul>
          </div>
        </div>
      </section>
    </div>
  );
}
