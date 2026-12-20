"""Analytics, admin, audit, notifications, billing, platform and public (no-login) endpoints."""
from __future__ import annotations

import logging

from fastapi import APIRouter, Body, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.deps import (
    Context,
    require,
)
from app.core.config import settings
from app.core.errors import NotFound, ValidationFailed
from app.core.rbac import ALL_PERMISSIONS
from app.db.models.entities import (
    ApiKey,
    LlmProviderConfig,
)
from app.services import api_keys
from app.services.audit import audit
from app.services.crypto import encrypt_text

log = logging.getLogger("procureai.api.admin")
router = APIRouter(tags=["admin"])


# ------------------------------------------------------------------ tenant settings & admin
#: Keys inside ``tenant.settings`` that belong to the platform, not to the tenant. They are hidden from
#: ``GET /settings`` and refused by ``PATCH /settings``. ``wrapped_dek`` is the key that encrypts every
#: secret this tenant stores (integration credentials, LLM keys, the mail password), so a merge from
#: this endpoint could replace it and leave the tenant's own credentials undecryptable.
RESERVED_TENANT_SETTINGS = frozenset({"wrapped_dek", "password_resets"})


@router.get("/settings", summary="Tenant settings")
async def get_settings(ctx: Context = Depends(require("settings:read"))):
    return {"tenant": {"id": ctx.tenant.id, "name": ctx.tenant.name, "slug": ctx.tenant.slug,
                       "locale": ctx.tenant.locale, "timezone": ctx.tenant.timezone,
                       "currency": ctx.tenant.currency, "plan": ctx.tenant.plan_code,
                       "data_region": ctx.tenant.data_region},
            "settings": {k: v for k, v in (ctx.tenant.settings or {}).items()
                         if k not in RESERVED_TENANT_SETTINGS}}


class SettingsIn(BaseModel):
    # `tenant.name` is varchar(200). SQLite stores a longer value without complaint and PostgreSQL
    # raises StringDataRightTruncation, which reaches the client as a 500 on a request the user can
    # trigger from the settings screen. The length is declared here so the answer is a 422 that names
    # the field instead of a database error.
    name: str | None = Field(None, max_length=200)
    locale: str | None = Field(None, pattern="^(ar|en)$")
    timezone: str | None = Field(None, max_length=64)
    currency: str | None = Field(None, min_length=3, max_length=3)
    settings: dict | None = None


@router.patch("/settings", summary="Update tenant settings")
async def patch_settings(payload: SettingsIn, ctx: Context = Depends(require("settings:update"))):
    changes = payload.model_dump(exclude_none=True)
    tenant_settings = dict(ctx.tenant.settings or {})
    if "settings" in changes:
        incoming = changes.pop("settings")
        reserved = sorted(RESERVED_TENANT_SETTINGS.intersection(incoming))
        if reserved:
            raise ValidationFailed(
                f"{', '.join(reserved)} is managed by the platform and cannot be set as a tenant "
                "setting.", code="settings_key_reserved",
                extra={"reserved_keys": reserved},
            )
        tenant_settings.update(incoming)
    for key, value in changes.items():
        setattr(ctx.tenant, key, value)
    tenant_settings.setdefault("country", "EG")
    ctx.tenant.settings = tenant_settings
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="tenant.settings_updated", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="tenant", entity_id=ctx.tenant_id,
                after=payload.model_dump(exclude_none=True), ip=ctx.ip, request_id=ctx.request_id)
    await ctx.session.commit()
    return {"ok": True}


@router.get("/api-keys", summary="List API keys (hashed at rest)")
async def list_api_keys(ctx: Context = Depends(require("admin:api_keys"))):
    rows = list((await ctx.session.execute(
        select(ApiKey).where(ApiKey.tenant_id == ctx.tenant_id)
    )).scalars().all())
    return {"items": [{"id": k.id, "name": k.name, "prefix": k.prefix, "scopes": k.scopes,
                       # A key minted before scopes were a catalogue can hold `read`, which nothing
                       # honours: it authenticates and is then refused. Saying so per key is what
                       # stops an integrator debugging a credential that is simply out of date.
                       "honoured": bool(set(k.scopes or []) & api_keys.API_KEY_SCOPES),
                       "last_used_at": k.last_used_at, "revoked_at": k.revoked_at,
                       "created_at": k.created_at} for k in rows]}


class ApiKeyIn(BaseModel):
    # `api_key.name` is varchar(120); the same overflow as `tenant.name` above, and the same fix.
    name: str = Field(min_length=1, max_length=120)
    #: Omitted means the default read scope; an explicit `[]` means a key that may do nothing, and it
    #: is stored as it was sent. The previous validator turned `[]` into the default, which argued
    #: that an empty list is not "no scopes wanted" and then granted one - the same silent grant this
    #: surface exists to remove. `honoured` reports which of the two a key actually is.
    scopes: list[str] = Field(default_factory=lambda: [api_keys.DEFAULT_SCOPE])


@router.get("/api-key-scopes", summary="The scopes an API key may hold")
async def api_key_scopes(ctx: Context = Depends(require("admin:api_keys"))):
    """The closed catalogue, so the form offers what the API honours instead of a free-text field."""
    return {"scopes": [{"scope": scope, "description": ALL_PERMISSIONS.get(scope, "")}
                       for scope in sorted(api_keys.API_KEY_SCOPES)],
            "default": api_keys.DEFAULT_SCOPE,
            "header": "X-API-Key",
            "note": "A key reads; it never writes, decides or administers."}


@router.post("/api-keys", status_code=201, summary="Create an API key (shown once)")
async def create_api_key(payload: ApiKeyIn, ctx: Context = Depends(require("admin:api_keys"))):
    unknown = api_keys.unknown_scopes(payload.scopes)
    writes = api_keys.write_scopes(payload.scopes)
    if unknown or writes:
        raise ValidationFailed(
            "An API key may only hold a read scope from the published catalogue.",
            code="api_key_scope_refused",
            extra={"unknown_scopes": unknown, "not_grantable": writes,
                   "allowed": sorted(api_keys.API_KEY_SCOPES)},
        )
    key, raw = await api_keys.create_key(ctx.session, ctx.tenant, name=payload.name,
                                         scopes=payload.scopes, created_by=ctx.user_id)
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="api_key.created", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="api_key", entity_id=key.id,
                after={"name": key.name, "scopes": payload.scopes})
    await ctx.session.commit()
    honoured = bool(set(payload.scopes) & api_keys.API_KEY_SCOPES)
    note = ("Send it as the X-API-Key header. It reads only what its scopes allow, and a "
            "revocation takes effect on the next request. It cannot be shown again. A key "
            "minted before the scope catalogue existed may hold `read`, which no route "
            "honours: mint a new key with a scope from /api/v1/api-key-scopes.")
    if not honoured:
        note = ("This key holds no scope the API honours, so it can read nothing: every request "
                "carrying it is refused. Mint another with a scope from /api/v1/api-key-scopes. "
                "It cannot be shown again.")
    return {"id": key.id, "api_key": raw, "honoured": honoured, "scopes": payload.scopes,
            "header": "X-API-Key",
            "endpoints": ["/api/v1/machine/whoami", "/api/v1/machine/purchase-orders",
                          "/api/v1/machine/budgets"],
            "note": note}


@router.delete("/api-keys/{key_id}", summary="Revoke an API key")
async def revoke_api_key(key_id: str, ctx: Context = Depends(require("admin:api_keys"))):
    key = await api_keys.revoke(ctx.session, ctx.tenant, key_id)
    if not key:
        raise NotFound("API key not found.")
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="api_key.revoked", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="api_key", entity_id=key.id,
                after={"name": key.name, "prefix": key.prefix})
    await ctx.session.commit()
    return {"ok": True, "revoked_at": key.revoked_at,
            "note": "The next request carrying this key is refused; nothing is cached."}


@router.get("/integrations", summary="Integration status, catalogue and masked secrets")
async def list_integrations(ctx: Context = Depends(require("admin:integrations"))):
    """Everything the Integrations screen renders: per-provider status, the field catalogue and masks.

    The catalogue travels with the data so the UI never invents a field: adding a credential to a
    provider is a backend change, and the screen follows it without a frontend release.
    """
    from app.services import integrations as integration_service

    return await integration_service.snapshot(ctx.session, ctx.tenant)


class IntegrationSaveIn(BaseModel):
    provider: str = ""
    config: dict = Field(default_factory=dict)
    secrets: dict = Field(default_factory=dict)
    enabled: bool = True


@router.put("/integrations/{kind}", summary="Save (and optionally enable) one integration")
async def save_integration(kind: str, payload: IntegrationSaveIn,
                           ctx: Context = Depends(require("admin:integrations"))):
    from app.services import integrations as integration_service

    try:
        result = await integration_service.save(
            ctx.session, ctx.tenant, kind, provider=payload.provider, config=payload.config,
            secrets=payload.secrets, enabled=payload.enabled,
        )
    except ValueError as exc:
        raise ValidationFailed(str(exc)) from exc
    # The audit trail names the credential keys that changed, never their values.
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="integration.configured",
                actor_id=ctx.user_id, actor_label=ctx.user.email,
                entity_type="integration_config", entity_id=result["id"],
                after={"kind": kind, "provider": result["provider"], "enabled": result["enabled"],
                       "config_keys": sorted(payload.config.keys()), "missing": result["missing"]},
                ip=ctx.ip, request_id=ctx.request_id)
    if result["secrets_changed"]:
        await audit(ctx.session, tenant_id=ctx.tenant_id, action="integration.secrets_updated",
                    actor_id=ctx.user_id, actor_label=ctx.user.email,
                    entity_type="integration_config", entity_id=result["id"],
                    after={"kind": kind, "secrets": sorted(result["secrets_changed"])},
                    ip=ctx.ip, request_id=ctx.request_id)
    await ctx.session.commit()
    snapshot = await integration_service.snapshot(ctx.session, ctx.tenant)
    item = next(row for row in snapshot["items"] if row["kind"] == kind)
    return {**item, "secrets_changed": result["secrets_changed"], "ok": not result["missing"]}


@router.patch("/integrations/{kind}", summary="Enable or disable one integration")
async def toggle_integration(kind: str, payload: dict = Body(...),
                             ctx: Context = Depends(require("admin:integrations"))):
    from app.services import integrations as integration_service

    if "enabled" not in payload:
        raise ValidationFailed("enabled is required")
    try:
        result = await integration_service.set_enabled(ctx.session, ctx.tenant, kind,
                                                       bool(payload["enabled"]))
    except ValueError as exc:
        raise ValidationFailed(str(exc)) from exc
    await audit(ctx.session, tenant_id=ctx.tenant_id,
                action="integration.enabled" if result["enabled"] else "integration.disabled",
                actor_id=ctx.user_id, actor_label=ctx.user.email, entity_type="integration_config",
                entity_id=kind, after=result, ip=ctx.ip, request_id=ctx.request_id)
    await ctx.session.commit()
    return result


@router.delete("/integrations/{kind}", summary="Remove a tenant integration (back to the platform adapter)")
async def delete_integration(kind: str, ctx: Context = Depends(require("admin:integrations"))):
    from app.services import integrations as integration_service

    row = await integration_service._row(ctx.session, ctx.tenant_id, kind)  # noqa: SLF001 - same module boundary
    if row is None:
        raise NotFound("Integration not found.")
    await ctx.session.delete(row)
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="integration.removed",
                actor_id=ctx.user_id, actor_label=ctx.user.email, entity_type="integration_config",
                entity_id=kind, after={"kind": kind}, ip=ctx.ip, request_id=ctx.request_id)
    await ctx.session.commit()
    if kind == "llm":
        from app.services.llm import clear_cache

        clear_cache()
    return {"ok": True, "kind": kind}


@router.post("/integrations/{kind}/test", summary="Probe one integration with a real vendor call")
async def test_integration(kind: str, ctx: Context = Depends(require("admin:integrations"))):
    """One real call — SMTP login, Twilio account fetch, Meta phone-number read, LLM completion…

    A fake provider is *not* reported as success: the answer is `status: sandbox` with `ok: false`,
    because "the adapter resolved" is not the same thing as "the integration works".
    """
    from app.services import integrations as integration_service

    try:
        result = await integration_service.probe(ctx.session, ctx.tenant, kind)
    except ValueError as exc:
        raise ValidationFailed(str(exc)) from exc
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="integration.tested",
                actor_id=ctx.user_id, actor_label=ctx.user.email, entity_type="integration_config",
                entity_id=kind,
                after={"kind": kind, "ok": result["ok"], "status": result["status"],
                       "detail": result["detail"][:200], "latency_ms": result["latency_ms"]},
                ip=ctx.ip, request_id=ctx.request_id)
    await ctx.session.commit()
    return result


class IntegrationIn(BaseModel):
    """Legacy shape kept for API clients: `POST /integrations` with a raw config blob."""

    kind: str
    name: str = ""
    config: dict = Field(default_factory=dict)
    secrets: dict = Field(default_factory=dict)


@router.post("/integrations", status_code=201, summary="Configure an integration (legacy shape)")
async def upsert_integration(payload: IntegrationIn, ctx: Context = Depends(require("admin:integrations"))):
    from app.services import integrations as integration_service

    try:
        result = await integration_service.save(
            ctx.session, ctx.tenant, payload.kind,
            provider=str(payload.config.get("provider", "")), config=payload.config,
            secrets=payload.secrets, enabled=True,
        )
    except ValueError as exc:
        raise ValidationFailed(str(exc)) from exc
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="integration.configured",
                actor_id=ctx.user_id, actor_label=ctx.user.email,
                entity_type="integration_config", entity_id=result["id"],
                after={"kind": payload.kind, "provider": result["provider"],
                       "config_keys": sorted(payload.config.keys())},
                ip=ctx.ip, request_id=ctx.request_id)
    if result["secrets_changed"]:
        await audit(ctx.session, tenant_id=ctx.tenant_id, action="integration.secrets_updated",
                    actor_id=ctx.user_id, actor_label=ctx.user.email,
                    entity_type="integration_config", entity_id=result["id"],
                    after={"kind": payload.kind, "secrets": sorted(result["secrets_changed"])},
                    ip=ctx.ip, request_id=ctx.request_id)
    await ctx.session.commit()
    return result


@router.get("/llm-config", summary="Per-tenant LLM provider (including self-hosted)")
async def get_llm_config(ctx: Context = Depends(require("admin:llm"))):
    rows = list((await ctx.session.execute(
        select(LlmProviderConfig).where(LlmProviderConfig.tenant_id == ctx.tenant_id)
    )).scalars().all())
    return {"items": [{"id": r.id, "provider": r.provider, "model": r.model, "base_url": r.base_url,
                       "is_default": r.is_default, "is_self_hosted": r.is_self_hosted,
                       "monthly_token_budget": r.monthly_token_budget, "tokens_used": r.tokens_used,
                       "has_key": bool(r.api_key_enc)} for r in rows],
            "platform_default": {"provider": settings.llm_provider, "model": settings.llm_model}}


class LlmConfigIn(BaseModel):
    provider: str = Field(pattern="^(fake|anthropic|openai_compatible|self_hosted)$")
    model: str
    base_url: str = ""
    api_key: str = ""
    is_self_hosted: bool = False
    monthly_token_budget: int = 5_000_000


@router.put("/llm-config", summary="Set the tenant's LLM provider")
async def put_llm_config(payload: LlmConfigIn, ctx: Context = Depends(require("admin:llm"))):
    rows = list((await ctx.session.execute(
        select(LlmProviderConfig).where(LlmProviderConfig.tenant_id == ctx.tenant_id)
    )).scalars().all())
    previous = next((row for row in rows if row.is_default), rows[-1] if rows else None)
    encrypted = ""
    key_id = ""
    if payload.api_key:
        encrypted, key_id = await encrypt_text(ctx.session, ctx.tenant, payload.api_key)
    elif previous is not None:
        # An empty or absent api_key means "leave it alone", not "delete it". The screen shows
        # ******** for a stored key and posts an empty string when nobody retyped it, so treating
        # empty as a value deleted the tenant's key on a save that only changed the model.
        encrypted, key_id = previous.api_key_enc, previous.key_id
    for row in rows:
        row.is_default = False
    config = LlmProviderConfig(tenant_id=ctx.tenant_id, provider=payload.provider, model=payload.model,
                               base_url=payload.base_url, api_key_enc=encrypted, key_id=key_id,
                               is_default=True, is_self_hosted=payload.is_self_hosted,
                               monthly_token_budget=payload.monthly_token_budget)
    ctx.session.add(config)
    await ctx.session.flush()
    from app.services.llm import clear_cache

    clear_cache()
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="llm.configured", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="llm_provider_config", entity_id=config.id,
                after={"provider": payload.provider, "model": payload.model})
    await ctx.session.commit()
    return {"id": config.id, "provider": config.provider, "model": config.model,
            "has_key": bool(config.api_key_enc)}


