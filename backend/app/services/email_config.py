"""Per-tenant email configuration: store the sender, keep the secret encrypted, load it for a send."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.entities import Tenant, TenantEmailConfig
from app.services.crypto import decrypt_text, encrypt_text
from app.services.email_provider import EmailCredential, NotConfigured, SenderConfig


async def load_row(session: AsyncSession, tenant: Tenant) -> TenantEmailConfig | None:
    return (await session.execute(
        select(TenantEmailConfig).where(TenantEmailConfig.tenant_id == tenant.id))).scalars().first()


async def save(session: AsyncSession, tenant: Tenant, *, host: str, port: int, from_address: str,
               from_name: str = "", reply_to: str = "", username: str = "",
               auth_type: str = "password", secret: str = "", use_tls: bool = True,
               oauth_tenant_id: str = "", oauth_client_id: str = "", enabled: bool = True,
               ) -> TenantEmailConfig:
    """Create or update the tenant's sender. The secret is encrypted before it is stored."""
    if auth_type not in {"password", "oauth2"}:
        raise ValueError("auth_type must be 'password' or 'oauth2'")
    row = await load_row(session, tenant)
    if row is None:
        row = TenantEmailConfig(tenant_id=tenant.id)
        session.add(row)
    row.host, row.port, row.from_address = host, port, from_address
    row.from_name, row.reply_to, row.username = from_name, reply_to, username
    row.auth_type, row.use_tls, row.enabled = auth_type, use_tls, enabled
    row.oauth_tenant_id, row.oauth_client_id = oauth_tenant_id, oauth_client_id
    if secret:
        ciphertext, key_id = await encrypt_text(session, tenant, secret)
        row.secret_ciphertext, row.secret_key_id = ciphertext, key_id
    await session.flush()
    return row


async def sender_for(session: AsyncSession, tenant: Tenant) -> SenderConfig:
    """The sender this tenant sends as, or NotConfigured — never a silent fallback to a system mailbox."""
    row = await load_row(session, tenant)
    if row is None or not row.enabled or not row.host or not row.from_address:
        raise NotConfigured("email is not configured for this tenant")
    credential = None
    if row.username:
        secret = ""
        if row.secret_ciphertext:
            secret = await decrypt_text(session, tenant, row.secret_ciphertext, row.secret_key_id)
        if not (secret or "").strip():
            # A username with no stored credential is a half-filled form, not a sender. Building the
            # credential here used to raise ValueError in the middle of a dispatch, which surfaced as a
            # 500 with nothing recorded; the honest answer is "not configured", with the reason.
            raise NotConfigured(
                "The email sender has a username but no stored credential, so nothing was sent. "
                "Save the password (or the OAuth2 token) for this mailbox under Settings → Email.")
        credential = (EmailCredential(kind="oauth2", username=row.username, access_token=secret)
                      if row.auth_type == "oauth2"
                      else EmailCredential(kind="password", username=row.username, password=secret))
    return SenderConfig(host=row.host, port=row.port, from_address=row.from_address,
                        from_name=row.from_name, use_tls=row.use_tls, reply_to=row.reply_to,
                        credential=credential)
