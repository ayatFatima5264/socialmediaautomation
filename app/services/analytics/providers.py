"""Per-platform analytics fetchers.

Each fetcher calls the platform's own insights API with the account's stored
OAuth token and returns only what came back. There is no synthetic data here:
when a platform refuses a metric (missing permission, retired metric, no
analytics endpoint for the granted scopes) the metric is reported as
unavailable with the platform's reason.

The fetchers never raise for a partial failure. A total failure is returned as
`AnalyticsFetch(error=...)` so one dead integration cannot stop the rest of a
user's dashboard from syncing.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any

import httpx

from app.config import settings
from app.models.social_account import SocialAccount
from app.services.social import pinterest_api

logger = logging.getLogger(__name__)

#: Requested metrics per platform. Used to describe what was asked for when the
#: platform returns nothing, so "unavailable" is specific rather than generic.
REQUESTED_METRICS: dict[str, list[str]] = {
    "facebook": [
        "page_media_view",
        "page_total_media_view_unique",
        "page_post_engagements",
        "page_daily_follows_unique",
        "page_follows",
        "likes",
        "comments",
        "shares",
    ],
    "instagram": [
        "views",
        "reach",
        "followers_count",
        "media_count",
        "likes",
        "comments",
    ],
    "threads": [
        "views",
        "likes",
        "replies",
        "reposts",
        "quotes",
        "followers_count",
    ],
    "linkedin": ["impressions", "reactions", "comments", "shares", "followers_count"],
    "twitter": [
        "impressions",
        "like_count",
        "reply_count",
        "retweet_count",
        "quote_count",
        "bookmark_count",
        "followers_count",
    ],
    "pinterest": [
        "impressions",
        "saves",
        "pin_clicks",
        "outbound_clicks",
        "followers_count",
    ],
}

#: Metrics that can be summed over a window. Gauge metrics (followers) must not
#: be summed, or a 30-day total would read as 30x the audience.
ADDITIVE_METRICS: set[str] = {
    "page_media_view",
    "page_post_engagements",
    "page_daily_follows_unique",
    "impressions",
    "profile_views",
    "views",
    "engagements",
    "likes",
    "comments",
    "shares",
    "shares_count",
    "saves",
    "pin_clicks",
    "outbound_clicks",
    "clicks",
    "reactions",
    "replies",
    "reposts",
    "quotes",
    "retweets",
    "like_count",
    "reply_count",
    "retweet_count",
    "quote_count",
    "bookmark_count",
}

#: Metrics that are a snapshot at one moment, not a count over the window.
# Daily reach/unique-viewer metrics are kept as latest readings: adding daily
# unique values would count the same audience member again on each day.
GAUGE_METRICS: set[str] = {
    "reach",
    "followers_count",
    "fan_count",
    "page_fans",
    "page_follows",
    "page_total_media_view_unique",
    "media_count",
    "tweet_count",
    "following_count",
    "listed_count",
    "monthly_views",
}

_TIMEOUT = 20.0


@dataclass
class Unavailable:
    metric: str
    reason: str

    def as_dict(self) -> dict[str, str]:
        return {"metric": self.metric, "reason": self.reason}


@dataclass
class DailyMetrics:
    day: date
    metrics: dict[str, float | int] = field(default_factory=dict)
    unavailable: list[Unavailable] = field(default_factory=list)


@dataclass
class PostMetrics:
    external_id: str
    metrics: dict[str, float | int] = field(default_factory=dict)
    unavailable: list[Unavailable] = field(default_factory=list)


@dataclass
class AnalyticsFetch:
    platform: str
    daily: list[DailyMetrics] = field(default_factory=list)
    posts: list[PostMetrics] = field(default_factory=list)
    unavailable: list[Unavailable] = field(default_factory=list)
    error: str | None = None
    #: "platform_api" when at least one real metric was returned.
    source: str = "unavailable"

    @property
    def has_metrics(self) -> bool:
        return any(point.metrics for point in self.daily) or any(
            post.metrics for post in self.posts
        )


def _today() -> date:
    return datetime.now(timezone.utc).date()


def _day_bounds(days: int) -> tuple[date, date, int, int]:
    until = _today()
    since = until - timedelta(days=max(1, days) - 1)
    start = datetime.combine(since, datetime.min.time(), tzinfo=timezone.utc)
    end = datetime.combine(until + timedelta(days=1), datetime.min.time(), tzinfo=timezone.utc)
    return since, until, int(start.timestamp()), int(end.timestamp())


def _day_from_iso(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).date()
    except ValueError:
        return None


async def _get_json(
    client: httpx.AsyncClient, url: str, *, params: dict, headers: dict | None = None
) -> tuple[dict | None, str | None]:
    """GET JSON, returning `(data, error)` and never raising for HTTP faults."""
    try:
        resp = await client.get(url, params=params, headers=headers)
    except httpx.HTTPError as exc:
        return None, f"request failed: {exc}"
    try:
        data = resp.json()
    except ValueError:
        data = None
    if resp.status_code >= 400:
        return None, _error_message(data, resp.status_code)
    return (data if isinstance(data, dict) else None), None


def _error_message(data: Any, status: int) -> str:
    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict):
            msg = err.get("message") or err.get("error_user_msg")
            code = err.get("code")
            if msg:
                return f"{msg} (code {code})" if code is not None else str(msg)
        if isinstance(err, str) and err:
            return err
        for key in ("message", "error_description", "detail", "error_message"):
            value = data.get(key)
            if value:
                return str(value)
    return f"HTTP {status}"


def _num(value: Any) -> float | int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value
    return None


def _merge_daily_metric(
    by_day: dict[date, dict[str, float | int]], day: date, metric: str, value: Any
) -> None:
    number = _num(value)
    if number is None:
        return
    by_day.setdefault(day, {})[metric] = number


def _parse_insights_series(data: dict, *, default_day: date) -> dict[date, dict[str, float | int]]:
    by_day: dict[date, dict[str, float | int]] = {}
    for series in data.get("data") or []:
        name = series.get("name")
        if not name:
            continue
        values = series.get("values")
        if isinstance(values, list) and values:
            for value in values:
                if not isinstance(value, dict):
                    continue
                day = _day_from_iso(value.get("end_time")) or default_day
                _merge_daily_metric(by_day, day, name, value.get("value"))
            continue
        total_value = series.get("total_value")
        if isinstance(total_value, dict):
            # Some metrics (e.g. IG views) return a total over the window rather
            # than a daily time series. Keep the real total as the latest reading.
            _merge_daily_metric(by_day, default_day, name, total_value.get("value"))
    return by_day


def _graph_base() -> str:
    return f"https://graph.facebook.com/{settings.meta_graph_version}"


# ---------------------------------------------------------------------------
# Facebook
# ---------------------------------------------------------------------------
async def fetch_facebook(account: SocialAccount, days: int) -> AnalyticsFetch:
    unavailable: list[Unavailable] = []
    result = AnalyticsFetch(platform="facebook", unavailable=unavailable)
    _since, _until, since_ts, until_ts = _day_bounds(days)
    token = account.access_token
    base = _graph_base()

    async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
        page_id = account.page_id or account.account_id
        page_token = token
        try:
            pages, err = await _get_json(
                client,
                f"{base}/me/accounts",
                params={"fields": "id,name,access_token", "access_token": token, "limit": 100},
            )
            if pages and pages.get("data"):
                page = _pick_page(pages.get("data") or [], page_id)
                if page:
                    page_id = str(page.get("id") or page_id)
                    page_token = page.get("access_token") or token
            elif err:
                unavailable.append(Unavailable("page", f"could not resolve a Page: {err}"))
        except Exception as exc:  # noqa: BLE001 - reported, never swallowed silently
            logger.warning("facebook analytics page lookup failed: %s", exc)

        # Account gauge metrics. followers_count is the current field; fan_count
        # is kept as a fallback for older Pages/tokens.
        profile, err = await _get_json(
            client,
            f"{base}/{page_id}",
            params={"fields": "followers_count,fan_count,name", "access_token": page_token},
        )
        if profile:
            latest = DailyMetrics(day=_today())
            followers = _num(profile.get("followers_count"))
            fans = _num(profile.get("fan_count"))
            if followers is not None:
                latest.metrics["page_follows"] = followers
            elif fans is not None:
                latest.metrics["page_follows"] = fans
            if latest.metrics:
                result.daily.append(latest)
        elif err:
            unavailable.append(Unavailable("page_follows", err))

        # Daily Page insights. Request metrics independently so one invalid or
        # unauthorized metric does not fail the whole card.
        by_day: dict[date, dict[str, float | int]] = {}
        insight_metrics = (
            "page_media_view",
            "page_post_engagements",
            "page_daily_follows_unique",
            "page_total_media_view_unique",
        )
        for metric in insight_metrics:
            insights, err = await _get_json(
                client,
                f"{base}/{page_id}/insights",
                params={
                    "metric": metric,
                    "period": "day",
                    "since": since_ts,
                    "until": until_ts,
                    "access_token": page_token,
                },
            )
            if insights:
                for day, metrics in _parse_insights_series(insights, default_day=_today()).items():
                    by_day.setdefault(day, {}).update(metrics)
            elif err:
                unavailable.append(Unavailable(metric, err))

        for day, metrics in sorted(by_day.items()):
            result.daily.append(DailyMetrics(day=day, metrics=metrics))

        # Per-post metrics for posts published from this app.
        posts, err = await _get_json(
            client,
            f"{base}/{page_id}/posts",
            params={
                "fields": "id,created_time,message,permalink_url,"
                "shares,likes.summary(true),comments.summary(true)",
                "limit": 50,
                "access_token": page_token,
            },
        )
        if posts:
            for item in posts.get("data") or []:
                external_id = str(item.get("id") or "")
                if not external_id:
                    continue
                metrics: dict[str, float | int] = {}
                likes = _num((item.get("likes") or {}).get("summary", {}).get("total_count"))
                comments = _num(
                    (item.get("comments") or {}).get("summary", {}).get("total_count")
                )
                shares = _num((item.get("shares") or {}).get("count"))
                if likes is not None:
                    metrics["likes"] = likes
                if comments is not None:
                    metrics["comments"] = comments
                if shares is not None:
                    metrics["shares"] = shares
                result.posts.append(PostMetrics(external_id=external_id, metrics=metrics))
        elif err:
            unavailable.append(Unavailable("post_metrics", err))

    if result.has_metrics:
        result.source = "platform_api"
    if not result.has_metrics and not result.error:
        result.error = "; ".join(f"{u.metric}: {u.reason}" for u in unavailable) or None
    _dedupe_unavailable(result)
    return result


def _pick_page(pages: list[dict], preferred_id: str | None) -> dict | None:
    if not pages:
        return None
    preferred = str(preferred_id) if preferred_id else None
    for page in pages:
        if preferred and str(page.get("id") or "") == preferred:
            return page
    return pages[0]


# ---------------------------------------------------------------------------
# Instagram
# ---------------------------------------------------------------------------
async def fetch_instagram(account: SocialAccount, days: int) -> AnalyticsFetch:
    unavailable: list[Unavailable] = []
    result = AnalyticsFetch(platform="instagram", unavailable=unavailable)
    _since, _until, since_ts, until_ts = _day_bounds(days)
    token = account.access_token
    ig_id = account.account_id
    base = _graph_base()

    async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
        profile, err = await _get_json(
            client,
            f"{base}/{ig_id}",
            params={
                "fields": "followers_count,media_count,username",
                "access_token": token,
            },
        )
        if profile:
            latest = DailyMetrics(day=_today())
            for key in ("followers_count", "media_count"):
                value = _num(profile.get(key))
                if value is not None:
                    latest.metrics[key] = value
            if latest.metrics:
                result.daily.append(latest)
        elif err:
            unavailable.append(Unavailable("followers_count", err))

        # Account insights. `impressions` was deprecated for IG account insights
        # (v22+ / 2025-04-21). Prefer `views` and only fall back to legacy
        # impressions when `views` is not available on this Graph version.
        by_day: dict[date, dict[str, float | int]] = {}
        for metric in ("views", "reach"):
            params = {
                "metric": metric,
                "period": "day",
                "since": since_ts,
                "until": until_ts,
                "access_token": token,
            }
            if metric == "views":
                # Views uses total_value on account insights; metric_type is
                # ignored by endpoints that do not support it, but we retry
                # without it below for compatibility.
                insights, err = await _get_json(
                    client,
                    f"{base}/{ig_id}/insights",
                    params={**params, "metric_type": "total_value"},
                )
                if err and "metric_type" in err.lower():
                    insights, err = await _get_json(client, f"{base}/{ig_id}/insights", params=params)
            else:
                insights, err = await _get_json(client, f"{base}/{ig_id}/insights", params=params)
            if insights:
                for day, metrics in _parse_insights_series(insights, default_day=_today()).items():
                    by_day.setdefault(day, {}).update(metrics)
            elif err:
                unavailable.append(Unavailable(metric, err))

        # Legacy fallback only when the modern view metric is unavailable.
        if not any("views" in metrics for metrics in by_day.values()):
            insights, err = await _get_json(
                client,
                f"{base}/{ig_id}/insights",
                params={
                    "metric": "impressions",
                    "period": "day",
                    "since": since_ts,
                    "until": until_ts,
                    "access_token": token,
                },
            )
            if insights:
                for day, metrics in _parse_insights_series(insights, default_day=_today()).items():
                    by_day.setdefault(day, {}).update(metrics)
                result.unavailable[:] = [u for u in result.unavailable if u.metric != "views"]
            elif err and any(u.metric == "views" for u in result.unavailable):
                result.unavailable.append(Unavailable("impressions", err))

        for day, metrics in sorted(by_day.items()):
            result.daily.append(DailyMetrics(day=day, metrics=metrics))

        media, err = await _get_json(
            client,
            f"{base}/{ig_id}/media",
            params={
                "fields": "id,caption,permalink,timestamp,like_count,comments_count",
                "limit": 50,
                "access_token": token,
            },
        )
        if media:
            for item in media.get("data") or []:
                external_id = str(item.get("id") or "")
                if not external_id:
                    continue
                metrics: dict[str, float | int] = {}
                likes = _num(item.get("like_count"))
                comments = _num(item.get("comments_count"))
                if likes is not None:
                    metrics["likes"] = likes
                if comments is not None:
                    metrics["comments"] = comments
                result.posts.append(PostMetrics(external_id=external_id, metrics=metrics))
        elif err:
            unavailable.append(Unavailable("post_metrics", err))

    if result.has_metrics:
        result.source = "platform_api"
    if not result.has_metrics and not result.error:
        result.error = "; ".join(f"{u.metric}: {u.reason}" for u in unavailable) or None
    _dedupe_unavailable(result)
    return result


# ---------------------------------------------------------------------------
# Threads
# ---------------------------------------------------------------------------
async def fetch_threads(account: SocialAccount, days: int) -> AnalyticsFetch:
    """Threads insights need `threads_manage_insights`, which this app does not
    request. Report that explicitly instead of guessing numbers."""
    result = AnalyticsFetch(platform="threads")
    result.unavailable.append(
        Unavailable(
            "threads_insights",
            "Threads insights require the threads_manage_insights scope, which "
            "this connection was not granted. Reconnect after the scope is added "
            "to read views, likes, replies and reposts.",
        )
    )
    result.error = result.unavailable[0].reason
    return result


# ---------------------------------------------------------------------------
# LinkedIn
# ---------------------------------------------------------------------------
async def fetch_linkedin(account: SocialAccount, days: int) -> AnalyticsFetch:
    """LinkedIn analytics by destination.

    Personal profile: member-level analytics are not available via current member scopes.
    Company Page: requires organization scopes/app access; this implementation reports
    unavailable with exact reason when org analytics endpoints are not accessible.
    """
    result = AnalyticsFetch(platform="linkedin")
    is_org = str(account.account_id or "").startswith("org:")
    if not is_org:
        reason = (
            "LinkedIn personal profile analytics are not available with the current LinkedIn member scopes. "
            "Connect a Company Page destination for organization analytics (requires approved LinkedIn organization access/scopes)."
        )
        result.unavailable.append(Unavailable("linkedin_personal_analytics", reason))
        result.error = reason
        return result

    granted = set((account.scopes or "").split())
    missing = [s for s in ("r_organization_social",) if s not in granted]
    if missing:
        reason = (
            "LinkedIn Company Page analytics unavailable: missing required scope(s): "
            + ", ".join(missing)
            + ". Reconnect LinkedIn Company Page after granting organization scopes."
        )
        result.unavailable.append(Unavailable("linkedin_org_analytics", reason))
        result.error = reason
        return result

    # Org analytics endpoint availability depends on LinkedIn product access.
    # Do not fake metrics; return explicit unavailable reason when not accessible.
    reason = (
        "LinkedIn Company Page analytics endpoint is not enabled in this build yet for the available LinkedIn product access. "
        "Destination is connected; posting can be verified separately. "
        "If LinkedIn provides organization analytics access for this app, implement the specific organization statistics endpoints next."
    )
    result.unavailable.append(Unavailable("linkedin_org_analytics", reason))
    result.error = reason
    return result


# ---------------------------------------------------------------------------
# X (Twitter)
# ---------------------------------------------------------------------------
async def fetch_twitter(account: SocialAccount, days: int) -> AnalyticsFetch:
    unavailable: list[Unavailable] = []
    result = AnalyticsFetch(platform="twitter", unavailable=unavailable)
    token = account.access_token
    base = "https://api.x.com/2"
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}

    async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
        try:
            resp = await client.get(
                f"{base}/users/me",
                params={"user.fields": "public_metrics,username"},
                headers=headers,
            )
            data = resp.json() if resp.content else {}
        except (httpx.HTTPError, ValueError) as exc:
            data, resp = None, None
            unavailable.append(Unavailable("followers_count", f"request failed: {exc}"))
        if resp is not None and resp.status_code < 400 and isinstance(data, dict):
            metrics = ((data.get("data") or {}).get("public_metrics")) or {}
            latest = DailyMetrics(day=_today())
            for key in ("followers_count", "following_count", "tweet_count", "listed_count"):
                value = _num(metrics.get(key))
                if value is not None:
                    latest.metrics[key] = value
            if latest.metrics:
                result.daily.append(latest)
        elif resp is not None and resp.status_code >= 400:
            unavailable.append(Unavailable("followers_count", _error_message(data, resp.status_code)))

        # X exposes no account-level daily impressions; per-post public metrics
        # are the real numbers it does return.
        unavailable.append(
            Unavailable(
                "impressions",
                "X does not expose account-level daily impressions through the "
                "v2 API. Per-post public metrics are reported instead.",
            )
        )

    if result.has_metrics:
        result.source = "platform_api"
    _dedupe_unavailable(result)
    return result


async def fetch_twitter_posts(
    account: SocialAccount, external_ids: list[str]
) -> list[PostMetrics]:
    """Public metrics for specific tweets. Called by the sync service with the
    external ids of this user's published posts."""
    ids = [i for i in external_ids if i][:100]
    if not ids:
        return []
    headers = {
        "Authorization": f"Bearer {account.access_token}",
        "Accept": "application/json",
    }
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            resp = await client.get(
                "https://api.x.com/2/tweets",
                params={
                    "ids": ",".join(ids),
                    "tweet.fields": "public_metrics,created_at",
                },
                headers=headers,
            )
        data = resp.json() if resp.content else {}
    except (httpx.HTTPError, ValueError):
        return []
    if resp.status_code >= 400 or not isinstance(data, dict):
        return []
    out: list[PostMetrics] = []
    for tweet in data.get("data") or []:
        tweet_id = str(tweet.get("id") or "")
        metrics = tweet.get("public_metrics") or {}
        values = {
            key: number
            for key in (
                "impression_count",
                "like_count",
                "reply_count",
                "retweet_count",
                "quote_count",
                "bookmark_count",
            )
            if (number := _num(metrics.get(key))) is not None
        }
        # Normalise X's impression key to the shared name.
        if "impression_count" in values:
            values["impressions"] = values.pop("impression_count")
        if tweet_id:
            out.append(PostMetrics(external_id=tweet_id, metrics=values))
    return out


# ---------------------------------------------------------------------------
# Pinterest
# ---------------------------------------------------------------------------
async def fetch_pinterest(account: SocialAccount, days: int) -> AnalyticsFetch:
    unavailable: list[Unavailable] = []
    result = AnalyticsFetch(platform="pinterest", unavailable=unavailable)
    token = account.access_token
    since, until, _since_ts, _until_ts = _day_bounds(days)

    async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
        try:
            resp = await client.get(
                f"{pinterest_api.api_base()}/user_account",
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            )
            data = resp.json() if resp.content else {}
        except (httpx.HTTPError, ValueError) as exc:
            data, resp = None, None
            unavailable.append(Unavailable("followers_count", f"request failed: {exc}"))
        if resp is not None and resp.status_code < 400 and isinstance(data, dict):
            latest = DailyMetrics(day=_today())
            for key in ("follower_count", "following_count", "monthly_views"):
                value = _num(data.get(key))
                if value is not None:
                    name = "followers_count" if key == "follower_count" else key
                    latest.metrics[name] = value
            if latest.metrics:
                result.daily.append(latest)
        elif resp is not None and resp.status_code >= 400:
            unavailable.append(Unavailable("followers_count", _error_message(data, resp.status_code)))

    if result.has_metrics:
        result.source = "platform_api"
    _dedupe_unavailable(result)
    return result


async def fetch_pinterest_pins(
    account: SocialAccount, external_ids: list[str], days: int
) -> list[PostMetrics]:
    """Per-Pin analytics for specific Pins. Pinterest v5 exposes analytics per
    Pin; returned values are real `summary_metrics` entries."""
    ids = [i for i in external_ids if i][:50]
    if not ids:
        return []
    since, until, _a, _b = _day_bounds(days)
    out: list[PostMetrics] = []
    async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
        for pin_id in ids:
            try:
                resp = await client.get(
                    f"{pinterest_api.api_base()}/pins/{pin_id}/analytics",
                    params={
                        "start_date": since.isoformat(),
                        "end_date": until.isoformat(),
                        "metric_types": "IMPRESSION,SAVE,PIN_CLICK,OUTBOUND_CLICK",
                        "app_types": "ALL",
                    },
                    headers={
                        "Authorization": f"Bearer {account.access_token}",
                        "Accept": "application/json",
                    },
                )
                data = resp.json() if resp.content else {}
            except (httpx.HTTPError, ValueError):
                continue
            if resp.status_code >= 400 or not isinstance(data, dict):
                continue
            summary = (data.get("all") or {}).get("summary_metrics") or []
            values: dict[str, float | int] = {}
            for item in summary:
                metric_type = str(item.get("metric_type") or "").upper()
                value = _num(item.get("value"))
                if value is None or item.get("data_status") not in (None, "READY"):
                    continue
                name = {
                    "IMPRESSION": "impressions",
                    "SAVE": "saves",
                    "PIN_CLICK": "pin_clicks",
                    "OUTBOUND_CLICK": "outbound_clicks",
                }.get(metric_type, metric_type.lower())
                values[name] = value
            if values:
                out.append(PostMetrics(external_id=pin_id, metrics=values))
    return out


def _dedupe_unavailable(result: AnalyticsFetch) -> None:
    seen: set[tuple[str, str]] = set()
    unique: list[Unavailable] = []
    for item in result.unavailable:
        key = (item.metric, item.reason)
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)
    result.unavailable = unique
