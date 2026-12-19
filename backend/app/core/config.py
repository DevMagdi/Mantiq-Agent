"""Application configuration (12-factor, env driven)."""
from __future__ import annotations

import secrets
from functools import lru_cache
from pathlib import Path
from typing import ClassVar

from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]
REPO_DIR = BACKEND_DIR.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=(".env", "../.env"), extra="ignore", case_sensitive=False)

    # --- core ---
    rate_limit_enabled: bool = True
    rate_limit_per_minute: int = 240
    # Unauthenticated traffic is bucketed per client IP. The default is deliberately generous: one
    # corporate NAT (a whole office, or a load balancer) can legitimately produce hundreds of
    # requests a minute, and a per-IP cap that throttles a tenant is a bug, not a defence.
    rate_limit_anonymous_per_minute: int = 600
    # Sign-in is bucketed twice: per account (credential stuffing against one user) and per IP
    # (mass attempts from one host) — the per-IP cap allows a full office to arrive at 08:00.
    rate_limit_login_per_account: int = 10
    rate_limit_login_per_ip: int = 120
    # ``memory`` is exact for one replica; ``redis`` shares one sliding window across replicas.
    rate_limit_backend: str = "memory"
    # Argon2id cost. The defaults are the production ones; the test suite lowers them because a
    # suite that spends a fifth of its wall clock hashing passwords measures argon2, not the product.
    argon2_time_cost: int = 3
    argon2_memory_cost: int = 65536
    argon2_parallelism: int = 4
    public_base_url: str = "http://localhost:5173"
    app_name: str = "Smart Procurement"
    app_env: str = "dev"  # dev | staging | prod
    api_prefix: str = "/api/v1"
    secret_key: str = ""
    access_token_ttl_minutes: int = 60
    refresh_token_ttl_days: int = 14
    require_mfa: bool = False

    # --- data ---
    # PostgreSQL 16 is the supported database. SQLite exists only for the test suite and for
    # sandboxes without a PostgreSQL server, and must be opted into explicitly.
    database_url: str = "postgresql+asyncpg://procureai:change-me@localhost:5432/procureai"
    #: Optional DSN for the authentication lookup only. When the application connects as a
    #: least-privilege role (row-level security enforced), that role cannot see `app_user` before a
    #: tenant is known, so sign-in would be impossible. A deployment sets this to a role that may
    #: bypass RLS for exactly this lookup; empty means "use the main connection" (dev, tests, SQLite).
    auth_database_url: str = ""
    #: The connection an operator reads platform audit rows on: the ones with no tenant (`tenant_id
    #: IS NULL`), such as a webhook from a number that matches no tenant. The application role cannot
    #: read them and should not: migration 0036 grants a SELECT policy on exactly those rows to
    #: `procureai_operator`, and a deployment sets this to a login role that inherits it. Empty means
    #: no operator connection is configured, and the one test that needs it fails rather than skips.
    operator_database_url: str = ""
    #: Where `procureai bootstrap` saves the passwords it generated, for a developer to pick up.
    #: Relative paths resolve against the working directory, which is the only directory a deployment
    #: can count on: the file is a convenience, never required, so a container that cannot write it
    #: gets one clear warning instead of a PermissionError from the middle of bootstrap.
    dev_credentials_path: str = ""
    #: Run `alembic upgrade head` at API startup. Off when the deployment runs migrations as a
    #: separate job with the owning role (the compose `migrate` service), because the application
    #: role must not have DDL rights.
    run_migrations_on_start: bool = True
    allow_sqlite_fallback: bool = False
    db_pool_size: int = 10
    db_max_overflow: int = 20
    db_pool_recycle_seconds: int = 1800
    db_statement_timeout_ms: int = 15000
    redis_url: str = "redis://localhost:6379/0"
    tenant_rls_enabled: bool = True
    demo_seed_on_start: bool = False

    # --- bootstrap (Section 5) ---
    bootstrap_on_start: bool = True
    bootstrap_demo_tenant: bool = True
    bootstrap_superadmin_email: str = "owner@mantiq.tech"
    bootstrap_superadmin_password: str = ""
    bootstrap_admin_email: str = "admin@pilot.procureai"
    bootstrap_admin_password: str = ""
    bootstrap_demo_password: str = "Demo!Pilot2026"

    # --- external providers (all optional: Fake adapters are the default) ---
    llm_provider: str = "fake"  # fake | anthropic | openai_compatible
    llm_api_key: str = ""
    llm_model: str = "claude-sonnet-4-5"
    llm_base_url: str = ""
    # Per-attempt HTTP timeout for every LLM call. A slow self-hosted model and a throttled gateway
    # need different patience, and a request must never hang for minutes on a hard-coded value.
    llm_timeout_seconds: float = 90.0
    search_provider: str = "fake"  # fake | serpapi | brave
    search_api_key: str = ""
    # Synthetic supplier candidates must be deliberately enabled for local/test work. This is
    # independent of ALLOW_FAKE_PROVIDERS and is never honored in staging or production.
    allow_fake_search: bool = False
    allow_fake_ocr: bool = False
    allow_fake_stt: bool = False
    # Sanctions screening needs a list to screen against. Empty means none is loaded, and the
    # platform says so ("not configured") instead of reporting every supplier as clear.
    # A JSON file: [{"name": ..., "program": "OFAC", "country": "RU"}, ...].
    sanctions_list_file: str = ""
    email_provider: str = "fake"  # fake | smtp
    smtp_host: str = "localhost"
    smtp_port: int = 1025
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = "rfq@procureai.local"
    #: TLS on the SMTP connection. Unset means "decide by port": implicit TLS on 465, STARTTLS
    #: everywhere else except the conventional plaintext ports (25 for a relay, 1025 for the local
    #: development mailbox). A deployment that must send in the clear says so here, explicitly.
    smtp_use_tls: bool | None = None
    # Production must never fall back to a fake adapter. `APP_ENV=prod|staging` makes every
    # unconfigured provider a hard startup error (see app/core/providers.py); the flag below is the
    # only way to opt out, and it exists for local demos, not for deployments.
    allow_fake_providers: bool = False
    whatsapp_provider: str = "fake"  # fake | cloud_api | twilio
    whatsapp_token: str = ""
    whatsapp_phone_id: str = ""
    whatsapp_verify_token: str = "verify-me"
    #: Shared secret for the e-mail inbound webhook. WhatsApp and Twilio sign their payloads; an
    #: e-mail relay has nothing to sign with, so the relay and this API share a key and the body is
    #: HMAC-SHA256'd with it (`x-inbound-signature`). Empty in dev, where the relay is a local script;
    #: required in staging and production, where an unsigned webhook is a stranger writing into a
    #: tenant's pipeline.
    inbound_email_secret: str = ""
    whatsapp_app_secret: str = ""
    # A published WhatsApp Flow id gives suppliers a structured quote form; without one the
    # provider falls back to an approved template that asks for the same three numbers.
    whatsapp_quote_flow_id: str = ""
    # Phase 3 channel + AI-voice master switches. Both layers must agree: this global switch AND
    # the tenant feature flag (tenant.settings["features"]) before a channel or AI feature is used.
    whatsapp_enabled: bool = True
    # Pilot defaults: the AI-voice surfaces play a scripted, pre-recorded transcript (there is no live
    # audio in the pilot), so both are off unless an operator opts in. Nothing was deleted: setting
    # these to true restores the phase-3 behaviour exactly.
    voice_ai_enabled: bool = False
    voice_assistant_enabled: bool = False
    whatsapp_daily_cap: int = 400
    whatsapp_session_window_hours: int = 24
    telephony_provider: str = "fake"  # fake | twilio
    telephony_sid: str = ""
    telephony_token: str = ""
    telephony_from: str = ""
    # Twilio is one account for voice, WhatsApp and SMS. The canonical variables are TWILIO_*; the
    # older TELEPHONY_* names are kept as aliases so an existing deployment does not break.
    twilio_account_sid: str = ""
    twilio_auth_token: str = ""
    twilio_whatsapp_from: str = ""   # e.g. whatsapp:+14155238886
    twilio_sms_from: str = ""        # e.g. +14155238886
    # The public URL Twilio signs (behind a proxy the request URL is the internal one, which would
    # make every signature check fail). e.g. https://api.example.com/api/v1/inbound/whatsapp
    twilio_webhook_url: str = ""
    # Point every Twilio call at a gateway or a regional edge (default https://api.twilio.com).
    twilio_base_url: str = "https://api.twilio.com"
    sms_provider: str = "fake"       # fake | twilio
    # Live updates fan out through Redis pub/sub so every replica sees every event. Disabling this
    # is only correct for a single process; the startup check refuses it in prod/staging.
    ws_fanout_enabled: bool = True
    ocr_provider: str = "fake"  # fake | tesseract
    stt_provider: str = "fake"  # fake | whisper
    payment_provider: str = "fake"  # fake | stripe
    stripe_key: str = ""
    erp_provider: str = "file"  # file | odoo

    # --- accounting module ---
    # A deployment-level switch, deliberately *not* a tenant feature flag: when it is off the
    # accounting surface does not exist at all (no router, no OpenAPI paths, no permissions, no
    # journal side effects), and a tenant administrator has no way to discover or enable it. The
    # code, the tables and the migrations are kept; turning this on restores phase-2 behaviour.
    accounting_enabled: bool = False
    # Commitment control (budgets). Off by default: an existing install keeps working, and turning
    # it on never retroactively blocks a document that is already in flight.
    budget_enforcement_enabled: bool = False

    # --- security ---
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    max_upload_mb: int = 20
    encryption_master_key: str = ""
    aws_storage_bucket: str = ""
    aws_endpoint: str = ""
    aws_access_key: str = ""
    aws_secret_key: str = ""

    # --- misc ---
    public_app_url: str = "http://localhost:5173"
    default_timezone: str = "Africa/Cairo"
    # Outbound supplier contact window, local to the tenant timezone. The policy engine blocks
    # autonomous sends outside it; tests widen it so the suite never depends on the wall clock.
    contact_hours_start: int = 7
    contact_hours_end: int = 21
    sentry_dsn: str = ""
    otel_enabled: bool = False

    # --- embeddings (optional). Off means lexical / trigram search, never a fake vector. ---
    embedding_provider: str = "off"  # off | openai_compatible
    embedding_model: str = "text-embedding-3-small"
    embedding_api_key: str = ""
    embedding_base_url: str = ""
    embedding_dimensions: int = 1536

    # --- enterprise SSO (OIDC). Off until an identity provider is configured. ---
    # A successful login never creates a user: the address must already exist in the tenant.
    sso_enabled: bool = False
    oidc_issuer_url: str = ""
    oidc_client_id: str = ""
    oidc_client_secret: str = ""
    oidc_redirect_uri: str = ""

    @property
    def is_prod(self) -> bool:
        return self.app_env.lower() in {"prod", "production"}

    @property
    def strict_providers(self) -> bool:
        """True when a missing credential must stop the process instead of degrading to a fake.

        Dev and test keep deterministic fakes selected by their feature-specific settings. The broad
        `ALLOW_FAKE_PROVIDERS=true` override disables the generic strict check; `assert_ready()` logs
        that override and still enforces the stricter search configuration gate.
        """
        if self.allow_fake_providers:
            return False
        return self.app_env.lower() in {"prod", "production", "staging"}

    #: The password the demo dataset ships with. It is public (it is in the README), so its presence in
    #: a real deployment would hand every demo account to anyone who reads the documentation.
    DEMO_PASSWORD_DEFAULT: ClassVar[str] = "Demo!Pilot2026"

    def demo_password_is_default(self) -> bool:
        return (self.bootstrap_demo_password or "") == self.DEMO_PASSWORD_DEFAULT

    def demo_refusal(self) -> str:
        """Why demo data must not be created here, or "" when it is allowed."""
        if self.is_prod:
            return "refusing to create demo data in production"
        if self.app_env.lower() == "staging":
            return "refusing to create demo data in staging"
        return ""

    def assert_demo_credentials_are_safe(self) -> None:
        """Fail fast when a real deployment still carries the public demo password.

        A staging/production box with the shipped demo password in effect is a login that anybody who
        read the README can use. Starting is worse than not starting, so this raises. Dev and test are
        untouched. `ALLOW_FAKE_PROVIDERS` deliberately does not matter here: it excuses fake adapters,
        never a published password.
        """
        if self.app_env.lower() not in {"prod", "production", "staging"}:
            return
        if self.demo_password_is_default():
            raise RuntimeError(
                "BOOTSTRAP_DEMO_PASSWORD is still the public demo default "
                f"({self.DEMO_PASSWORD_DEFAULT!r}) while APP_ENV={self.app_env}. Set a real password "
                "or remove the demo accounts before starting a real deployment."
            )

    def twilio_credentials(self) -> tuple[str, str]:
        """TWILIO_ACCOUNT_SID/TWILIO_AUTH_TOKEN, with the legacy TELEPHONY_* names as aliases."""
        return (self.twilio_account_sid or self.telephony_sid,
                self.twilio_auth_token or self.telephony_token)

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    def resolved_secret(self) -> str:
        if self.secret_key:
            return self.secret_key
        # Dev fallback: ephemeral per-process key (sessions do not survive restart).
        return secrets.token_urlsafe(48)


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
