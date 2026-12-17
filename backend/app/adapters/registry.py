"""Adapter factory: environment-driven, and honest about what it can build.

Rules, in order of importance:

1. **A fake is never a silent fallback in a real deployment.** `APP_ENV=prod|staging` (unless
   `ALLOW_FAKE_PROVIDERS=true` is set on purpose) turns a missing credential into
   :class:`~app.core.providers.ProviderNotConfigured` here — and, earlier and louder, into a startup
   failure via :func:`app.core.providers.assert_ready`. Dev and test keep the deterministic fakes so
   the full pipeline runs offline.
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
    PaymobGateway,
    S3Storage,
    StaticFxProvider,
    StripeGateway,
)
from app.adapters.search import FakeSearchProvider, build_search_provider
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
    if settings.ocr_provider == "tesseract":
        return TesseractOcrProvider()
    return _unconfigured("ocr", "OCR_PROVIDER", FakeOcrProvider())


def _build_stt() -> Any:
    if settings.stt_provider == "whisper":
        missing = _missing(("LLM_BASE_URL", settings.llm_base_url),
                           ("LLM_API_KEY", settings.llm_api_key))
        if not missing:
            return WhisperSttProvider(settings.llm_base_url, settings.llm_api_key)
        return _refuse_or_fake("stt", "STT_PROVIDER=whisper", missing, FakeSttProvider())
    return _unconfigured("stt", "STT_PROVIDER", FakeSttProvider())


def _build_search() -> Any:
    provider = (settings.search_provider or "fake").lower()
    if provider in FAKE_PROVIDERS:
        if settings.strict_providers:
            raise ProviderNotConfigured(
                "search: SEARCH_PROVIDER is a fake; set SEARCH_PROVIDER=serpapi|brave and "
                "SEARCH_API_KEY, or ALLOW_FAKE_PROVIDERS=true",
                problems=["search: SEARCH_PROVIDER"],
            )
        return build_search_provider(provider, settings.search_api_key)
    if provider not in {"serpapi", "brave"}:
        # A misspelt provider name used to reach the synthetic supplier generator, which fills the
        # discovery screen with invented companies that look like search results. A name this build
        # cannot call is a configuration error in every environment, so it stops here.
        raise ProviderNotConfigured(
            f"search: SEARCH_PROVIDER={settings.search_provider} is not a provider this build can "
            "call (expected fake, serpapi or brave).",
            problems=[f"search: unsupported SEARCH_PROVIDER={settings.search_provider}"],
        )
    missing = _missing(("SEARCH_API_KEY", settings.search_api_key))
    if missing:
        # The hole this closes: SEARCH_PROVIDER=serpapi with no key fell through to the synthetic
        # generator - in production too - so a buyer saw fabricated suppliers presented as discovery
        # results. Now the deployment refuses to start in prod/staging, and dev gets a loud log line.
        return _refuse_or_fake("search", f"SEARCH_PROVIDER={provider}", missing,
                               FakeSearchProvider())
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
    if provider == "stripe" and settings.stripe_key:
        return StripeGateway(settings.stripe_key)
    if provider == "paymob":
        return PaymobGateway()
    if provider == "stripe":
        return _refuse_or_fake("payment", "PAYMENT_PROVIDER=stripe", ["STRIPE_KEY"],
                               FakePaymentGateway())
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
