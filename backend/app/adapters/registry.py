"""Adapter factory: environment-driven, and honest about what it can build.

Rules, in order of importance:

1. **A fake is never a silent fallback in a real deployment.** `APP_ENV=prod|staging` (unless
   `ALLOW_FAKE_PROVIDERS=true` is set on purpose) turns a missing credential into
   :class:`~app.core.providers.ProviderNotConfigured` here — and, earlier and louder, into a startup
   failure via :func:`app.core.providers.assert_ready`. Dev/test retain deterministic fakes for
   offline workflows; supplier search is stricter and requires its own `ALLOW_FAKE_SEARCH=true` opt-in.
2. **Every branch is a real client.** The provider names map to the HTTP/API implementations
   (`CloudWhatsAppProvider`, `TwilioWhatsAppProvider`, `TwilioSmsProvider`, `SmtpEmailProvider`,
   `TwilioTelephonyProvider`, `AnthropicProvider`, …); nothing in this file pretends.
3. **One place decides.** `app/core/providers.py` owns the requirement table; this factory only asks
   it what is missing, so the CLI `doctor`, the startup check and the runtime error agree.
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from app.adapters.email import FakeEmailProvider, SmtpEmailProvider
from app.adapters.erp_fx_payment import (
    FakePaymentGateway,
    FileExchangeConnector,
    HttpFxProvider,
    LocalStorage,
    OdooConnector,
    S3Storage,
    StaticFxProvider,
    StripeGateway,
)
from app.adapters.search import build_search_provider
from app.adapters.telephony_ocr_stt import (
    FakeOcrProvider,
    FakeSttProvider,
    FakeTelephonyProvider,
    TesseractOcrProvider,
    TwilioTelephonyProvider,
    WhisperSttProvider,
)
from app.adapters.twilio import FakeSmsProvider, TwilioSmsProvider, TwilioWhatsAppProvider
from app.adapters.whatsapp import CloudWhatsAppProvider, FakeWhatsAppProvider
from app.core.config import settings
from app.core.providers import FAKE_PROVIDERS, ProviderNotConfigured

log = logging.getLogger("procureai.adapters")


def _missing(*names_and_values: tuple[str, str | None]) -> list[str]:
    return [name for name, value in names_and_values if not (value or "").strip()]


def _refuse_or_fake(adapter: str, selection: str, missing: list[str], fake: Any) -> Any:
    """The heart of the rule: refuse in a real deployment, degrade only in dev/test."""
    if settings.strict_providers:
        raise ProviderNotConfigured(
            f"{adapter}: {selection} is not configured (missing {', '.join(missing) or 'credentials'}). "
            f"APP_ENV={settings.app_env} requires the real provider; set the variables or set "
            "ALLOW_FAKE_PROVIDERS=true for a deliberately fake deployment.",
            problems=[f"{adapter}: missing {', '.join(missing)}"],
        )
    log.warning("%s: %s is not configured (missing %s); using the fake adapter because "
                "APP_ENV=%s does not require the real provider", adapter, selection,
                ", ".join(missing) or "credentials", settings.app_env)
    return fake


def smtp_tls(port: int) -> bool:
    """The platform mailbox's TLS choice: the setting when it is set, otherwise decided by the port."""
    from app.services.email_provider import default_use_tls

    return bool(settings.smtp_use_tls) if settings.smtp_use_tls is not None else default_use_tls(port)


def _build_email() -> Any:
    if settings.email_provider == "smtp":
        missing = _missing(("SMTP_HOST", settings.smtp_host),
                           ("SMTP_FROM", settings.smtp_from))
        if not missing:
            return SmtpEmailProvider(settings.smtp_host, settings.smtp_port, settings.smtp_user,
                                     settings.smtp_password, settings.smtp_from,
                                     use_tls=smtp_tls(settings.smtp_port))
        return _refuse_or_fake("email", "EMAIL_PROVIDER=smtp", missing, FakeEmailProvider())
    return _unconfigured("email", "EMAIL_PROVIDER", FakeEmailProvider())


def _build_whatsapp() -> Any:
    provider = (settings.whatsapp_provider or "fake").lower()
    if provider == "cloud_api":
        missing = _missing(("WHATSAPP_TOKEN", settings.whatsapp_token),
                           ("WHATSAPP_PHONE_ID", settings.whatsapp_phone_id))
        if not missing:
            return CloudWhatsAppProvider(settings.whatsapp_token, settings.whatsapp_phone_id,
                                         settings.whatsapp_app_secret,
                                         settings.whatsapp_quote_flow_id)
        return _refuse_or_fake("whatsapp", "WHATSAPP_PROVIDER=cloud_api", missing,
                               FakeWhatsAppProvider(settings.whatsapp_verify_token))
    if provider == "twilio":
        sid, token = settings.twilio_credentials()
        missing = _missing(("TWILIO_ACCOUNT_SID", sid), ("TWILIO_AUTH_TOKEN", token),
                           ("TWILIO_WHATSAPP_FROM", settings.twilio_whatsapp_from))
        if not missing:
            return TwilioWhatsAppProvider(sid, token, settings.twilio_whatsapp_from,
                                          base_url=settings.twilio_base_url)
        return _refuse_or_fake("whatsapp", "WHATSAPP_PROVIDER=twilio", missing,
                               FakeWhatsAppProvider(settings.whatsapp_verify_token))
    return _unconfigured("whatsapp", "WHATSAPP_PROVIDER", FakeWhatsAppProvider(settings.whatsapp_verify_token))


def _build_sms() -> Any:
    provider = (settings.sms_provider or "fake").lower()
    if provider == "twilio":
        sid, token = settings.twilio_credentials()
        missing = _missing(("TWILIO_ACCOUNT_SID", sid), ("TWILIO_AUTH_TOKEN", token),
                           ("TWILIO_SMS_FROM", settings.twilio_sms_from))
        if not missing:
            return TwilioSmsProvider(sid, token, settings.twilio_sms_from,
                                     base_url=settings.twilio_base_url)
        return _refuse_or_fake("sms", "SMS_PROVIDER=twilio", missing, FakeSmsProvider())
    return _unconfigured("sms", "SMS_PROVIDER", FakeSmsProvider())


def _build_telephony() -> Any:
    provider = (settings.telephony_provider or "fake").lower()
    if provider == "twilio":
        sid, token = settings.twilio_credentials()
        missing = _missing(("TWILIO_ACCOUNT_SID", sid), ("TWILIO_AUTH_TOKEN", token),
                           ("TELEPHONY_FROM", settings.telephony_from))
        if not missing:
            return TwilioTelephonyProvider(sid, token, settings.telephony_from,
                                           base_url=settings.twilio_base_url)
        return _refuse_or_fake("telephony", "TELEPHONY_PROVIDER=twilio", missing,
                               FakeTelephonyProvider())
    return _unconfigured("telephony", "TELEPHONY_PROVIDER", FakeTelephonyProvider())


def _build_ocr() -> Any:
    provider = (settings.ocr_provider or "").strip().lower()
    if provider == "tesseract":
        return TesseractOcrProvider()
    if provider in FAKE_PROVIDERS:
        return _explicit_fake_fixture("ocr", "OCR_PROVIDER", settings.allow_fake_ocr,
                                      "ALLOW_FAKE_OCR", FakeOcrProvider())
    raise ProviderNotConfigured(
        f"ocr: unsupported OCR_PROVIDER={settings.ocr_provider}; set OCR_PROVIDER=tesseract or fake.",
        problems=[f"ocr: unsupported OCR_PROVIDER={settings.ocr_provider}"],
    )


def _build_stt() -> Any:
    provider = (settings.stt_provider or "").strip().lower()
    if provider == "whisper":
        missing = _missing(("LLM_BASE_URL", settings.llm_base_url),
                           ("LLM_API_KEY", settings.llm_api_key))
        if missing:
            raise ProviderNotConfigured(
                f"stt: STT_PROVIDER=whisper requires {', '.join(missing)}; set these values instead "
                "of using a fixture transcript.",
                problems=[f"stt: STT_PROVIDER=whisper missing {', '.join(missing)}"],
            )
        return WhisperSttProvider(settings.llm_base_url, settings.llm_api_key)
    if provider in FAKE_PROVIDERS:
        return _explicit_fake_fixture("stt", "STT_PROVIDER", settings.allow_fake_stt,
                                      "ALLOW_FAKE_STT", FakeSttProvider())
    raise ProviderNotConfigured(
        f"stt: unsupported STT_PROVIDER={settings.stt_provider}; set STT_PROVIDER=whisper or fake.",
        problems=[f"stt: unsupported STT_PROVIDER={settings.stt_provider}"],
    )


def _explicit_fake_fixture(adapter: str, selection: str, enabled: bool, opt_in: str,
                           fake: Any) -> Any:
    """Allow synthetic document/speech fixtures only through their own local/test opt-in."""
    if settings.app_env.strip().lower() in {"staging", "prod", "production"}:
        raise ProviderNotConfigured(
            f"{adapter}: {selection}=fake is forbidden in staging and production; configure the "
            f"real provider instead.",
            problems=[f"{adapter}: fake fixture forbidden in APP_ENV={settings.app_env}"],
        )
    if not enabled:
        raise ProviderNotConfigured(
            f"{adapter}: fake fixtures are disabled. For local/test data only, set {opt_in}=true.",
            problems=[f"{adapter}: {opt_in} is not enabled"],
        )
    log.warning("%s: using synthetic fixture output because %s=true", adapter, opt_in)
    return fake


def _build_search() -> Any:
    provider = (settings.search_provider or "").strip().lower()
    # The search factory enforces its own fake-only dev/test opt-in, regardless of the broader
    # ALLOW_FAKE_PROVIDERS escape hatch.
    return build_search_provider(provider, settings.search_api_key)


def _build_erp() -> Any:
    if settings.erp_provider == "odoo":
        if settings.llm_base_url:
            return OdooConnector(settings.llm_base_url, "odoo", "admin", settings.llm_api_key)
        return _refuse_or_fake("erp", "ERP_PROVIDER=odoo", ["LLM_BASE_URL"],
                               FileExchangeConnector())
    return FileExchangeConnector()


def _build_fx() -> Any:
    return StaticFxProvider() if not settings.strict_providers else HttpFxProvider()


def _build_payment() -> Any:
    provider = (settings.payment_provider or "fake").lower()
    if provider == "stripe":
        if not (settings.stripe_key or "").strip():
            raise ProviderNotConfigured(
                "payment: PAYMENT_PROVIDER=stripe requires STRIPE_KEY; refusing to report a fake "
                "payment as successful. Set STRIPE_KEY for Stripe or select PAYMENT_PROVIDER=fake "
                "only for an intentional fake run.",
                problems=["payment: PAYMENT_PROVIDER=stripe has no STRIPE_KEY"],
            )
        return StripeGateway(settings.stripe_key)
    if provider == "paymob":
        raise ProviderNotConfigured(
            "payment: PAYMOB credentials are not configured; PAYMENT_PROVIDER=paymob is an "
            "unconfigured adapter in this build. It must not verify webhooks with an empty HMAC "
            "secret; use a configured Stripe provider or an intentional fake run.",
            problems=["payment: PAYMOB credentials are not configured"],
        )
    return _unconfigured("payment", "PAYMENT_PROVIDER", FakePaymentGateway())


def _build_storage() -> Any:
    bucket = getattr(settings, "aws_storage_bucket", "")
    if bucket:
        return S3Storage(bucket, getattr(settings, "aws_endpoint", ""),
                         getattr(settings, "aws_access_key", ""),
                         getattr(settings, "aws_secret_key", ""))
    if settings.strict_providers:
        from app.core.providers import storage_problem

        raise ProviderNotConfigured(storage_problem(settings), problems=[storage_problem(settings)])
    return LocalStorage()


_BUILDERS: dict[str, Callable[[], Any]] = {
    "email": _build_email,
    "whatsapp": _build_whatsapp,
    "sms": _build_sms,
    "telephony": _build_telephony,
    "ocr": _build_ocr,
    "stt": _build_stt,
    "search": _build_search,
    "erp": _build_erp,
    "fx": _build_fx,
    "payment": _build_payment,
    "storage": _build_storage,
}


def build(name: str) -> Any:
    """Resolve one adapter. Raises `ProviderNotConfigured` instead of faking in prod/staging.

    One builder per adapter name, so a provider change touches one function and the branches that
    decide between a real provider and its fake stay next to each other.
    """
    try:
        builder = _BUILDERS[name]
    except KeyError:
        raise KeyError(f"Unknown adapter: {name}") from None
    return builder()


def _unconfigured(adapter: str, variable: str, fake: Any) -> Any:
    """The provider was left at `fake` (or unset). Allowed in dev/test only."""
    if settings.strict_providers:
        raise ProviderNotConfigured(
            f"{adapter}: {variable}={getattr(settings, variable.lower(), 'fake') or 'fake'} is a fake "
            f"adapter and APP_ENV={settings.app_env} requires a real provider. Configure {variable} "
            "with real credentials, or set ALLOW_FAKE_PROVIDERS=true for a deliberately fake run.",
            problems=[f"{adapter}: {variable} is a fake"],
        )
    return fake
