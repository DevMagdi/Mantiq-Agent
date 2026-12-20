"""Analytics, admin, audit, notifications, billing, platform and public (no-login) endpoints."""
from __future__ import annotations

import logging
from datetime import UTC, datetime

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.api.deps import (
    Context,
    current_context,
    require,
)
from app.core.errors import NotFound
from app.db.models.entities import (
    Comment,
    Notification,
    User,
)

log = logging.getLogger("procureai.api.admin")
router = APIRouter(tags=["admin"])


# ------------------------------------------------------------------ notifications & comments
#: A notification outlives the role that produced it: a person who held `finance_approver` when an
#: approval was raised still has "Approval required: RFQ-7 (EGP 1,232,000)" in their inbox after the
#: role is taken away, with a link into the approval. What a notification may name is therefore
#: re-checked when it is read, not only when it was written.
NOTIFICATION_PERMISSIONS: dict[str, str] = {
    "approval_required": "approval:read",
    "approval_rejected": "approval:read",
    "approval_revision": "approval:read",
    "approval_completed": "approval:read",
    "approval_delegated": "approval:read",
    "approval_escalation": "approval:read",
}


def _visible_notification(ctx: Context, kind: str) -> bool:
    required = NOTIFICATION_PERMISSIONS.get(kind or "")
    return required is None or ctx.can(required)


@router.get("/notifications", summary="Notification centre")
async def notifications(ctx: Context = Depends(current_context), unread_only: bool = False):
    query = select(Notification).where(Notification.tenant_id == ctx.tenant_id,
                                       (Notification.user_id == ctx.user_id) | Notification.user_id.is_(None))
    if unread_only:
        query = query.where(Notification.read_at.is_(None))
    rows = list((await ctx.session.execute(
        query.order_by(Notification.created_at.desc()).limit(50)
    )).scalars().all())
    rows = [row for row in rows if _visible_notification(ctx, row.kind)]
    unread_rows = (await ctx.session.execute(
        select(Notification.kind, func.count()).where(
            Notification.tenant_id == ctx.tenant_id, Notification.read_at.is_(None),
            (Notification.user_id == ctx.user_id) | Notification.user_id.is_(None))
        .group_by(Notification.kind)
    )).all()
    unread = sum(count for kind, count in unread_rows if _visible_notification(ctx, kind))
    return {"items": [{"id": n.id, "kind": n.kind, "title": n.title, "title_ar": n.title_ar,
                       "body": n.body, "link": n.link, "severity": n.severity, "read_at": n.read_at,
                       "created_at": n.created_at} for n in rows], "unread": int(unread)}


@router.post("/notifications/{notification_id}/read", summary="Mark one notification read")
async def mark_read(notification_id: str, ctx: Context = Depends(current_context)):
    # The caller's own notifications and the tenant-wide ones: without the user filter a colleague's
    # notification could be marked read by anyone in the tenant who knew its id.
    row = (await ctx.session.execute(
        select(Notification).where(Notification.id == notification_id,
                                   Notification.tenant_id == ctx.tenant_id,
                                   (Notification.user_id == ctx.user_id)
                                   | Notification.user_id.is_(None))
    )).scalar_one_or_none()
    if not row:
        raise NotFound("Notification not found.")
    row.read_at = datetime.now(UTC)
    await ctx.session.commit()
    return {"ok": True}


@router.post("/notifications/read-all", summary="Mark all notifications read")
async def mark_all_read(ctx: Context = Depends(current_context)):
    rows = list((await ctx.session.execute(
        select(Notification).where(Notification.tenant_id == ctx.tenant_id,
                                   Notification.user_id == ctx.user_id, Notification.read_at.is_(None))
    )).scalars().all())
    for row in rows:
        row.read_at = datetime.now(UTC)
    await ctx.session.commit()
    return {"updated": len(rows)}


class CommentIn(BaseModel):
    body: str = Field(min_length=1, max_length=4000)
    rfq_id: str | None = None
    pr_id: str | None = None
    mentions: list[str] = Field(default_factory=list)


@router.post("/comments", status_code=201, summary="Comment on an RFQ/PR with @mentions")
async def create_comment(payload: CommentIn, ctx: Context = Depends(require("comment:create"))):
    comment = Comment(tenant_id=ctx.tenant_id, rfq_id=payload.rfq_id, pr_id=payload.pr_id,
                      author_id=ctx.user_id, author_name=ctx.user.full_name, body=payload.body,
                      mentions=payload.mentions)
    ctx.session.add(comment)
    await ctx.session.flush()
    for user_id in payload.mentions:
        user = (await ctx.session.execute(
            select(User).where(User.id == user_id, User.tenant_id == ctx.tenant_id)
        )).scalar_one_or_none()
        if user:
            from app.services.common import notify

            await notify(ctx.session, tenant_id=ctx.tenant_id, user_id=user.id, kind="mention",
                         title=f"{ctx.user.full_name} mentioned you", title_ar=f"{ctx.user.full_name} أشار إليك",
                         body=payload.body[:200], link=f"/rfqs/{payload.rfq_id}" if payload.rfq_id else "/requests")
    await ctx.session.commit()
    return {"id": comment.id}


@router.get("/comments", summary="List comments for an RFQ or PR")
async def list_comments(ctx: Context = Depends(current_context), rfq_id: str | None = None,
                        pr_id: str | None = None):
    query = select(Comment).where(Comment.tenant_id == ctx.tenant_id)
    if rfq_id:
        query = query.where(Comment.rfq_id == rfq_id)
    if pr_id:
        query = query.where(Comment.pr_id == pr_id)
    rows = list((await ctx.session.execute(query.order_by(Comment.created_at))).scalars().all())
    return {"items": [{"id": c.id, "author_name": c.author_name, "body": c.body,
                       "mentions": c.mentions, "created_at": c.created_at} for c in rows]}


