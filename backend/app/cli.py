"""ProcureAI operator CLI (typer): migrate, bootstrap, seed-demo, create-tenant, create-user, ..."""
from __future__ import annotations

import asyncio
import json
import os

import typer
from sqlalchemy import select

from app.core.config import settings
from app.core.security import hash_password, password_policy_errors, random_password
from app.db.models.entities import Tenant, User
from app.db.session import SessionLocal
from app.services.bootstrap import bootstrap as run_bootstrap
from app.services.bootstrap import ensure_tenant, ensure_user, seed_reference_data, seed_tenant_defaults
from app.services.migrations import upgrade_sync
from app.services.seed import seed_demo_tenant as run_seed_tenant

app = typer.Typer(help="ProcureAI operations CLI", no_args_is_help=True)


def _run(coro):
    """Run one command's coroutine on its own event loop and leave no connection behind.

    The same rule `_run` in app/workers/tasks.py follows: an asyncpg connection belongs to the loop
    that opened it, so the pool is disposed before the loop ends. Without it, a process that runs a
    second command - a script, the test suite - checks a dead connection out of the pool and fails
    with "attached to a different loop", which the SQLite fallback never shows.
    """
    from app.db.session import engine

    async def _guarded():
        try:
            return await coro
        finally:
            await engine.dispose()

    return asyncio.run(_guarded())


@app.command()
def migrate(revision: str = typer.Argument("head")):
    """Apply Alembic migrations (upgrade)."""
    upgrade_sync(revision)
    typer.echo(f"migrated to {revision}")


@app.command()
def bootstrap(demo: bool = typer.Option(True, help="Also create the demo customer tenant")):
    """Create the platform tenant, SuperAdmin and (optionally) the demo tenant + Admin. Idempotent."""

    if demo and settings.demo_refusal():
        typer.echo(f"{settings.demo_refusal()}: rerun with --no-demo to bootstrap only the platform.",
                   err=True)
        raise typer.Exit(code=1)

    async def _inner():
        async with SessionLocal() as session:
            from app.services.bootstrap import bootstrap_owner_requirement

            reason = await bootstrap_owner_requirement(session)
            if reason:
                typer.echo(reason, err=True)
                raise typer.Exit(code=2)
            report = await run_bootstrap(session, force=True, demo=demo)
            return report

    report = _run(_inner())
    typer.echo(json.dumps(report, indent=2, default=str))


@app.command("seed-demo")
def seed_demo(slug: str = typer.Option("nile", help="Tenant slug to seed")):
    """Load the Egyptian-market demo dataset (never run in staging or production)."""
    if settings.demo_refusal():
        typer.echo(f"{settings.demo_refusal()}.", err=True)
        raise typer.Exit(code=1)

    async def _inner():
        async with SessionLocal() as session:
            result = await run_seed_tenant(
                session, slug, demo_password=settings.bootstrap_demo_password
            )
            await session.commit()
            return result

    typer.echo(json.dumps(_run(_inner()), indent=2, default=str))


@app.command("link-award-approvals")
def link_award_approvals(
    slug: str | None = typer.Option(None, help="Only this tenant slug (default: every tenant)"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Report what would change, write nothing"),
):
    """Record the approval that authorised each order that has none, and name the ones it cannot.

    Orders created before migration 0035 carry no link to their award, and the cancellation gate
    refuses to guess which approval authorised them rather than let the wrong person cancel. This
    command applies the same rule the backfill used, links what it can resolve, and prints the order
    ids it could not, so that refusal has an action behind it instead of being a dead end.
    """
    from app.services.award_link import link_unlinked_orders

    async def _inner():
        async with SessionLocal() as session:
            tenant = None
            if slug:
                tenant = (await session.execute(
                    select(Tenant).where(Tenant.slug == slug))).scalar_one_or_none()
                if tenant is None:
                    raise typer.BadParameter(f"no tenant with slug {slug!r}")
            report = await link_unlinked_orders(session, tenant=tenant, dry_run=dry_run)
            if not dry_run:
                await session.commit()
            return report

    report = _run(_inner())
    typer.echo(json.dumps(report, indent=2, default=str))
    if report["ambiguous"]:
        typer.echo(f"{len(report['ambiguous'])} order(s) could not be resolved: they are listed above "
                   "with their candidate approvals, and they stay uncancellable until the approving "
                   "step is recorded on them.", err=True)


@app.command("create-tenant")
def create_tenant(name: str, slug: str, plan: str = "growth", locale: str = "ar"):
    """Create a customer tenant with default categories, templates and approval chain."""

    async def _inner():
        from app.db.session import bind_tenant

        async with SessionLocal() as session:
            await seed_reference_data(session)
            tenant = await ensure_tenant(session, name=name, slug=slug, plan_code=plan, locale=locale)
            # `ensure_tenant` binds the new tenant only while it writes that tenant's own defaults and
            # releases it again, so the idempotent re-seed below runs on a session that has to be bound
            # itself: under row-level security an unbound insert into a tenant table is refused, and a
            # deployment connects as the least-privilege role where that refusal is the normal answer.
            await bind_tenant(session, tenant.id)
            try:
                await seed_tenant_defaults(session, tenant)
            finally:
                await bind_tenant(session, None)
            await session.commit()
            return {"id": tenant.id, "slug": tenant.slug, "name": tenant.name}

    typer.echo(json.dumps(_run(_inner()), indent=2))


@app.command("provision-accounting")
def provision_accounting(tenant_slug: str = typer.Argument("", help="Tenant slug; omit with --all"),
                         all_tenants: bool = typer.Option(False, "--all", help="Every customer tenant")):
    """Give tenants the standard chart of accounts and CC-000 (idempotent; for tenants created before
    accounting was switched on)."""
    from app.services.bootstrap import seed_accounting_defaults

    async def _inner():
        async with SessionLocal() as session:
            query = select(Tenant).where(Tenant.kind == "customer")
            if not all_tenants:
                if not tenant_slug:
                    raise typer.BadParameter("Give a tenant slug or --all.")
                query = query.where(Tenant.slug == tenant_slug)
            out = {}
            for tenant in (await session.execute(query)).scalars().all():
                out[tenant.slug] = await seed_accounting_defaults(session, tenant)
            await session.commit()
            return out

    typer.echo(json.dumps(_run(_inner()), indent=2))


@app.command("create-user")
def create_user(
    tenant_slug: str,
    email: str,
    role: str = "buyer",
    password: str = typer.Option("", help="Omit to generate a strong password"),
    name: str = "",
):
    """Create a user inside a tenant (forces password change on first login)."""

    async def _inner():
        async with SessionLocal() as session:
            tenant = (await session.execute(select(Tenant).where(Tenant.slug == tenant_slug))).scalar_one_or_none()
            if not tenant:
                raise typer.BadParameter(f"Unknown tenant slug: {tenant_slug}")
            pwd = password or random_password()
            errors = password_policy_errors(pwd, email)
            if errors:
                raise typer.BadParameter("; ".join(errors))
            user, created = await ensure_user(session, tenant=tenant, email=email, password=pwd,
                                              full_name=name or email.split("@")[0], full_name_ar="",
                                              roles=[role])
            await session.commit()
            return {"id": user.id, "email": user.email, "created": created, "password": pwd if not password else "(set)"}

    typer.echo(json.dumps(_run(_inner()), indent=2))


@app.command("reset-password")
def reset_password(tenant_slug: str, email: str, password: str = ""):
    """Reset a user's password and force a change at next login."""

    async def _inner():
        from app.db.session import bind_tenant

        async with SessionLocal() as session:
            tenant = (await session.execute(select(Tenant).where(Tenant.slug == tenant_slug))).scalar_one_or_none()
            if not tenant:
                raise typer.BadParameter("Unknown tenant")
            # `app_user` is tenant-scoped: on an unbound session this lookup matches no row and raises
            # nothing, so every existing user was reported as "Unknown user".
            await bind_tenant(session, tenant.id)
            user = (await session.execute(
                select(User).where(User.tenant_id == tenant.id, User.email == email.lower())
            )).scalar_one_or_none()
            if not user:
                raise typer.BadParameter("Unknown user")
            pwd = password or random_password()
            user.hashed_password = hash_password(pwd)
            user.must_change_password = True
            user.failed_logins = 0
            user.locked_until = None
            await session.commit()
            return {"email": user.email, "password": pwd}

    typer.echo(json.dumps(_run(_inner()), indent=2))


@app.command()
def purge():
    """Run retention purges and pending erasure requests for every tenant."""

    async def _inner():
        from app.db.session import tenant_session
        from app.services.privacy import purge_expired

        # One bound session per tenant, the same shape as the `retention-purge` task. On an unbound
        # session every tenant-scoped delete matches nothing and raises nothing, so this command
        # reported a purge for every tenant and purged none of them.
        results = {}
        async with SessionLocal() as session:
            tenants = [(row[0], row[1]) for row in (await session.execute(
                select(Tenant.id, Tenant.slug).order_by(Tenant.created_at)
            )).all()]
        for tenant_id, slug in tenants:
            async with tenant_session(tenant_id) as session:
                tenant = await session.get(Tenant, tenant_id)
                results[slug] = await purge_expired(session, tenant)
                await session.commit()
        return results

    typer.echo(json.dumps(_run(_inner()), indent=2, default=str))


@app.command("fx-refresh")
def fx_refresh():
    """Warm the FX cache for the supported currency pairs."""

    async def _inner():
        from app.db.session import active_tenant_ids, tenant_session
        from app.services.common import get_fx_rate

        pairs = [("USD", "EGP"), ("EUR", "EGP"), ("SAR", "EGP"), ("AED", "EGP"), ("CNY", "EGP")]
        out: dict[str, str] = {}
        # One bound session per tenant, exactly like the `fx-refresh` task in app/workers/tasks.py.
        # An fx_rate row belongs to a tenant: written from an unbound session it is refused by the
        # policy, and a row with no tenant at all is not the application role's to write.
        for tenant_id in await active_tenant_ids():
            async with tenant_session(tenant_id) as session:
                for base, quote in pairs:
                    out[f"{base}/{quote}"] = str(
                        await get_fx_rate(session, base, quote, tenant_id=tenant_id)
                    )
                await session.commit()
        return out

    typer.echo(json.dumps(_run(_inner()), indent=2))


@app.command("live-smoke")
def live_smoke(
    confirm: bool = typer.Option(False, "--confirm",
                                 help="Actually send real messages / place a real call / write a real object. "
                                      "Without this flag the command only prints what it would do and exits 2."),
    only: str = typer.Option("", "--only", help="Comma-separated subset: llm,email,whatsapp,telephony,storage,search"),
    email_to: str = typer.Option("", "--email-to", help="Recipient mailbox for the live email test "
                                                         "(or LIVE_SMOKE_EMAIL_TO)"),
    whatsapp_to: str = typer.Option("", "--whatsapp-to", help="Your own WhatsApp number, E.164 "
                                                               "(or LIVE_SMOKE_WHATSAPP_TO)"),
    call_to: str = typer.Option("", "--call-to", help="Your own number for the live voice call "
                                                       "(or LIVE_SMOKE_CALL_TO; requires VOICE_AI_ENABLED=true)"),
    timeout: int = typer.Option(60, "--timeout", help="Seconds to wait for delivery/settle"),
):
    """Call every *configured real vendor* once and report what happened. Sends real traffic.

    This is the go-live gate: run it against the production deployment before any tenant traffic is
    routed to it. It never prints secret values. A check whose vendor is still a fake is a FAIL in a
    strict (staging/production) deployment and a SKIP elsewhere.
    """
    from app.live_smoke import ALL_CHECKS, run_checks

    selected = [part.strip().lower() for part in only.split(",") if part.strip()] if only else list(ALL_CHECKS)
    unknown = [part for part in selected if part not in ALL_CHECKS]
    if unknown:
        typer.echo(f"unknown check(s): {', '.join(unknown)} — valid: {', '.join(ALL_CHECKS)}", err=True)
        raise typer.Exit(code=2)

    if not confirm:
        typer.echo("Refusing to run without --confirm. This command sends real messages, may place a "
                   "real phone call, and writes a real object to your bucket.\n"
                   f"APP_ENV={settings.app_env}  selected checks: {', '.join(selected)}\n"
                   "Re-run with --confirm (and --email-to/--whatsapp-to/--call-to as needed).")
        raise typer.Exit(code=2)

    results = _run(run_checks(only=selected,
                              email_to=email_to or os.environ.get("LIVE_SMOKE_EMAIL_TO", ""),
                              whatsapp_to=whatsapp_to,
                              call_to=call_to,
                              timeout_s=timeout))
    for result in results:
        line = f"[{result.status:4}] {result.name:10} {result.detail}"
        typer.echo(line)
    failed = [r for r in results if r.status == "FAIL"]
    typer.echo(json.dumps({"results": [r.as_dict() for r in results],
                           "failed": [r.name for r in failed]}, indent=2))
    if failed:
        raise typer.Exit(code=1)


@app.command()
def doctor():
    """Report what this process actually resolved: database, extensions, adapters, live events.

    Prints no secret values — only whether a variable is set. Exits non-zero when a strict
    deployment (staging/production) still has an unconfigured or faked critical provider, so the
    command is usable as a go-live gate in the runbook and in CI.
    """
    from sqlalchemy import text

    from app.core import providers

    db: dict[str, object] = {"driver": settings.database_url.split("://")[0]}

    async def _check() -> dict[str, object]:
        try:
            async with SessionLocal() as session:
                await session.execute(text("SELECT 1"))
                db["connectivity"] = "ok"
                try:
                    head = (await session.execute(
                        text("SELECT version_num FROM alembic_version")
                    )).scalar_one_or_none()
                    db["migration_head"] = head or "none"
                except Exception:  # noqa: BLE001 - a fresh database has no alembic table yet
                    db["migration_head"] = "none"
                if "postgresql" in settings.database_url:
                    rows = (await session.execute(text(
                        "SELECT extname FROM pg_extension WHERE extname IN "
                        "('vector', 'pg_trgm', 'citext', 'pgcrypto') ORDER BY extname"
                    ))).scalars().all()
                    db["extensions"] = list(rows)
        except Exception as exc:  # noqa: BLE001 - the report must survive an unreachable database
            db["connectivity"] = f"failed: {type(exc).__name__}"
        return db

    selected = {
        "whatsapp": settings.whatsapp_provider,
        "sms": settings.sms_provider,
        "telephony": settings.telephony_provider,
        "llm": settings.llm_provider,
        "email": settings.email_provider,
        "search": settings.search_provider,
        "stt": settings.stt_provider,
        "ocr": settings.ocr_provider,
        "erp": settings.erp_provider,
        "payment": settings.payment_provider,
    }
    from app.core import rate_limit as _rate_limit

    async def _redis_status() -> dict[str, object]:
        if not settings.redis_url:
            return {"configured": False, "mode": "single-replica (in-process live events)"}
        try:
            import redis.asyncio as aioredis

            client = aioredis.from_url(settings.redis_url, socket_connect_timeout=2)
            await asyncio.wait_for(client.ping(), timeout=2)
            await client.aclose()
            return {"configured": True, "mode": "redis", "reachable": True}
        except Exception as exc:  # noqa: BLE001 - doctor reports, never crashes
            return {"configured": True, "mode": "redis", "reachable": False,
                    "error": f"{type(exc).__name__}: {str(exc)[:120]}"}

    _run(_check())
    redis_status = _run(_redis_status())
    fakes = providers.fake_selections(settings)
    critical_fakes = providers.critical_fake_selections(settings)
    problems = providers.problems(settings)
    critical_names = {entry.split("=", 1)[0] for entry in critical_fakes}
    payload = {
        "app_env": settings.app_env,
        "strict_providers": settings.strict_providers,
        "allow_fake_providers": settings.allow_fake_providers,
        "database": db["driver"],
        "database_check": db,
        "tenant_rls_enabled": settings.tenant_rls_enabled,
        "llm_provider": settings.llm_provider,
        "llm_model": settings.llm_model,
        "providers": [
            {"name": name, "selected": value or "fake",
             "mode": "fake" if (value or "").lower() in providers.FAKE_PROVIDERS else "real",
             "critical": f"{name.upper()}_PROVIDER" in critical_names}
            for name, value in selected.items()
        ],
        "fakes": fakes,
        "critical_fakes": critical_fakes,
        "missing_credentials": problems,
        "ws_fanout_enabled": settings.ws_fanout_enabled,
        "redis": redis_status,
        "redis_configured": bool(settings.redis_url),
        "rate_limit_backend": _rate_limit.backend_name(),
        "storage": {"bucket": settings.aws_storage_bucket or "local-disk",
                    "mode": "s3" if settings.aws_storage_bucket else "local",
                    "endpoint": settings.aws_endpoint or ("aws-default" if settings.aws_storage_bucket else "")},
        "accounting_enabled": settings.accounting_enabled,
        "sso": {"enabled": settings.sso_enabled,
                "issuer": settings.oidc_issuer_url or None,
                "client_configured": bool(settings.oidc_client_id and settings.oidc_client_secret)},
        "embedding_provider": settings.embedding_provider,
        "bootstrap_on_start": settings.bootstrap_on_start,
        "public_url": settings.public_app_url,
        "note": ("Every adapter is real." if not fakes else
                 ("APP_ENV is strict: the deployment must NOT boot with these fakes "
                  "(see missing_credentials / critical_fakes)." if settings.strict_providers else
                  "Adapters listed under 'fakes' run in sandbox mode with deterministic data.")),
    }
    typer.echo(json.dumps(payload, indent=2, default=str))
    if settings.strict_providers and (problems or critical_fakes):
        raise typer.Exit(code=1)


if __name__ == "__main__":
    app()
