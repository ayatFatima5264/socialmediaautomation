"""Focused provider tests for Facebook/Instagram analytics.

These mock httpx at the request layer so we exercise metric mapping, partial
failures, token/permission errors, and response parsing.
"""
from __future__ import annotations

import asyncio

import httpx

from app.models.social_account import SocialAccount
from app.services.analytics import providers


class FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def get(self, url, params=None, headers=None):
        self.calls.append({"url": url, "params": params or {}, "headers": headers or {}})
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        status_code, payload = item
        request = httpx.Request("GET", url)
        return httpx.Response(status_code, json=payload, request=request)


def _run(coro):
    return asyncio.run(coro)


def _account(**kwargs):
    defaults = dict(
        user_id=1,
        platform="instagram",
        access_token="tok",
        account_id="ig-1",
        username="brand",
        page_id="page-1",
        status="connected",
    )
    defaults.update(kwargs)
    return SocialAccount(**defaults)


def test_instagram_uses_views_not_impressions_and_handles_partial_failures(monkeypatch):
    responses = [
        (200, {"followers_count": 1200, "media_count": 33, "username": "brand"}),
        (200, {"data": [{"name": "views", "period": "day", "total_value": {"value": 456}}]}),
        (200, {"data": [{"name": "reach", "period": "day", "values": [{"end_time": "2026-04-10T07:00:00+0000", "value": 321}]}]}),
        (403, {"error": {"message": "Missing permission", "code": 10}}),
        (200, {"data": [{"id": "m1", "like_count": 7, "comments_count": 2}]}),
    ]
    fake = FakeClient(responses)
    monkeypatch.setattr(providers.httpx, "AsyncClient", lambda timeout: fake)

    result = _run(providers.fetch_instagram(_account(platform="instagram", account_id="ig-1"), 30))

    assert result.has_metrics is True
    assert result.source == "platform_api"
    assert any(m.metrics.get("followers_count") == 1200 for m in result.daily)
    assert any(m.metrics.get("views") == 456 for m in result.daily)
    assert any(m.metrics.get("reach") == 321 for m in result.daily)
    assert any(u.metric == "post_metrics" and "Missing permission" in u.reason for u in result.unavailable)
    assert not any(u.metric == "impressions" for u in result.unavailable)

    insight_calls = [c for c in fake.calls if c["url"].endswith("/ig-1/insights")]
    assert insight_calls[0]["params"]["metric"] == "views"
    assert insight_calls[0]["params"]["metric_type"] == "total_value"
    assert insight_calls[1]["params"]["metric"] == "reach"
    assert "impressions" not in {c["params"].get("metric") for c in insight_calls}


def test_instagram_falls_back_to_impressions_when_views_unavailable(monkeypatch):
    responses = [
        (200, {"followers_count": 10}),
        (400, {"error": {"message": "The metric views is not supported", "code": 100}}),
        (200, {"data": [{"name": "reach", "period": "day", "values": [{"end_time": "2026-04-10T07:00:00+0000", "value": 5}]}]}),
        (200, {"data": [{"name": "impressions", "period": "day", "values": [{"end_time": "2026-04-10T07:00:00+0000", "value": 9}]}]}),
        (200, {"data": []}),
    ]
    fake = FakeClient(responses)
    monkeypatch.setattr(providers.httpx, "AsyncClient", lambda timeout: fake)

    result = _run(providers.fetch_instagram(_account(platform="instagram", account_id="ig-1"), 7))

    assert any(m.metrics.get("impressions") == 9 for m in result.daily)
    assert any(m.metrics.get("reach") == 5 for m in result.daily)
    assert not any(u.metric == "views" for u in result.unavailable)


def test_instagram_invalid_token_reports_unavailable_without_fake_numbers(monkeypatch):
    responses = [
        (401, {"error": {"message": "Invalid OAuth access token", "code": 190}}),
        (401, {"error": {"message": "Invalid OAuth access token", "code": 190}}),
        (401, {"error": {"message": "Invalid OAuth access token", "code": 190}}),
        (401, {"error": {"message": "Invalid OAuth access token", "code": 190}}),
        (401, {"error": {"message": "Invalid OAuth access token", "code": 190}}),
    ]
    fake = FakeClient(responses)
    monkeypatch.setattr(providers.httpx, "AsyncClient", lambda timeout: fake)

    result = _run(providers.fetch_instagram(_account(platform="instagram", account_id="ig-1"), 30))

    assert result.has_metrics is False
    assert result.source == "unavailable"
    assert result.error
    assert any(u.metric == "followers_count" for u in result.unavailable)
    assert not any(m.metrics for m in result.daily)


def test_facebook_uses_supported_metrics_and_keeps_partial_results(monkeypatch):
    responses = [
        (200, {"data": [{"id": "page-1", "name": "Biz", "access_token": "page-tok"}]}),
        (200, {"followers_count": 88}),
        (200, {"data": [{"name": "page_media_view", "period": "day", "values": [{"end_time": "2026-04-10T07:00:00+0000", "value": 55}]}]}),
        (200, {"data": [{"name": "page_post_engagements", "period": "day", "values": [{"end_time": "2026-04-10T07:00:00+0000", "value": 12}]}]}),
        (403, {"error": {"message": "Missing permission", "code": 200}}),
        (200, {"data": [{"name": "page_total_media_view_unique", "period": "day", "values": [{"end_time": "2026-04-10T07:00:00+0000", "value": 21}]}]}),
        (200, {"data": [{"id": "page-1_1", "likes": {"summary": {"total_count": 3}}, "comments": {"summary": {"total_count": 1}}, "shares": {"count": 2}}]}),
    ]
    fake = FakeClient(responses)
    monkeypatch.setattr(providers.httpx, "AsyncClient", lambda timeout: fake)

    result = _run(providers.fetch_facebook(_account(platform="facebook", account_id="fb-1", page_id="page-1"), 30))

    assert result.has_metrics is True
    assert any(m.metrics.get("page_follows") == 88 for m in result.daily)
    assert any(m.metrics.get("page_media_view") == 55 for m in result.daily)
    assert any(m.metrics.get("page_post_engagements") == 12 for m in result.daily)
    assert any(m.metrics.get("page_total_media_view_unique") == 21 for m in result.daily)
    assert any(u.metric == "page_daily_follows_unique" for u in result.unavailable)
    assert result.posts[0].metrics == {"likes": 3, "comments": 1, "shares": 2}

    insight_calls = [c for c in fake.calls if "/insights" in c["url"]]
    requested = [c["params"]["metric"] for c in insight_calls]
    assert requested == [
        "page_media_view",
        "page_post_engagements",
        "page_daily_follows_unique",
        "page_total_media_view_unique",
    ]
    assert "page_impressions" not in requested
    assert "page_impressions_unique" not in requested
    assert all(c["params"]["access_token"] == "page-tok" for c in insight_calls)


def test_facebook_invalid_token_and_page_lookup_error_are_reported(monkeypatch):
    responses = [
        (401, {"error": {"message": "Invalid OAuth access token", "code": 190}}),
        (401, {"error": {"message": "Invalid OAuth access token", "code": 190}}),
        (401, {"error": {"message": "Invalid OAuth access token", "code": 190}}),
        (401, {"error": {"message": "Invalid OAuth access token", "code": 190}}),
        (401, {"error": {"message": "Invalid OAuth access token", "code": 190}}),
        (401, {"error": {"message": "Invalid OAuth access token", "code": 190}}),
        (401, {"error": {"message": "Invalid OAuth access token", "code": 190}}),
    ]
    fake = FakeClient(responses)
    monkeypatch.setattr(providers.httpx, "AsyncClient", lambda timeout: fake)

    result = _run(providers.fetch_facebook(_account(platform="facebook", account_id="fb-1", page_id="page-1"), 30))

    assert result.has_metrics is False
    assert result.error
    assert any(u.metric == "page" for u in result.unavailable)
    assert any("Invalid OAuth access token" in u.reason for u in result.unavailable)
