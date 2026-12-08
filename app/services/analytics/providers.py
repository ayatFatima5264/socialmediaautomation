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
        "page_impressions",
        "page_impressions_unique",
        "page_post_engagements",
        "page_fans",
        "likes",
        "comments",
        "shares",
    ],
    "instagram": [
        "impressions",
        "reach",
        "profile_views",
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
    "page_impressions",
    "page_impressions_unique",
    "page_post_engagements",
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
# Daily reach is also kept as a latest reading: adding daily unique reach would
# count the same audience member again on every day they saw a post.
GAUGE_METRICS: set[str] = {
    "followers_count",
    "fan_count",
    "page_fans",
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


def _graph_base() -> str:
    return f"https://graph.facebook.com/{settings.meta_graph_version}"


# ---------------------------------------------------------------------------
# Facebook
# ---------------------------------------------------------------------------
async def fetch_facebook(account: SocialAccount, days: int) -> AnalyticsFetch:
    unavailable: list[Unavailable] = []
    result = AnalyticsFetch(platform="facebook", unavailable=unavailable)
    since, until, since_ts, until_ts = _day_bounds(days)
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
                page = pages["data"][0]
                page_id = str(page.get("id") or page_id)
                page_token = page.get("access_token") or token
            elif err:
                unavailable.append(Unavailable("page", f"could not resolve a Page: {err}"))
        except Exception as exc:  # noqa: BLE001 - reported, never swallowed silently
            logger.warning("facebook analytics page lookup failed: %s", exc)

        # Account gauge metrics (fans / followers).
        profile, err = await _get_json(
            client,
            f"{base}/{page_id}",
            params={"fields": "fan_count,followers_count", "access_token": page_token},
        )
        if profile:
            latest = DailyMetrics(day=_today())
            for key in ("fan_count", "followers_count"):
                value = _num(profile.get(key))
                if value is not None:
                    latest.metrics["page_fans" if key == "fan_count" else key] = value
            if latest.metrics:
                result.daily.append(latest)
        elif err:
            unavailable.append(Unavailable("page_fans", err))

        # Daily Page insights.
        insights, err = await _get_json(
            client,
            f"{base}/{page_id}/insights",
            params={
                "metric": "page_impressions,page_impressions_unique,page_post_engagements",
                "period": "day",
                "since": since_ts,
                "until": until_ts,
                "access_token": page_token,
            },
        )
        if insights:
            by_day: dict[date, dict[str, float | int]] = {}
            for series in insights.get("data") or []:
                name = series.get("name")
                if not name:
                    continue
                for value in series.get("values") or []:
                    day = _day_from_iso(value.get("end_time"))
                    number = _num(value.get("value"))
                    if day is None or number is None:
                        continue
                    by_day.setdefault(day, {})[name] = number
            for day, metrics in sorted(by_day.items()):
                result.daily.append(DailyMetrics(day=day, metrics=metrics))
        elif err:
            unavailable.append(Unavailable("page_impressions", err))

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

        # Account insights. `impressions` was retired on newer Graph versions;
        # try it, then try the current `views` metric, so a version change
        # degrades to a partial result instead of an empty one.
        for metric_set in ("impressions,reach,profile_views", "views,reach"):
            insights, err = await _get_json(
                client,
                f"{base}/{ig_id}/insights",
                params={
                    "metric": metric_set,
                    "period": "day",
                    "since": since_ts,
                    "until": until_ts,
                    "access_token": token,
                },
            )
            if insights:
                by_day: dict[date, dict[str, float | int]] = {}
                for series in insights.get("data") or []:
                    name = series.get("name")
                    if not name:
                        continue
                    for value in series.get("values") or []:
                        day = _day_from_iso(value.get("end_time"))
                        number = _num(value.get("value"))
                        if day is None or number is None:
                            continue
                        by_day.setdefault(day, {})[name] = number
                for day, metrics in sorted(by_day.items()):
                    result.daily.append(DailyMetrics(day=day, metrics=metrics))
                break
            if err and metric_set.startswith("views"):
                unavailable.append(Unavailable("impressions", err))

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
    """Member analytics are not exposed by the granted scopes.

    The connected token carries OpenID + w_member_social only. LinkedIn's
    organization share statistics need `r_organization_social` and a company
    page; inventing a number here would be worse than saying so.
    """
    result = AnalyticsFetch(platform="linkedin")
    reason = (
        "LinkedIn analytics require an organization page and the "
        "r_organization_social scope. This connection has member posting "
        "permission only, so no analytics are available."
    )
    result.unavailable.append(Unavailable("linkedin_analytics", reason))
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
