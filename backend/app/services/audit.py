"""Append-only, hash-chained audit trail (FR-AUTH-4, NFR-AI-2).

Every row carries `row_hash = sha256(prev_hash + canonical payload)` and the `prev_hash` of the row
before it in the same chain (one chain per tenant, plus a chain for platform-level rows where
`tenant_id` is NULL). `verify_chain` walks a chain and reports the first row whose stored hashes do
not match a recomputation, so an UPDATE or a DELETE in the middle of the trail is detectable — by a
DBA, by a migration, or by anything else that can write to the table.

What this does **not** do (and what the docs must not claim):

* it does not stop a writer: the trigger on PostgreSQL does that for UPDATE/DELETE, and the
  application role has no UPDATE/DELETE grant, but a superuser can still drop the trigger;
* it cannot detect the deletion of the *last* row of a chain (there is nothing after it to disagree);
  an external anchor (publishing the head hash, or shipping the trail to append-only storage) is what
  closes that gap;
* the hash is not a signature: it proves internal consistency, not who wrote it.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import and_, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.db.models.entities import AuditLog

SENSITIVE_KEYS = {"password", "hashed_password", "totp_secret", "api_key", "token", "secret", "phone", "email"}

#: Serialises appends per chain on backends without advisory locks (SQLite, dev and test only).
_CHAIN_LOCKS: dict[str, asyncio.Lock] = {}

GENESIS = ""


def sanitize(payload: dict[str, Any] | None) -> dict[str, Any] | None:
    if payload is None:
        return None

    def scrub(value: Any, key: str = "") -> Any:
        if isinstance(value, dict):
            return {k: ("***" if k.lower() in SENSITIVE_KEYS else scrub(v, k)) for k, v in value.items()}
        if isinstance(value, list):
            return [scrub(v, key) for v in value]
        return value

    return scrub(payload)


def chain_key(tenant_id: str | None) -> str:
    return tenant_id or ""


def payload_for(*, tenant_id: str | None, created_at: datetime, actor_type: str, actor_id: str | None,
                actor_label: str, action: str, entity_type: str, entity_id: str | None,
                before: dict | None, after: dict | None, ip: str, request_id: str) -> dict[str, Any]:
    """The hashed part of a row. Any field an attacker could change must be in here."""
    return {
        "tenant_id": tenant_id,
        "created_at": created_at.isoformat(),
        "actor_type": actor_type,
        "actor_id": actor_id,
        "actor_label": actor_label,
        "action": action,
        "entity_type": entity_type,
        "entity_id": entity_id,
        "before": before,
        "after": after,
        "ip": ip,
        "request_id": request_id,
    }


def digest(prev_hash: str, payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256((prev_hash + canonical).encode()).hexdigest()


async def _lock_chain(session: AsyncSession, chain: str) -> asyncio.Lock | None:
    """Serialise appends for one chain so two writers cannot fork it."""
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        # Transaction-scoped: released when this transaction ends, committed or rolled back.
        await session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
                              {"key": f"procureai:audit:{chain}"})
        return None
    lock = _CHAIN_LOCKS.setdefault(chain, asyncio.Lock())
    await lock.acquire()
    return lock


def _fresh_engine(session: AsyncSession) -> AsyncEngine | None:
    """The engine to open a second connection from, or None when there is none to open.

    `session.bind` is an engine in the application. A session bound to a connection instead - a
    nested caller, a test that holds one - has nothing to open a second connection from, and asking
    it for one would raise AttributeError rather than read a head.
    """
    bind = session.bind
    if isinstance(bind, AsyncEngine) and bind.dialect.name == "postgresql":
        return bind
    return None


async def _last_hash(session: AsyncSession, tenant_id: str | None) -> str:
    if tenant_id is None and _fresh_engine(session) is not None:
        # The platform chain is invisible to the application role, so the SELECT below always came
        # back empty for it and every platform entry started from GENESIS: the second one then failed
        # `verify_chain` with prev_hash_mismatch for whoever could read the chain. This function
        # (migration 0037) answers with the head hash and nothing else, which is all an append needs.
        #
        # On a connection of its own, opened after the caller holds the chain's advisory lock. The
        # caller's transaction may have started before the previous writer committed - at REPEATABLE
        # READ its snapshot then predates that commit, the function answers from the stale snapshot,
        # and two appends both chain from GENESIS. A fresh connection always starts a fresh snapshot.
        async with _fresh_engine(session).connect() as fresh:
            head = (await fresh.execute(
                text("SELECT audit_platform_last_hash()"))).scalar_one_or_none()
        return head or GENESIS
    condition = AuditLog.tenant_id.is_(None) if tenant_id is None else AuditLog.tenant_id == tenant_id
    row = (await session.execute(
        select(AuditLog.row_hash).where(condition)
        .order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).limit(1)
    )).scalar_one_or_none()
    return row or GENESIS


async def _head_after_conflict(session: AsyncSession, tenant_id: str | None) -> str:
    """The head of a chain, read on a snapshot that starts now.

    Used only after an append lost a race with another writer. Re-reading through the caller's
    session would answer from the same snapshot that produced the losing head - at REPEATABLE READ it
    never moves - so the retry would collide again and the caller would get a 500 for a concurrency
    artifact. A fresh connection is not enough on its own for a tenant chain: it carries no
    `app.tenant_id`, the policy would hide the row it is looking for, and the answer would be
    GENESIS. The tenant is set on that connection for the length of the read.
    """
    engine = _fresh_engine(session)
    if engine is None or tenant_id is None:
        return await _last_hash(session, tenant_id)
    async with engine.connect() as fresh:
        async with fresh.begin():
            await fresh.execute(text("SELECT set_config('app.tenant_id', :tid, true)"),
                                {"tid": tenant_id})
            head = (await fresh.execute(
                text("SELECT row_hash FROM audit_log WHERE tenant_id = :tid "
                     "ORDER BY created_at DESC, id DESC LIMIT 1"),
                {"tid": tenant_id})).scalar_one_or_none()
    return head or GENESIS


async def _append(session: AsyncSession, entry: AuditLog) -> None:
    """Insert one row inside a savepoint, so a lost race can be retried on the same transaction.

    Without the savepoint a unique violation aborts the caller's business transaction, and `audit()`
    is called inside it: a concurrency artifact would surface as a 500 on a real action.
    """
    async with session.begin_nested():
        session.add(entry)
        await session.flush()


async def audit(
    session: AsyncSession,
    *,
    tenant_id: str | None,
    action: str,
    actor_type: str = "user",
    actor_id: str | None = None,
    actor_label: str = "",
    entity_type: str = "",
    entity_id: str | None = None,
    before: dict | None = None,
    after: dict | None = None,
    ip: str = "",
    request_id: str = "",
) -> AuditLog:
    clean_before, clean_after = sanitize(before), sanitize(after)
    lock = await _lock_chain(session, chain_key(tenant_id))
    try:
        # Inside the lock, not before it: `created_at` is what `verify_chain` orders by, so a writer
        # that waited here must not carry the timestamp it had when it arrived. Otherwise it chains
        # onto the row that won the lock and then sorts before it, and verification reports a break
        # with no duplicate head anywhere to explain it.
        created_at = datetime.now(UTC)
        payload = payload_for(tenant_id=tenant_id, created_at=created_at, actor_type=actor_type,
                              actor_id=actor_id, actor_label=actor_label, action=action,
                              entity_type=entity_type, entity_id=entity_id, before=clean_before,
                              after=clean_after, ip=ip, request_id=request_id)
        def build(prev_hash: str) -> AuditLog:
            """The same row for a different predecessor: only the chain fields change."""
            return AuditLog(
                tenant_id=tenant_id,
                created_at=created_at,
                actor_type=actor_type,
                actor_id=actor_id,
                actor_label=actor_label,
                action=action,
                entity_type=entity_type,
                entity_id=entity_id,
                before=clean_before,
                after=clean_after,
                ip=ip,
                request_id=request_id,
                prev_hash=prev_hash,
                row_hash=digest(prev_hash, payload),
            )

        prev_hash = await _last_hash(session, tenant_id)
        entry = build(prev_hash)
        try:
            await _append(session, entry)
        except IntegrityError:
            # The head this append chained onto was already taken by a writer that committed after
            # our snapshot was fixed. One retry against a head read on a fresh snapshot, and a second
            # failure is a real one and belongs to the caller.
            prev_hash = await _head_after_conflict(session, tenant_id)
            entry = build(prev_hash)
            await _append(session, entry)
    finally:
        if lock is not None:
            lock.release()
    return entry


async def verify_chain(session: AsyncSession, tenant_id: str | None, *, limit: int = 0) -> dict[str, Any]:
    """Recompute one chain and report the first row that does not match.

    `ok` means every stored hash matches a recomputation from the genesis hash. `checked` is how many
    rows were walked, `head` is the current head hash (what an external anchor would publish).
    """
    condition = AuditLog.tenant_id.is_(None) if tenant_id is None else AuditLog.tenant_id == tenant_id
    query = select(AuditLog).where(condition).order_by(AuditLog.created_at, AuditLog.id)
    if limit:
        query = query.limit(limit)
    rows = list((await session.execute(query)).scalars().all())
    prev = GENESIS
    for index, row in enumerate(rows):
        payload = payload_for(tenant_id=row.tenant_id, created_at=row.created_at,
                              actor_type=row.actor_type, actor_id=row.actor_id,
                              actor_label=row.actor_label, action=row.action,
                              entity_type=row.entity_type, entity_id=row.entity_id,
                              before=row.before, after=row.after, ip=row.ip,
                              request_id=row.request_id)
        expected = digest(prev, payload)
        if row.prev_hash != prev or row.row_hash != expected:
            return {"ok": False, "checked": index + 1, "total": len(rows), "broken_at": row.id,
                    "broken_action": row.action, "broken_at_time": row.created_at.isoformat(),
                    "reason": "prev_hash_mismatch" if row.prev_hash != prev else "row_hash_mismatch",
                    "head": rows[-1].row_hash if rows else GENESIS}
        prev = row.row_hash
    return {"ok": True, "checked": len(rows), "total": len(rows), "head": prev}


async def list_audit(
    session: AsyncSession,
    tenant_id: str,
    *,
    action: str | None = None,
    entity_type: str | None = None,
    entity_id: str | None = None,
    actor_type: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[AuditLog], int]:
    filters = [AuditLog.tenant_id == tenant_id]
    if action:
        filters.append(AuditLog.action.like(f"{action}%"))
    if entity_type:
        filters.append(AuditLog.entity_type == entity_type)
    if entity_id:
        filters.append(AuditLog.entity_id == entity_id)
    if actor_type:
        filters.append(AuditLog.actor_type == actor_type)
    where = and_(*filters)
    total = (await session.execute(select(func.count()).select_from(AuditLog).where(where))).scalar_one()
    rows = (
        await session.execute(
            select(AuditLog).where(where).order_by(AuditLog.created_at.desc()).limit(limit).offset(offset)
        )
    ).scalars().all()
    return list(rows), int(total)
