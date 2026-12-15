"""Database-claimed publishing and the lightweight in-process scheduler.

Scheduled posts are claimed with a conditional UPDATE before any network call.
This is the cross-process exclusion point; no row lock is held while calling a
platform. A stale claim is marked uncertain and is never automatically retried
because the platform may have accepted a request before the process died.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

from fastapi import HTTPException
from sqlalchemy import not_, select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.config import settings
from app.core.feature_gates import allowed
from app.core.timeutils import utcnow
from app.database import SessionLocal
from app.models.post import Post
from app.models.autopilot import AutopilotAutomation, AutopilotRun
from app.models.social_account import SocialAccount
from app.schemas.post import Platform, PostStatus
from app.schemas.social_account import AccountStatus
from app.services.publisher import PublishResult, get_publisher
from app.services.autopilot import process_due_automations
from app.services.social_accounts.service import effective_status, missing_required_scopes, refresh_tokens

logger = logging.getLogger(__name__)
PUBLISH_STALE_AFTER = timedelta(minutes=15)


def _media_urls(post: Post) -> list[str]:
    items = post.media or []
    return [item["url"] for item in items if isinstance(item, dict) and item.get("url")]


def _claim_post(db: Session, post_id: int, *, scheduled_only: bool) -> Post | None:
    """Atomically transition an eligible post to publishing.

    Every entry point (scheduler and manual publish) uses this claim. A lost
    race returns None and cannot invoke a publisher twice.
    """
    now = utcnow()
    eligible = [PostStatus.scheduled.value]
    if not scheduled_only:
        eligible.extend([PostStatus.draft.value, PostStatus.failed.value, PostStatus.simulated.value])
    conditions = [Post.id == post_id, Post.status.in_(eligible)]
    if scheduled_only:
        conditions.extend([Post.scheduled_time.is_not(None), Post.scheduled_time <= now])
    try:
        claimed = db.execute(
            update(Post)
            .where(*conditions)
            .values(
                status=PostStatus.publishing.value,
                publishing_started_at=now,
                publish_attempts=Post.publish_attempts + 1,
                error=None,
                updated_at=now,
            )
            .execution_options(synchronize_session=False)
        )
    except OperationalError:
        # SQLite reports a competing read->write upgrade as locked rather than
        # waiting for the winner. Treat that as a lost claim, never as a reason
        # to invoke the publisher without ownership.
        db.rollback()
        return None
    if claimed.rowcount != 1:
        db.rollback()
        return None
    db.commit()
    post = db.get(Post, post_id)
    if post is not None:
        db.refresh(post)
    return post




def _resolve_account_for_post(db: Session, post: Post, platform: Platform) -> SocialAccount | None:
    """Resolve the connected account for a post.

    LinkedIn supports multiple destinations; select by explicit platform_options.
    Never fall back from company page to personal profile.
    """
    if platform == Platform.linkedin:
        opts = post.platform_options if isinstance(post.platform_options, dict) else {}
        li = opts.get("linkedin") if isinstance(opts.get("linkedin"), dict) else {}
        destination = str(li.get("destination") or "personal").lower().strip()
        if destination == "organization":
            org_id = str(li.get("organization_id") or "").strip()
            if org_id.startswith("urn:li:organization:"):
                org_id = org_id.rsplit(":", 1)[-1]
            if not org_id:
                return None
            return db.scalars(
                select(SocialAccount).where(
                    SocialAccount.user_id == post.user_id,
                    SocialAccount.platform == platform.value,
                    SocialAccount.account_id == f"org:{org_id}",
                )
            ).first()
        # personal (default / legacy)
        personal = db.scalars(
            select(SocialAccount).where(
                SocialAccount.user_id == post.user_id,
                SocialAccount.platform == platform.value,
                not_(SocialAccount.account_id.like("org:%")),
            )
        ).first()
        if personal is not None:
            return personal
        # Legacy fallback only if there is exactly one LinkedIn row total.
        rows = list(db.scalars(select(SocialAccount).where(SocialAccount.user_id == post.user_id, SocialAccount.platform == platform.value)).all())
        return rows[0] if len(rows) == 1 else None

    return db.scalars(
        select(SocialAccount).where(
            SocialAccount.user_id == post.user_id,
            SocialAccount.platform == platform.value,
        )
    ).first()
async def publish_post(db: Session, post: Post, *, scheduled_only: bool = False, confirm_uncertain: bool = False) -> Post:
    """Publish a single post using an atomic claim and current account checks.

    `scheduled_only=True` is reserved for scheduler work; manual publish-now
    can explicitly take drafts/failed posts as well. A failed/uncertain previous
    attempt is never retried by the scheduler.
    """
    post_id = post.id
    db.refresh(post)
    if post.publish_outcome_uncertain and not confirm_uncertain:
        raise HTTPException(status_code=409, detail="The previous publish outcome is unknown. Check the platform first, then explicitly confirm retry if the post is not there.")
    claimed = _claim_post(db, post_id, scheduled_only=scheduled_only)
    if claimed is None:
        current = db.get(Post, post_id)
        if current is None:
            raise HTTPException(status_code=404, detail="Post not found")
        if scheduled_only:
            return current
        raise HTTPException(status_code=409, detail=f"Post cannot be published while its status is '{current.status}'")
    post = claimed

    try:
        platform = Platform(post.platform)
        account = _resolve_account_for_post(db, post, platform)
        autopilot_run = db.scalars(
            select(AutopilotRun).where(AutopilotRun.plan_id == post.plan_id)
        ).first() if post.plan_id else None
        automation = db.get(AutopilotAutomation, autopilot_run.automation_id) if autopilot_run else None

        # Stopping an automation cancels its not-yet-started scheduled posts.
        # A post already claimed as publishing is allowed to finish.
        if autopilot_run and not allowed("autopilot", post.user_id):
            result = PublishResult(
                success=False,
                error="Autopilot is disabled for this account; this post was not published.",
            )
        elif autopilot_run and (autopilot_run.status == "cancelled" or (automation and automation.status == "stopped")):
            result = PublishResult(success=False, error="This Autopilot post was cancelled before publishing.")
        elif autopilot_run and post.approval_status != "approved":
            result = PublishResult(success=False, error="Autopilot post is not approved for publishing.")
        elif account is None:
            if autopilot_run:
                result = PublishResult(success=False, error=f"The {platform.value} account/destination is no longer connected.")
            elif platform == Platform.linkedin:
                # Never simulate LinkedIn publishes; destination must be explicitly connected.
                result = PublishResult(
                    success=False,
                    error="LinkedIn destination is not connected. Connect the selected personal profile or Company Page first.",
                )
            else:
                # Preserve local preview/testing workflows, but persist and
                # report their outcome as simulated rather than published.
                publisher = get_publisher(platform, None, db)
                result = await publisher.publish(
                    content=post.content, hashtags=post.hashtags or [],
                    media_urls=_media_urls(post), options=post.platform_options or None,
                )
        elif missing_required_scopes(account):
            missing = ", ".join(missing_required_scopes(account))
            result = PublishResult(success=False, error=f"The {platform.value} account is missing publishing permissions: {missing}. Reconnect it before publishing.")
        else:
            account_status = effective_status(account)
            if account_status == AccountStatus.token_expired:
                try:
                    await refresh_tokens(db, account)
                except Exception as exc:
                    logger.info("Token refresh failed before publishing post %s: %s", post.id, exc)
                account_status = effective_status(account)
            if account_status != AccountStatus.connected:
                result = PublishResult(success=False, error=f"The {platform.value} account is not connected ({account_status.value}). Token refresh failed or permission was revoked; reconnect it before publishing.")
            else:
                # Account state and saved scopes are checked immediately before
                # the platform request. A platform can still revoke permission
                # after this check; adapters surface that as a failed result.
                publisher = get_publisher(platform, account, db)
                result = await publisher.publish(
                    content=post.content,
                    hashtags=post.hashtags or [],
                    media_urls=_media_urls(post),
                    options=post.platform_options or None,
                )
    except (TimeoutError, asyncio.TimeoutError) as exc:
        result = PublishResult(
            success=False,
            error="Publishing timed out. The platform may have accepted the post; verify the account before retrying.",
        )
    except Exception as exc:  # adapter failure must not take down scheduler loop
        logger.exception("Publisher raised for post %s", post.id)
        result = PublishResult(success=False, error=f"Publisher error: {exc}")

    if result.success and getattr(result, "simulated", False):
        post.status = PostStatus.simulated.value
        post.error = "Simulated result only. No social media platform received this post."
        post.external_id = result.external_id
        post.publish_outcome_uncertain = False
    elif result.success:
        post.status = PostStatus.published.value
        post.published_time = utcnow()
        post.external_id = result.external_id
        post.error = None
    else:
        post.status = PostStatus.failed.value
        post.error = result.error or "The publisher did not confirm publication."
    post.publish_outcome_uncertain = bool(
        not result.success and result.error and any(
            marker in result.error.lower() for marker in ("timeout", "timed out")
        )
    )
    post.publishing_started_at = None
    db.commit()
    db.refresh(post)

    if post.plan_id:
        run = db.scalars(select(AutopilotRun).where(AutopilotRun.plan_id == post.plan_id)).first()
        owner = db.get(AutopilotAutomation, run.automation_id) if run else None
        if run and owner:
            from app.services.autopilot import add_activity
            if post.status == PostStatus.published.value:
                add_activity(db, owner, "post_published", f"Published post #{post.id} to {post.platform}.", run=run, details={"post_id": post.id, "platform": post.platform, "external_id": post.external_id})
            elif post.status == PostStatus.simulated.value:
                add_activity(db, owner, "post_simulated", f"Post #{post.id} was simulated; it was not published to {post.platform}.", run=run, details={"post_id": post.id, "platform": post.platform, "external_id": post.external_id})
            else:
                add_activity(db, owner, "post_publish_failed", f"Publishing post #{post.id} to {post.platform} failed.", run=run, details={"post_id": post.id, "platform": post.platform}, error=post.error)
            db.commit()
    return post


def recover_stale_publications(db: Session | None = None, *, now=None) -> int:
    """Mark interrupted publishes uncertain; never retry an ambiguous result."""
    owns_session = db is None
    db = db or SessionLocal()
    now = now or utcnow()
    try:
        stale_before = now - PUBLISH_STALE_AFTER
        rows = list(db.scalars(select(Post).where(
            Post.status == PostStatus.publishing.value,
            Post.publishing_started_at.is_not(None),
            Post.publishing_started_at <= stale_before,
        )).all())
        recovered = 0
        for row in rows:
            claim = db.execute(update(Post).where(
                Post.id == row.id,
                Post.status == PostStatus.publishing.value,
                Post.publishing_started_at <= stale_before,
            ).values(
                status=PostStatus.failed.value,
                error="Publishing was interrupted and its outcome is unknown. Check the platform before retrying to avoid a duplicate post.",
                publishing_started_at=None,
                publish_outcome_uncertain=True,
                updated_at=now,
            ))
            recovered += int(claim.rowcount == 1)
        db.commit()
        return recovered
    finally:
        if owns_session:
            db.close()


async def process_due_posts() -> int:
    """Claim and publish each due post. Concurrent workers race safely at claim."""
    db = SessionLocal()
    try:
        recover_stale_publications(db)
        due_ids = list(db.scalars(
            select(Post.id).where(
                Post.status == PostStatus.scheduled.value,
                Post.scheduled_time.is_not(None),
                Post.scheduled_time <= utcnow(),
            ).order_by(Post.scheduled_time, Post.id).limit(100)
        ).all())
        for post_id in due_ids:
            post = db.get(Post, post_id)
            if post is not None:
                await publish_post(db, post, scheduled_only=True)
        return len(due_ids)
    finally:
        db.close()


async def scheduler_loop(stop_event: asyncio.Event) -> None:
    interval = settings.scheduler_poll_seconds
    logger.info("Scheduler started (poll every %ss)", interval)
    while not stop_event.is_set():
        try:
            await process_due_posts()
            await process_due_automations()
        except Exception:
            logger.exception("Scheduler iteration failed")
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval)
        except asyncio.TimeoutError:
            pass
    logger.info("Scheduler stopped")
