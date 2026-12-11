"""Analytics sync + aggregation service.

Sync fetches real numbers from each platform and stores them with the exact
metrics that were returned. Aggregation only sums metrics declared additive and
only shows the latest value for gauges such as followers; nothing is estimated.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.core.feature_gates import allowed
from app.core.timeutils import utcnow
from app.database import SessionLocal
from app.models.analytics import (
    AnalyticsAccountDaily,
    AnalyticsPostMetric,
    AnalyticsSyncRun,
)
from app.models.post import Post
from app.models.social_account import SocialAccount
from app.services.analytics.providers import (
    ADDITIVE_METRICS,
    GAUGE_METRICS,
    AnalyticsFetch,
    DailyMetrics,
    fetch_facebook,
    fetch_instagram,
    fetch_linkedin,
    fetch_pinterest,
    fetch_pinterest_pins,
    fetch_threads,
    fetch_twitter,
    fetch_twitter_posts,
)

logger = logging.getLogger(__name__)

FETCHERS = {
    "facebook": fetch_facebook,
    "instagram": fetch_instagram,
    "threads": fetch_threads,
    "linkedin": fetch_linkedin,
    "twitter": fetch_twitter,
    "pinterest": fetch_pinterest,
}

#: Platforms whose per-post metrics need an extra call with the published ids.
POST_FETCHERS = {"twitter", "pinterest"}


@dataclass
class SyncResult:
    platform: str
    social_account_id: int
    status: str
    metrics_count: int = 0
    unavailable: list[dict] = field(default_factory=list)
    error: str | None = None


def default_days() -> int:
    return max(1, min(int(settings.analytics_default_days), 365))


def _is_fresh(db: Session, account_id: int) -> bool:
    ttl = max(1, int(settings.analytics_sync_ttl_minutes))
    cutoff = utcnow() - timedelta(minutes=ttl)
    last = db.scalar(
        select(AnalyticsSyncRun)
        .where(AnalyticsSyncRun.social_account_id == account_id)
        .order_by(AnalyticsSyncRun.started_at.desc())
        .limit(1)
    )
    if last is None:
        return False
    if last.status in {"failed", "unavailable"}:
        return False
    return last.started_at >= cutoff


def _save_daily(db: Session, account: SocialAccount, fetch: AnalyticsFetch) -> int:
    merged: dict[date, DailyMetrics] = {}
    for point in fetch.daily:
        if not point.metrics:
            continue
        existing = merged.get(point.day)
        if existing is None:
            merged[point.day] = DailyMetrics(
                day=point.day,
                metrics=dict(point.metrics),
                unavailable=list(point.unavailable or []),
            )
            continue
        existing.metrics.update(point.metrics)
        for item in point.unavailable or []:
            if item not in existing.unavailable:
                existing.unavailable.append(item)

    count = 0
    for day, point in sorted(merged.items()):
        row = db.scalar(
            select(AnalyticsAccountDaily).where(
                AnalyticsAccountDaily.social_account_id == account.id,
                AnalyticsAccountDaily.day == day,
            )
        )
        unavailable = [u.as_dict() for u in (point.unavailable or fetch.unavailable)]
        if row is None:
            row = AnalyticsAccountDaily(
                user_id=account.user_id,
                social_account_id=account.id,
                platform=account.platform,
                day=day,
            )
            db.add(row)
        row.metrics = dict(point.metrics)
        row.available_metrics = sorted(point.metrics.keys())
        row.unavailable_metrics = unavailable
        row.source = "platform_api"
        row.error = fetch.error
        row.captured_at = utcnow()
        count += 1
    return count


def _save_posts(
    db: Session, account: SocialAccount, fetch: AnalyticsFetch, extra_posts
) -> int:
    posts = db.scalars(
        select(Post).where(
            Post.user_id == account.user_id,
            Post.platform == account.platform,
            Post.external_id.is_not(None),
        )
    ).all()
    by_external = {str(p.external_id): p for p in posts if p.external_id}
    all_metrics = list(fetch.posts) + list(extra_posts)
    count = 0
    for item in all_metrics:
        if not item.metrics:
            continue
        post = by_external.get(item.external_id)
        if post is None:
            continue
        row = db.scalar(
            select(AnalyticsPostMetric).where(AnalyticsPostMetric.post_id == post.id)
        )
        if row is None:
            row = AnalyticsPostMetric(
                user_id=account.user_id,
                post_id=post.id,
                platform=account.platform,
            )
            db.add(row)
        row.social_account_id = account.id
        row.external_id = item.external_id
        row.metrics = dict(item.metrics)
        row.available_metrics = sorted(item.metrics.keys())
        row.unavailable_metrics = [u.as_dict() for u in item.unavailable]
        row.source = "platform_api"
        row.error = None
        row.captured_at = utcnow()
        count += 1
    return count


def _upsert_run(
    db: Session, account: SocialAccount, *, days: int, trigger: str
) -> AnalyticsSyncRun:
    run = AnalyticsSyncRun(
        user_id=account.user_id,
        social_account_id=account.id,
        platform=account.platform,
        status="failed",
        trigger=trigger,
        days=days,
    )
    db.add(run)
    return run


async def sync_account(
    db: Session,
    account: SocialAccount,
    *,
    days: int | None = None,
    trigger: str = "manual",
    force: bool = False,
) -> SyncResult:
    if not allowed("analytics", account.user_id):
        return SyncResult(
            platform=account.platform,
            social_account_id=account.id,
            status="skipped",
            error="Analytics is disabled for this user.",
        )
    days = days or default_days()
    if not force and _is_fresh(db, account.id):
        return SyncResult(
            platform=account.platform,
            social_account_id=account.id,
            status="skipped",
            error="Synced recently; use force to bypass the cache.",
        )

    if account.status != "connected":
        reason = f"Account is {account.status.replace('_', ' ')}; reconnect or refresh it before syncing analytics."
        run = _upsert_run(db, account, days=days, trigger=trigger)
        run.status = "unavailable"
        run.error = reason
        run.unavailable = [{"metric": f"{account.platform}_analytics", "reason": reason}]
        run.finished_at = utcnow()
        db.commit()
        return SyncResult(
            platform=account.platform,
            social_account_id=account.id,
            status="unavailable",
            unavailable=run.unavailable,
            error=reason,
        )

    run = _upsert_run(db, account, days=days, trigger=trigger)
    db.commit()
    db.refresh(run)

    fetcher = FETCHERS.get(account.platform)
    if fetcher is None:
        run.status = "failed"
        run.error = f"No analytics integration for {account.platform}."
        run.finished_at = utcnow()
        db.commit()
        return SyncResult(
            platform=account.platform,
            social_account_id=account.id,
            status="failed",
            error=run.error,
        )

    try:
        fetch = await fetcher(account, days)
    except Exception as exc:  # noqa: BLE001 - recorded, not hidden
        logger.exception("analytics fetch failed for account %s", account.id)
        run.status = "failed"
        run.error = f"{type(exc).__name__}: {exc}"
        run.finished_at = utcnow()
        db.commit()
        return SyncResult(
            platform=account.platform,
            social_account_id=account.id,
            status="failed",
            error=run.error,
        )

    extra_posts = []
    if account.platform in POST_FETCHERS:
        external_ids = db.scalars(
            select(Post.external_id).where(
                Post.user_id == account.user_id,
                Post.platform == account.platform,
                Post.external_id.is_not(None),
            )
        ).all()
        ids = [str(i) for i in external_ids if i]
        try:
            if account.platform == "twitter":
                extra_posts = await fetch_twitter_posts(account, ids)
            else:
                extra_posts = await fetch_pinterest_pins(account, ids, days)
        except Exception:  # noqa: BLE001
            logger.exception("per-post analytics fetch failed for %s", account.platform)

    count = _save_daily(db, account, fetch)
    count += _save_posts(db, account, fetch, extra_posts)

    unavailable = [u.as_dict() for u in fetch.unavailable]
    if fetch.has_metrics and unavailable:
        status = "partial"
    elif fetch.has_metrics:
        status = "completed"
    elif fetch.error or unavailable:
        status = "unavailable"
    else:
        status = "completed"

    run.status = status
    run.metrics_count = count
    run.unavailable = unavailable
    run.error = fetch.error
    run.finished_at = utcnow()

    error_text = (fetch.error or "").lower()
    if any(marker in error_text for marker in ("http 401", "code 190", "invalid oauth access token", "token has expired")):
        account.status = "token_expired"

    if count:
        account.last_synced_at = utcnow()
    db.commit()

    return SyncResult(
        platform=account.platform,
        social_account_id=account.id,
        status=status,
        metrics_count=count,
        unavailable=unavailable,
        error=fetch.error,
    )


async def sync_user(
    db: Session,
    user_id: int,
    *,
    days: int | None = None,
    trigger: str = "manual",
    force: bool = False,
) -> list[SyncResult]:
    if not allowed("analytics", user_id):
        return []
    accounts = db.scalars(
        select(SocialAccount).where(SocialAccount.user_id == user_id)
    ).all()
    results: list[SyncResult] = []
    for account in accounts:
        results.append(
            await sync_account(
                db, account, days=days, trigger=trigger, force=force
            )
        )
    return results


async def sync_all(db: Session) -> list[SyncResult]:
    user_ids = db.scalars(select(SocialAccount.user_id).distinct()).all()
    results: list[SyncResult] = []
    for user_id in user_ids:
        if not allowed("analytics", user_id):
            continue
        results.extend(await sync_user(db, user_id, trigger="scheduled"))
    return results


# ---------------------------------------------------------------------------
# Aggregation
# ---------------------------------------------------------------------------
def overview(db: Session, user_id: int, *, days: int = 30, top: int = 5) -> dict:
    days = max(1, min(days, 365))
    cutoff = utcnow().date() - timedelta(days=days - 1)
    previous_cutoff = cutoff - timedelta(days=days)
    accounts = db.scalars(
        select(SocialAccount)
        .where(SocialAccount.user_id == user_id)
        .order_by(SocialAccount.id)
    ).all()

    account_summaries = []
    total_metrics: dict[str, float | int] = {}
    audiences: dict[str, dict[str, float | int]] = {}
    platform_unavailable: list[dict] = []
    previous_metrics: dict[str, float | int] = {}

    for account in accounts:
        rows = db.scalars(
            select(AnalyticsAccountDaily)
            .where(
                AnalyticsAccountDaily.user_id == user_id,
                AnalyticsAccountDaily.social_account_id == account.id,
                AnalyticsAccountDaily.day >= cutoff,
            )
            .order_by(AnalyticsAccountDaily.day)
        ).all()
        prior_rows = db.scalars(
            select(AnalyticsAccountDaily)
            .where(
                AnalyticsAccountDaily.user_id == user_id,
                AnalyticsAccountDaily.social_account_id == account.id,
                AnalyticsAccountDaily.day >= previous_cutoff,
                AnalyticsAccountDaily.day < cutoff,
            )
        ).all()
        for prior in prior_rows:
            for key, value in (prior.metrics or {}).items():
                if key in ADDITIVE_METRICS:
                    previous_metrics[key] = previous_metrics.get(key, 0) + value

        totals: dict[str, float | int] = {}
        latest: dict[str, float | int] = {}
        unavailable: list[dict] = []
        source = "unavailable"
        for row in rows:
            if row.metrics:
                source = row.source
            for key, value in (row.metrics or {}).items():
                if key in ADDITIVE_METRICS:
                    totals[key] = totals.get(key, 0) + value
                if key in GAUGE_METRICS or key not in ADDITIVE_METRICS:
                    latest[key] = value
            for item in row.unavailable_metrics or []:
                if item not in unavailable:
                    unavailable.append(item)

        for key, value in totals.items():
            total_metrics[key] = total_metrics.get(key, 0) + value
        if latest:
            audiences[account.platform] = latest

        last_run = db.scalar(
            select(AnalyticsSyncRun)
            .where(AnalyticsSyncRun.social_account_id == account.id)
            .order_by(AnalyticsSyncRun.started_at.desc())
            .limit(1)
        )
        if not rows and last_run is not None and last_run.error:
            reason = last_run.error
            if not any(u.get("metric") == account.platform for u in platform_unavailable):
                platform_unavailable.append(
                    {"metric": f"{account.platform}_analytics", "reason": reason}
                )

        account_summaries.append(
            {
                "social_account_id": account.id,
                "platform": account.platform,
                "username": account.username,
                "display_name": account.display_name,
                "profile_picture": account.profile_picture,
                "totals": totals,
                "latest": latest,
                "unavailable": unavailable,
                "source": source,
                "last_synced_at": account.last_synced_at,
                "last_error": last_run.error if last_run else None,
                "daily": [
                    {
                        "day": row.day,
                        "metrics": row.metrics or {},
                        "unavailable": row.unavailable_metrics or [],
                    }
                    for row in rows
                    if row.metrics
                ],
            }
        )

    period_start = datetime.combine(cutoff, datetime.min.time())
    top_rows = db.scalars(
        select(AnalyticsPostMetric)
        .where(AnalyticsPostMetric.user_id == user_id, AnalyticsPostMetric.captured_at >= period_start)
        .order_by(AnalyticsPostMetric.captured_at.desc())
    ).all()
    ranked = []
    for metric in top_rows:
        score = _engagement_score(metric.metrics or {})
        ranked.append(
            {
                "post_id": metric.post_id,
                "platform": metric.platform,
                "content_excerpt": "",
                "metrics": metric.metrics or {},
                "unavailable": metric.unavailable_metrics or [],
                "captured_at": metric.captured_at,
                "_score": score,
            }
        )
    post_ids = [r["post_id"] for r in ranked]
    content_by_id = {}
    if post_ids:
        posts = db.scalars(select(Post).where(Post.id.in_(post_ids))).all()
        content_by_id = {p.id: p.content for p in posts}
    ranked.sort(key=lambda r: (r["_score"], r["captured_at"]), reverse=True)
    def _post_payload(item: dict) -> dict:
        payload = dict(item)
        content = content_by_id.get(payload["post_id"], "")
        payload["content_excerpt"] = content[:140]
        payload.pop("_score", None)
        return payload

    top_posts = []
    for item in ranked[: max(1, top)]:
        content = content_by_id.get(item["post_id"], "")
        item["content_excerpt"] = (content[:140] + "…") if len(content) > 140 else content
        item.pop("_score", None)
        top_posts.append(item)
    low_posts = [_post_payload(item) for item in list(reversed(ranked))[: max(1, top)]]
    changes = {}
    for key, current in total_metrics.items():
        previous = previous_metrics.get(key)
        percent = ((current - previous) / previous * 100) if previous else None
        changes[key] = {"current": current, "previous": previous, "change_percent": percent}

    last_synced = max(
        (a.last_synced_at for a in accounts if a.last_synced_at), default=None
    )
    return {
        "days": days,
        "accounts": account_summaries,
        "totals": total_metrics,
        "audiences": audiences,
        "top_posts": top_posts,
        "low_posts": low_posts,
        "changes": changes,
        "last_synced_at": last_synced,
        "unavailable": platform_unavailable,
    }


def _engagement_score(metrics: dict) -> float:
    total = 0.0
    for key in ("likes", "like_count", "comments", "comments_count", "shares", "saves", "replies", "reposts", "quotes", "retweet_count", "reply_count", "quote_count", "pin_clicks"):
        value = metrics.get(key)
        if isinstance(value, (int, float)):
            total += float(value)
    return total


def status(db: Session, user_id: int) -> dict:
    accounts = db.scalars(
        select(SocialAccount).where(SocialAccount.user_id == user_id)
    ).all()
    account_ids = [a.id for a in accounts]
    rows = []
    if account_ids:
        rows = db.scalars(
            select(AnalyticsSyncRun)
            .where(AnalyticsSyncRun.social_account_id.in_(account_ids))
            .order_by(AnalyticsSyncRun.started_at.desc())
            .limit(20)
        ).all()
    with_data = 0
    if account_ids:
        with_data = len(
            set(
                db.scalars(
                    select(AnalyticsAccountDaily.social_account_id)
                    .where(AnalyticsAccountDaily.social_account_id.in_(account_ids))
                    .distinct()
                ).all()
            )
        )
    last_synced = max((a.last_synced_at for a in accounts if a.last_synced_at), default=None)
    ttl = max(1, int(settings.analytics_sync_ttl_minutes))
    stale = last_synced is None or last_synced < utcnow() - timedelta(minutes=ttl)
    return {
        "connected_accounts": len(accounts),
        "accounts_with_data": with_data,
        "last_synced_at": last_synced,
        "stale": stale,
        "sync_interval_minutes": ttl,
        "runs": rows,
    }


# ---------------------------------------------------------------------------
# Background loop
# ---------------------------------------------------------------------------
async def analytics_loop(stop_event: asyncio.Event) -> None:
    """Sync every user's analytics on a slow cadence.

    Failures are logged and retried; they never stop publishing.
    """
    interval = max(300, int(settings.analytics_sync_poll_seconds))
    while not stop_event.is_set():
        try:
            db = SessionLocal()
            try:
                results = await sync_all(db)
                if results:
                    logger.info(
                        "Analytics sync: %d account(s), %d completed",
                        len(results),
                        sum(1 for r in results if r.status in {"completed", "partial"}),
                    )
            finally:
                db.close()
        except Exception:
            logger.exception("Analytics background sync failed; will retry")
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval)
        except asyncio.TimeoutError:
            continue
