"""Analytics API: real data stored as returned, unavailable metrics named.

No test reaches a platform; each fetcher is replaced with one that mimics a
specific platform response shape.
"""
from __future__ import annotations

from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.models  # noqa: F401
from app.database import Base, get_db
from app.main import app
from app.models.analytics import AnalyticsAccountDaily
from app.models.post import Post
from app.models.social_account import SocialAccount
from app.models.user import User
from app.services.analytics import service as analytics_service
from app.services.analytics.providers import (
    AnalyticsFetch,
    DailyMetrics,
    PostMetrics,
    Unavailable,
)

PASSWORD = "correct-horse-battery"


@pytest.fixture()
def analytics_session_factory(tmp_path):
    engine = create_engine(
        f"sqlite:///{(tmp_path / 'analytics.db').as_posix()}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    yield factory
    engine.dispose()


@pytest.fixture()
def analytics_client(analytics_session_factory):
    factory = analytics_session_factory

    def override_get_db():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.fixture()
def analytics_headers(analytics_client):
    analytics_client.post(
        "/auth/register",
        json={"email": "analytics@example.com", "password": PASSWORD, "full_name": "Analytics"},
    )
    token = analytics_client.post(
        "/auth/login",
        data={"username": "analytics@example.com", "password": PASSWORD},
    ).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _user(db) -> User:
    return db.query(User).filter(User.email == "analytics@example.com").one()


def _account(db, user, **overrides) -> SocialAccount:
    values = dict(
        user_id=user.id,
        platform="instagram",
        access_token="test-token",
        account_id="ig-1",
        username="brand",
    )
    values.update(overrides)
    account = SocialAccount(**values)
    db.add(account)
    db.commit()
    db.refresh(account)
    return account


def _fake_instagram(*, impressions=100, followers=1200, post_likes=7):
    async def fetch(account, days):
        today = date.today()
        return AnalyticsFetch(
            platform="instagram",
            daily=[
                DailyMetrics(
                    day=today - timedelta(days=1),
                    metrics={"impressions": impressions, "reach": impressions - 10, "followers_count": followers},
                ),
                DailyMetrics(
                    day=today,
                    metrics={"impressions": impressions + 50, "reach": impressions + 40, "followers_count": followers + 10},
                ),
            ],
            posts=[
                PostMetrics(external_id="ig-media-1", metrics={"likes": post_likes, "comments": 2})
            ],
            unavailable=[Unavailable("profile_views", "not returned by this Graph version")],
            source="platform_api",
        )

    return fetch


def test_analytics_requires_auth(analytics_client):
    assert analytics_client.get("/api/analytics/overview").status_code == 401


def test_overview_is_empty_and_honest_before_sync(analytics_client, analytics_headers):
    response = analytics_client.get("/api/analytics/overview", headers=analytics_headers)
    assert response.status_code == 200
    body = response.json()
    assert body["accounts"] == []
    assert body["totals"] == {}
    assert body["unavailable"] == []


def test_sync_stores_returned_metrics_and_reports_unavailable(
    analytics_client, analytics_headers, analytics_session_factory, monkeypatch
):
    db = analytics_session_factory()
    user = _user(db)
    _account(db, user)
    db.close()

    monkeypatch.setitem(analytics_service.FETCHERS, "instagram", _fake_instagram())

    response = analytics_client.post(
        "/api/analytics/sync", headers=analytics_headers, params={"force": True}
    )
    assert response.status_code == 200, response.text
    result = response.json()["synced"][0]
    assert result["status"] == "partial"
    # Two daily rows. The fake post metric has no matching published post in
    # this test, so it is deliberately not stored.
    assert result["metrics_count"] == 2

    overview = analytics_client.get(
        "/api/analytics/overview", headers=analytics_headers, params={"days": 30}
    ).json()

    account = overview["accounts"][0]
    # Impressions are additive; followers is a gauge and must not be summed.
    assert account["totals"]["impressions"] == 250
    # Daily unique reach is not additive across days; present the last real
    # reading while retaining the underlying daily values for the trend chart.
    assert "reach" not in account["totals"]
    assert account["latest"]["reach"] == 140
    assert "followers_count" not in account["totals"]
    assert account["latest"]["followers_count"] == 1210
    assert overview["totals"]["impressions"] == 250
    assert overview["audiences"]["instagram"]["followers_count"] == 1210
    assert any(u["metric"] == "profile_views" for u in account["unavailable"])


def test_post_metrics_map_to_published_posts(
    analytics_client, analytics_headers, analytics_session_factory, monkeypatch
):
    db = analytics_session_factory()
    user = _user(db)
    _account(db, user)
    db.add(
        Post(
            user_id=user.id,
            platform="instagram",
            content="A real published post",
            hashtags=[],
            status="published",
            external_id="ig-media-1",
        )
    )
    db.commit()
    db.close()

    monkeypatch.setitem(analytics_service.FETCHERS, "instagram", _fake_instagram(post_likes=42))
    analytics_client.post(
        "/api/analytics/sync", headers=analytics_headers, params={"force": True}
    )

    posts = analytics_client.get("/api/analytics/posts", headers=analytics_headers).json()
    assert len(posts) == 1
    assert posts[0]["post_id"] > 0
    assert posts[0]["metrics"]["likes"] == 42
    assert posts[0]["content_excerpt"] == "A real published post"


def test_recent_sync_is_skipped_unless_forced(
    analytics_client, analytics_headers, analytics_session_factory, monkeypatch
):
    db = analytics_session_factory()
    user = _user(db)
    _account(db, user)
    db.close()

    monkeypatch.setitem(analytics_service.FETCHERS, "instagram", _fake_instagram())
    first = analytics_client.post(
        "/api/analytics/sync", headers=analytics_headers, params={"force": True}
    ).json()["synced"][0]
    assert first["status"] == "partial"

    second = analytics_client.post(
        "/api/analytics/sync", headers=analytics_headers
    ).json()["synced"][0]
    assert second["status"] == "skipped"


def test_unavailable_platform_does_not_produce_fake_numbers(
    analytics_client, analytics_headers, analytics_session_factory, monkeypatch
):
    db = analytics_session_factory()
    user = _user(db)
    _account(db, user, platform="threads", account_id="th-1")
    db.close()

    response = analytics_client.post(
        "/api/analytics/sync", headers=analytics_headers, params={"force": True}
    )
    assert response.status_code == 200, response.text
    result = response.json()["synced"][0]
    assert result["status"] == "unavailable"
    assert result["metrics_count"] == 0
    assert result["unavailable"]

    overview = analytics_client.get(
        "/api/analytics/overview", headers=analytics_headers
    ).json()
    assert overview["accounts"][0]["totals"] == {}
    assert overview["accounts"][0]["source"] == "unavailable"
    assert overview["accounts"][0]["latest"] == {}

    db = analytics_session_factory()
    assert db.query(AnalyticsAccountDaily).count() == 0
    db.close()


def test_status_reports_staleness(analytics_client, analytics_headers):
    status = analytics_client.get(
        "/api/analytics/status", headers=analytics_headers
    ).json()
    assert status["connected_accounts"] == 0
    assert status["stale"] is True
    assert status["sync_interval_minutes"] >= 1
