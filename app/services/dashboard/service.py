"""Dashboard read model.

Everything here is derived from rows the user already owns — posts, connected
accounts, analytics snapshots and the billing ledger. Nothing is estimated: if
a platform has not reported a metric, the analytics block says it is
unavailable rather than showing a zero that looks like real data.
"""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.timeutils import utcnow
from app.models.post import Post
from app.models.social_account import SocialAccount
from app.models.content_plan import ContentPlan
from app.schemas.post import PostStatus
from app.services.analytics import service as analytics_service
from app.services.billing import service as billing_service


def _excerpt(text: str | None, limit: int = 140) -> str:
    clean = " ".join((text or "").split())
    return clean if len(clean) <= limit else clean[: limit - 1].rstrip() + "…"


def _post_row(post: Post) -> dict:
    return {
        "id": post.id,
        "platform": post.platform,
        "excerpt": _excerpt(post.content),
        "status": post.status,
        "approval_status": post.approval_status,
        "scheduled_time": post.scheduled_time,
        "published_time": post.published_time,
        "external_id": post.external_id,
        "error": post.error,
    }


def overview(db: Session, user_id: int, *, days: int = 30, top: int = 5) -> dict:
    status_counts = dict(
        db.execute(
            select(Post.status, func.count(Post.id))
            .where(Post.user_id == user_id)
            .group_by(Post.status)
        ).all()
    )
    pending_approvals = int(
        db.scalar(
            select(func.count(Post.id)).where(
                Post.user_id == user_id, Post.approval_status == "pending"
            )
        )
        or 0
    )
    connected_accounts = int(
        db.scalar(
            select(func.count(SocialAccount.id)).where(SocialAccount.user_id == user_id)
        )
        or 0
    )

    upcoming = db.scalars(
        select(Post)
        .where(
            Post.user_id == user_id,
            Post.status == PostStatus.scheduled.value,
            Post.scheduled_time.is_not(None),
            Post.scheduled_time >= utcnow(),
        )
        .order_by(Post.scheduled_time)
        .limit(5)
    ).all()
    next_week_count = int(db.scalar(
        select(func.count(Post.id)).where(
            Post.user_id == user_id,
            Post.status == PostStatus.scheduled.value,
            Post.scheduled_time >= utcnow(),
            Post.scheduled_time < utcnow() + timedelta(days=7),
        )
    ) or 0)

    recent_published = db.scalars(
        select(Post)
        .where(
            Post.user_id == user_id,
            Post.status.in_(
                (PostStatus.published.value, PostStatus.simulated.value)
            ),
        )
        .order_by(Post.published_time.desc().nullslast(), Post.id.desc())
        .limit(5)
    ).all()

    attention_posts = db.scalars(
        select(Post)
        .where(
            Post.user_id == user_id,
            (Post.status == PostStatus.failed.value)
            | (Post.approval_status == "pending"),
        )
        .order_by(Post.updated_at.desc(), Post.id.desc())
        .limit(8)
    ).all()

    accounts = db.scalars(
        select(SocialAccount).where(SocialAccount.user_id == user_id).order_by(SocialAccount.id)
    ).all()
    plans_needing_attention = db.scalars(
        select(ContentPlan)
        .where(ContentPlan.user_id == user_id, ContentPlan.status.in_(("strategy", "failed")))
        .order_by(ContentPlan.updated_at.desc())
        .limit(3)
    ).all()

    analytics = analytics_service.overview(db, user_id, days=days, top=top)
    usage = billing_service.usage_summary(db, user_id)
    subscription = billing_service.subscription_payload(db, user_id)

    reminders = []
    if pending_approvals:
        reminders.append({"kind": "approval", "count": pending_approvals,
                          "text": f"{pending_approvals} post{'s' if pending_approvals != 1 else ''} need approval before publishing.",
                          "href": "/history"})
    for account in accounts:
        if account.status != "connected":
            reminders.append({"kind": "account", "text": f"{(account.display_name or account.platform)} account needs attention ({account.status.replace('_', ' ')}).", "href": "/accounts"})
        elif account.token_expires_at and account.token_expires_at <= utcnow():
            reminders.append({"kind": "account", "text": f"{(account.display_name or account.platform)} access may have expired. Refresh or reconnect it.", "href": "/accounts"})
        else:
            recent_count = int(db.scalar(select(func.count(Post.id)).where(
                Post.user_id == user_id, Post.platform == account.platform,
                Post.status == PostStatus.published.value,
                Post.published_time >= utcnow() - timedelta(days=30),
            )) or 0)
            if recent_count == 0:
                reminders.append({"kind": "inactivity", "text": f"No posts were published to {account.display_name or account.platform} in the last 30 days.", "href": "/scheduler"})
    for plan in plans_needing_attention:
        label = "failed" if plan.status == "failed" else "unfinished"
        reminders.append({"kind": "plan", "text": f"Content plan ‘{plan.name}’ is {label}.", "href": "/planner"})
    failed_count = int(status_counts.get(PostStatus.failed.value, 0))
    next_steps = []
    if failed_count:
        next_steps.append({"text": f"Review {failed_count} failed post{'s' if failed_count != 1 else ''} and retry or edit them.", "href": "/history"})
    if next_week_count == 0:
        next_steps.append({"text": "There are no posts scheduled in the next seven days. Add a post or ask the Agent for a timely content idea.", "href": "/scheduler"})
    if not connected_accounts:
        next_steps.append({"text": "Connect a social account to enable publishing and platform analytics.", "href": "/accounts"})
    if not next_steps:
        next_steps.append({"text": "Ask the Agent to review your schedule and suggest your next content idea.", "href": "/agent"})

    return {
        "stats": {
            "total_posts": int(sum(status_counts.values())),
            "drafts": int(status_counts.get(PostStatus.draft.value, 0)),
            "scheduled": int(status_counts.get(PostStatus.scheduled.value, 0)),
            "publishing": int(status_counts.get(PostStatus.publishing.value, 0)),
            "published": int(status_counts.get(PostStatus.published.value, 0)),
            "simulated": int(status_counts.get(PostStatus.simulated.value, 0)),
            "failed": int(status_counts.get(PostStatus.failed.value, 0)),
            "pending_approvals": pending_approvals,
            "connected_accounts": connected_accounts,
        },
        "upcoming": [_post_row(post) for post in upcoming],
        "recent_published": [_post_row(post) for post in recent_published],
        "attention_posts": [_post_row(post) for post in attention_posts],
        "accounts": [{"id": a.id, "platform": a.platform, "name": a.display_name or a.username or a.platform,
                      "status": a.status, "token_expires_at": a.token_expires_at,
                      "last_synced_at": a.last_synced_at,
                      "published_last_30_days": int(db.scalar(select(func.count(Post.id)).where(
                          Post.user_id == user_id, Post.platform == a.platform,
                          Post.status == PostStatus.published.value,
                          Post.published_time >= utcnow() - timedelta(days=30),
                      )) or 0)} for a in accounts],
        "reminders": reminders,
        "next_steps": next_steps,
        "analytics": analytics,
        "usage": usage,
        "subscription": subscription,
        "generated_at": utcnow(),
    }
