"""Request context, authentication and the single RBAC enforcement layer."""
from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import Forbidden, NotFound, Unauthorized
from app.core.rbac import permissions_for, visible_permissions
from app.core.security import decode_token
from app.db.models.entities import Tenant, User
from app.db.session import get_session


@dataclass
class Context:
    """Everything a route handler needs about the caller."""

    user: User
    tenant: Tenant
    session: AsyncSession
    request: Request
    permissions: set[str] = field(default_factory=set)

    @property
    def tenant_id(self) -> str:
        return self.tenant.id

    @property
    def user_id(self) -> str:
        return self.user.id

    @property
    def request_id(self) -> str:
        return getattr(self.request.state, "request_id", "")

    @property
    def ip(self) -> str:
        fwd = self.request.headers.get("x-forwarded-for", "")
        if fwd:
            return fwd.split(",")[0].strip()
        return self.request.client.host if self.request.client else ""

    def can(self, permission: str) -> bool:
        return permission in self.permissions

    def require(self, permission: str) -> None:
        if permission not in self.permissions:
            raise Forbidden(f"Missing permission: {permission}", extra={"required_permission": permission})


def _bearer(request: Request) -> str:
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    raise Unauthorized("Missing bearer token.")


async def tenant_row(session: AsyncSession, model: Any, row_id: str, *, tenant_id: str,
                     message: str) -> Any:
    """Fetch one tenant-owned row by id, or raise 404.

    Every route that takes an id from the path needs the same three things: the row must exist, it
    must belong to the caller's tenant, and a foreign id must answer 404 rather than 403 so the
    response is not an existence oracle. That rule was hand-written in twelve modules; a thirteenth
    could forget the tenant half of the filter and nothing would notice, because the row would still
    be found. It lives here so it is written once.
    """
    row = (await session.execute(
        select(model).where(model.id == row_id, model.tenant_id == tenant_id)
    )).scalar_one_or_none()
    if row is None:
        raise NotFound(message)
    return row


async def get_session_dep() -> AsyncIterator[AsyncSession]:
    async for s in get_session():
        yield s


async def current_context(
    request: Request,
    session: AsyncSession = Depends(get_session_dep),
) -> Context:
    token = _bearer(request)
    try:
        payload = decode_token(token, "access")
    except ValueError as exc:
        raise Unauthorized("Session expired or invalid. Please sign in again.") from exc

    # Bind the tenant from the signed token *before* reading any tenant-scoped row: with PostgreSQL
    # row-level security in force, `app_user` is invisible until `app.tenant_id` is set, so reading
    # the user first would return nothing and every request would 401.
    token_tenant_id = payload.get("tenant_id") or ""
    session.info["tenant_id"] = token_tenant_id

    user = (await session.execute(select(User).where(User.id == payload["sub"]))).scalar_one_or_none()
    if not user or not user.is_active:
        raise Unauthorized("This account is not active.")
    if token_tenant_id and user.tenant_id != token_tenant_id:
        # A token must never resolve to a user of another tenant.
        raise Unauthorized("Session does not match this account.")
    tenant = (await session.execute(select(Tenant).where(Tenant.id == user.tenant_id))).scalar_one_or_none()
    if not tenant:
        raise Unauthorized("Tenant not found.")

    # Bind tenant context for PostgreSQL RLS (NFR-SEC / AC tenant-isolation).
    session.info["tenant_id"] = tenant.id
    request.state.tenant_id = tenant.id
    request.state.user_id = user.id
    request.state.tenant = tenant
    request.state.user = user

    roles = list(user.roles or [])
    # Accounting permissions are removed when the module is switched off for this deployment
    # (A6): the UI then has nothing to show and no route can be guessed into a 403.
    perms = visible_permissions(permissions_for(roles, user.is_superadmin))
    return Context(user=user, tenant=tenant, session=session, request=request, permissions=perms)


def require(*permissions: str):
    """Dependency factory enforcing one or more permissions (all required)."""

    async def _dep(ctx: Context = Depends(current_context)) -> Context:
        for permission in permissions:
            ctx.require(permission)
        return ctx

    return _dep


def require_any(*permissions: str):
    """Dependency factory requiring at least one of the permissions.

    Some routes are legitimately reachable by two different jobs: normalising a request line is the
    requester fixing their own request (pr:update) or a buyer confirming extracted data (pr:verify).
    Demanding both locked the requester out of their own request.
    """

    async def _dep(ctx: Context = Depends(current_context)) -> Context:
        if not any(permission in ctx.permissions for permission in permissions):
            raise Forbidden(f"Missing permission: one of {', '.join(permissions)}",
                            extra={"required_permissions": list(permissions)})
        return ctx

    return _dep


async def key_context(request: Request,
                      session: AsyncSession = Depends(get_session_dep)):
    """Authenticate an API key on every request. No cache, so a revocation bites immediately."""
    from app.services.api_keys import authenticate

    ctx = await authenticate(session, request.headers.get("x-api-key", ""))
    ctx.request = request
    request.state.tenant_id = ctx.tenant_id
    request.state.api_key_id = ctx.key_id
    return ctx


def require_key(scope: str):
    """Dependency factory requiring one scope on the presented key."""

    async def _dep(ctx=Depends(key_context)):
        ctx.require(scope)
        return ctx

    return _dep


async def platform_context(ctx: Context = Depends(current_context)) -> Context:
    """Only the vendor SuperAdmin may operate across tenants."""
    if not ctx.user.is_superadmin:
        raise Forbidden("Platform operator access required.")
    return ctx


