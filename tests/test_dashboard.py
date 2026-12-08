"""Dashboard overview uses only the signed-in user's real records."""
from __future__ import annotations

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.models  # noqa: F401
from app.core.timeutils import utcnow
from app.database import Base, get_db
from app.main import app
from app.models.post import Post
from app.models.social_account import SocialAccount


@pytest.fixture()
def dashboard_client(tmp_path):
    engine = create_engine(
        f"sqlite:///{(tmp_path / 'dashboard.db').as_posix()}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    def override_get_db():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as client:
        client._dashboard_session_factory = factory
        yield client
    app.dependency_overrides.clear()
    engine.dispose()


def _register(client: TestClient, email: str) -> dict[str, str]:
    response = client.post(
        "/auth/register",
        json={"email": email, "password": "dashboard-test-pass", "full_name": email},
    )
    assert response.status_code in (200, 201), response.text
    token = client.post(
        "/auth/login",
        data={"username": email, "password": "dashboard-test-pass"},
    ).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def test_dashboard_returns_attention_and_schedule_for_current_user(dashboard_client):
    client = dashboard_client
    headers = _register(client, "dash-owner@example.com")
    other_headers = _register(client, "dash-other@example.com")
    factory = client._dashboard_session_factory
    db = factory()
    try:
        owner_id = int(client.get("/auth/me", headers=headers).json()["id"])
        other_id = int(client.get("/auth/me", headers=other_headers).json()["id"])
        db.add_all([
            SocialAccount(
                user_id=owner_id, platform="instagram", access_token="test-token",
                account_id="ig-owner", status="token_expired", username="owner",
            ),
            Post(user_id=owner_id, platform="instagram", content="Review this draft",
                 status="draft", approval_status="pending"),
            Post(user_id=owner_id, platform="instagram", content="Fix this failed post",
                 status="failed", error="Provider rejected the post"),
            Post(user_id=owner_id, platform="instagram", content="Upcoming post",
                 status="scheduled", scheduled_time=utcnow() + timedelta(days=2)),
            Post(user_id=other_id, platform="facebook", content="Private to another user",
                 status="failed", error="Should never leak"),
        ])
        db.commit()
    finally:
        db.close()

    response = client.get("/api/dashboard/overview", headers=headers)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["stats"]["failed"] == 1
    assert payload["stats"]["pending_approvals"] == 1
    assert [post["excerpt"] for post in payload["upcoming"]] == ["Upcoming post"]
    assert {post["excerpt"] for post in payload["attention_posts"]} == {
        "Review this draft", "Fix this failed post"
    }
    assert payload["accounts"][0]["status"] == "token_expired"
    assert any("needs attention" in item["text"] for item in payload["reminders"])
    assert all("Private to another user" not in post["excerpt"] for post in payload["attention_posts"])


def test_dashboard_requires_authentication(dashboard_client):
    response = dashboard_client.get("/api/dashboard/overview")
    assert response.status_code == 401
