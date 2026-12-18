"""API key authentication: a key names its tenant, its scopes bound what it can read.

The rule this module keeps: a key is checked against the database on **every** request. There is no
process cache, no token with an expiry that outlives the row, and no "already validated in this
worker" shortcut, because the only revocation an operator can perform is the one that takes effect on
the next request. A cached context is how a revoked key keeps working for the rest of a shift.

Two lookups, in this order, and the second one is the authoritative check:

1. **Which tenant owns this key.** `api_key` is tenant-scoped with FORCE row-level security, and a key
   arrives before any tenant is known - the key is what names the tenant - so an ordinary SELECT on
   the request session matches no row. On PostgreSQL the question goes to `api_key_tenant_for_hash()`
   (migration 0045), a SECURITY DEFINER function that answers with a tenant id and nothing else, for a
   key that exists and is not revoked. SQLite has no policies and no such function, and it is a test
   backend that never ships, so there the plain read is both possible and correct. This is the same
   shape `services/portal.py` uses for public links.
2. **The row itself**, on the request session with the tenant bound: the hash must match, the key must
   not be revoked, and the tenant must be active. The revocation check is repeated here on purpose. If
   the function's answer and the row ever disagree, the row wins.

The presented key is never stored, logged or compared: both sides hold the SHA-256 of it.
"""
from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import Forbidden, Unauthorized
from app.core.rbac import ALL_PERMISSIONS
from app.db.models.entities import ApiKey, Tenant
from app.db.session import bind_tenant

log = logging.getLogger("procureai.api_keys")

#: The scopes a key may hold. A key is for a machine integration that reads; it cannot be granted a
#: permission that writes, decides or administers, because a key is a bearer secret in a config file
#: and the blast radius of one that leaks should be "read what it was given", never "approve an
#: award". The set is drawn from the RBAC matrix so there is one vocabulary, and it is closed: a
#: scope outside it is refused at creation rather than stored as a permission nothing honours.
API_KEY_SCOPES: frozenset[str] = frozenset({
    "pr:read", "rfq:read", "offer:read", "supplier:read", "po:read", "budget:read", "report:read",
})

#: What a key created without an explicit scope gets. The smallest useful read, not "everything".
DEFAULT_SCOPE = "po:read"


def hash_key(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def unknown_scopes(scopes: list[str]) -> list[str]:
    """Scopes a key cannot hold, whether because they do not exist or because they write."""
    return sorted({scope for scope in scopes
                   if scope not in API_KEY_SCOPES and scope not in ALL_PERMISSIONS})


def write_scopes(scopes: list[str]) -> list[str]:
    """Scopes that are real permissions but not ones a key may hold."""
    return sorted({scope for scope in scopes if scope in ALL_PERMISSIONS and scope not in API_KEY_SCOPES})


@dataclass
class KeyContext:
    """What a key-authenticated request is allowed to do, and nothing more."""

    key: ApiKey
    tenant: Tenant
    session: AsyncSession
    request: object
    scopes: set[str] = field(default_factory=set)

    @property
    def tenant_id(self) -> str:
        return self.tenant.id

    @property
    def key_id(self) -> str:
        return self.key.id

    @property
    def request_id(self) -> str:
        return getattr(getattr(self.request, "state", None), "request_id", "")

    def can(self, scope: str) -> bool:
        return scope in self.scopes

    def require(self, scope: str) -> None:
        if scope not in self.scopes:
            # 403, not 401: the key is valid, the scope is what is missing. A 401 would send an
            # integration looking for a credential problem that does not exist.
            raise Forbidden(f"This API key does not hold the {scope} scope.",
                            extra={"required_scope": scope, "scopes": sorted(self.scopes)})


async def _tenant_for_hash(session: AsyncSession, hashed: str) -> str | None:
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        return (await session.execute(
            select(func.api_key_tenant_for_hash(hashed))
        )).scalar_one_or_none()
    return (await session.execute(
        select(ApiKey.tenant_id).where(ApiKey.hashed_key == hashed, ApiKey.revoked_at.is_(None))
    )).scalar_one_or_none()


async def authenticate(session: AsyncSession, raw: str) -> KeyContext:
    """Resolve a presented key, or refuse it. Called on every request; caches nothing."""
    raw = (raw or "").strip()
    if not raw:
        raise Unauthorized("Missing API key.", extra={"scheme": "X-API-Key"})
    hashed = hash_key(raw)
    tenant_id = await _tenant_for_hash(session, hashed)
    if not tenant_id:
        # One message for "unknown" and "revoked": which of the two it is would tell a holder of a
        # guessed key whether it ever existed.
        raise Unauthorized("This API key is not valid.")
    await bind_tenant(session, tenant_id)
    key = (await session.execute(
        select(ApiKey).where(ApiKey.tenant_id == tenant_id, ApiKey.hashed_key == hashed)
    )).scalars().first()
    if key is None or key.revoked_at is not None:
        raise Unauthorized("This API key is not valid.")
    tenant = (await session.execute(
        select(Tenant).where(Tenant.id == tenant_id)
    )).scalar_one_or_none()
    if tenant is None or tenant.status != "active":
        raise Unauthorized("This API key belongs to a tenant that is not active.")
    scopes = {scope for scope in (key.scopes or []) if scope in API_KEY_SCOPES}
    if not scopes:
        # A key whose scopes are all outside the catalogue authorises nothing. Refusing here rather
        # than authenticating into a guaranteed 403 keeps the failure where the cause is.
        raise Forbidden("This API key holds no scope that is honoured.", extra={"scopes": []})
    # "Last used" is what an operator reads before revoking a key, so it is written on the request
    # that used it, not batched into a job that may never run.
    key.last_used_at = datetime.now(UTC)
    await session.commit()
    return KeyContext(key=key, tenant=tenant, session=session, request=None, scopes=scopes)


async def create_key(session: AsyncSession, tenant: Tenant, *, name: str, scopes: list[str],
                     created_by: str | None) -> tuple[ApiKey, str]:
    """Mint a key. Returns the row and the one-time raw value; only the hash is stored."""
    import secrets

    raw = f"pk_{secrets.token_urlsafe(32)}"
    key = ApiKey(tenant_id=tenant.id, name=name, prefix=raw[:10], hashed_key=hash_key(raw),
                 scopes=list(scopes), created_by=created_by)
    session.add(key)
    await session.flush()
    return key, raw


async def revoke(session: AsyncSession, tenant: Tenant, key_id: str) -> ApiKey | None:
    key = (await session.execute(
        select(ApiKey).where(ApiKey.id == key_id, ApiKey.tenant_id == tenant.id)
    )).scalar_one_or_none()
    if key is None:
        return None
    key.revoked_at = datetime.now(UTC)
    await session.flush()
    log.warning("api key %s (%s) revoked for tenant %s", key.prefix, key.id, tenant.slug)
    return key
