"""The tenant's own email sender: read it, write it, and send a test that reports what the provider said.

The secret is write-only. `GET` says whether one is set and never returns it, and `PUT` without a secret
keeps the stored one, so an admin can change the host without retyping the password and nobody can read it
back out of the API.
"""
from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends
from pydantic import BaseModel, EmailStr, Field
from starlette.concurrency import run_in_threadpool

from app.api.deps import Context, require
from app.core.errors import AppError, ValidationFailed
from app.db.models.entities import TenantEmailConfig
from app.services import email_config, email_provider
from app.services.audit import audit

router = APIRouter(tags=["admin"])


class EmailConfigIn(BaseModel):
    host: str = Field(min_length=1)
    port: int = Field(ge=1, le=65535, default=587)
    from_address: EmailStr
    from_name: str = ""
    reply_to: str = ""
    username: str = ""
    auth_type: str = Field(default="password", pattern="^(password|oauth2)$")
    secret: str = Field(default="", description="Write-only. Omit to keep the stored secret.")
    use_tls: bool = True
    oauth_tenant_id: str = ""
    oauth_client_id: str = ""
    enabled: bool = True


class TestEmailIn(BaseModel):
    to: EmailStr | None = Field(default=None, description="Defaults to the signed-in admin's address.")


class ProviderRefused(AppError):
    status_code = 502
    code = "email_provider_refused"


class NotConfiguredError(AppError):
    status_code = 409
    code = "email_not_configured"


def _view(row: TenantEmailConfig | None) -> dict:
    if row is None:
        return {"configured": False, "secret_set": False, "enabled": False, "host": "", "port": 587,
                "from_address": "", "from_name": "", "reply_to": "", "username": "",
                "auth_type": "password", "use_tls": True, "oauth_tenant_id": "", "oauth_client_id": "",
                "updated_at": None}
    return {"configured": bool(row.host and row.from_address), "enabled": bool(row.enabled),
            "host": row.host or "", "port": row.port, "from_address": row.from_address or "",
            "from_name": row.from_name or "", "reply_to": row.reply_to or "",
            "username": row.username or "", "auth_type": row.auth_type or "password",
            "use_tls": bool(row.use_tls), "oauth_tenant_id": row.oauth_tenant_id or "",
            "oauth_client_id": row.oauth_client_id or "",
            # Never the value: only whether one is stored.
            "secret_set": bool(row.secret_ciphertext),
            "updated_at": row.updated_at.isoformat() if getattr(row, "updated_at", None) else None}


@router.get("/admin/email-config", summary="The tenant's email sender (the secret is never returned)")
async def get_email_config(ctx: Context = Depends(require("settings:read"))):
    row = await email_config.load_row(ctx.session, ctx.tenant)
    return _view(row)


@router.put("/admin/email-config", summary="Save the tenant's email sender")
async def put_email_config(payload: EmailConfigIn, ctx: Context = Depends(require("settings:update"))):
    if payload.auth_type == "oauth2" and not payload.username:
        raise ValidationFailed("an OAuth2 sender needs the mailbox username")
    if payload.auth_type == "oauth2" and not payload.oauth_client_id:
        raise ValidationFailed("an OAuth2 sender needs the client id")
    # A username with no credential can never authenticate: refuse it at save, where the admin can fix
    # it, instead of accepting a mailbox the next dispatch cannot use. An empty secret keeps the stored
    # one, so this only refuses the state where there is nothing stored either.
    if payload.username.strip():
        existing = await email_config.load_row(ctx.session, ctx.tenant)
        stored = bool(existing and existing.secret_ciphertext and existing.username)
        if not payload.secret.strip() and not stored:
            raise ValidationFailed(
                "this mailbox has a username but no credential: enter the password (or the OAuth2 "
                "token) so the sender can authenticate")
    row = await email_config.save(ctx.session, ctx.tenant, host=payload.host, port=payload.port,
                                 from_address=payload.from_address, from_name=payload.from_name,
                                 reply_to=payload.reply_to, username=payload.username,
                                 auth_type=payload.auth_type, secret=payload.secret,
                                 use_tls=payload.use_tls, oauth_tenant_id=payload.oauth_tenant_id,
                                 oauth_client_id=payload.oauth_client_id, enabled=payload.enabled)
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="email_config.saved", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="tenant_email_config", entity_id=row.id,
                after={"host": row.host, "port": row.port, "from_address": row.from_address,
                       "auth_type": row.auth_type, "enabled": row.enabled,
                       "secret_changed": bool(payload.secret)}, ip=ctx.ip, request_id=ctx.request_id)
    await ctx.session.commit()
    return _view(row)


@router.post("/admin/email-config/test", summary="Send a test email and report what the provider answered")
async def test_email_config(payload: TestEmailIn, ctx: Context = Depends(require("settings:update"))):
    """Sends one message through the configured sender and returns the provider's actual response.

    A refusal is reported with the provider's own words, not a generic failure: an admin fixing a wrong
    host or password needs to see what the server said.
    """
    recipient = str(payload.to or ctx.user.email or "").strip()
    if not recipient:
        raise ValidationFailed("there is no address to send the test to")
    try:
        sender = await email_config.sender_for(ctx.session, ctx.tenant)
    except email_provider.NotConfigured as exc:
        raise NotConfiguredError(str(exc)) from exc
    sent_at = datetime.now(UTC)
    try:
        # smtplib is blocking: an SMTP conversation can take the whole 20-second timeout, and running
        # it on the event loop stalls every other request on the worker for that long.
        result = await run_in_threadpool(
            email_provider.send, sender, to=[recipient], subject="Test email from MANTIQ",
            body=("This is a test message from your procurement platform. "
                  "If you are reading it, the sender is configured correctly."),
            reply_to=sender.reply_to,
        )
    except email_provider.EmailError as exc:
        await audit(ctx.session, tenant_id=ctx.tenant_id, action="email_config.test_failed",
                    actor_id=ctx.user_id, actor_label=ctx.user.email, entity_type="tenant_email_config",
                    entity_id=None, after={"to": recipient, "error": str(exc)[:400]}, ip=ctx.ip,
                    request_id=ctx.request_id)
        await ctx.session.commit()
        raise ProviderRefused(str(exc)) from exc
    await audit(ctx.session, tenant_id=ctx.tenant_id, action="email_config.test_sent", actor_id=ctx.user_id,
                actor_label=ctx.user.email, entity_type="tenant_email_config", entity_id=None,
                after={"to": recipient, "message_id": result.message_id}, ip=ctx.ip,
                request_id=ctx.request_id)
    await ctx.session.commit()
    return {"ok": True, "to": recipient, "from": sender.from_address, "host": sender.host,
            "message_id": result.message_id, "provider_response": result.response,
            "refused": result.refused, "sent_at": sent_at.isoformat()}
