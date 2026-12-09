from __future__ import annotations

import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

import app.models  # noqa: F401
from app.database import Base, get_db
from app.main import app
from app.models.post import Post
from app.models.user import User


@pytest.fixture()
def client():
    tmp = Path(tempfile.mkdtemp()) / "agent-schedule.db"
    engine = create_engine(f"sqlite:///{tmp}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    TestingSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    def override_get_db():
        db = TestingSession()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as c:
        c._testing_session = TestingSession  # type: ignore[attr-defined]
        yield c
    app.dependency_overrides.clear()
    engine.dispose()


def _auth(client, email="sched@example.com"):
    r = client.post("/auth/register", json={"email": email, "password": "correct-horse", "full_name": "Sched"})
    assert r.status_code in (200, 201), r.text
    token = client.post("/auth/login", data={"username": email, "password": "correct-horse"}).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _db(client):
    db = client._testing_session()  # type: ignore[attr-defined]
    try:
        yield db
    finally:
        db.close()


def _make_post(client, email="sched@example.com"):
    db = next(_db(client))
    u = db.scalars(select(User).where(User.email == email)).first()
    post = Post(user_id=u.id, platform="linkedin", content="Draft launch post", hashtags=[], status="draft")
    db.add(post); db.commit(); db.refresh(post)
    pid = post.id
    db.close()
    return pid


def _schedule_message(client, h, sid, post_id, when):
    return client.post(f"/api/agent/sessions/{sid}/messages", json={"content": f"Schedule post {post_id} for {when}"}, headers=h).json()


def test_schedule_accepts_utc_z(client):
    h = _auth(client)
    pid = _make_post(client)
    s = client.post("/api/agent/sessions", json={"module": "general"}, headers=h).json()
    res = _schedule_message(client, h, s["id"], pid, "2026-12-10T09:00:00Z")
    assert res["kind"] == "preview"
    assert res["action"]["tool_name"] == "schedule_post"
    assert res["action"]["status"] == "pending_confirmation"
    assert res["action"]["preview"]["requested_scheduled_time"].startswith("2026-12-10T09:00:00+00:00")


def test_schedule_accepts_explicit_offset(client):
    h = _auth(client, "offset@example.com")
    pid = _make_post(client, "offset@example.com")
    s = client.post("/api/agent/sessions", json={"module": "general"}, headers=h).json()
    res = _schedule_message(client, h, s["id"], pid, "2026-12-10T14:00:00+05:00")
    assert res["kind"] == "preview"
    assert res["action"]["status"] == "pending_confirmation"
    assert res["action"]["preview"]["requested_scheduled_time"] == "2026-12-10T14:00:00+05:00"


def test_schedule_rejects_naive_datetime_and_asks_for_timezone(client):
    h = _auth(client, "naive@example.com")
    pid = _make_post(client, "naive@example.com")
    s = client.post("/api/agent/sessions", json={"module": "general"}, headers=h).json()
    res = _schedule_message(client, h, s["id"], pid, "2026-12-10T09:00:00")
    # must not silently schedule/preview as wrong time; should fail closed with clarification
    assert res["action"]["status"] == "failed"
    msg = (res["message"]["content"] + " " + str(res["action"].get("error") or "")).lower()
    assert "timezone" in msg or "utc" in msg or "offset" in msg


def test_schedule_rejects_invalid_date(client):
    h = _auth(client, "bad@example.com")
    pid = _make_post(client, "bad@example.com")
    s = client.post("/api/agent/sessions", json={"module": "general"}, headers=h).json()
    res = _schedule_message(client, h, s["id"], pid, "2026-02-30T09:00:00Z")
    assert res["action"]["status"] == "failed"
    msg = (res["message"]["content"] + " " + str(res["action"].get("error") or "")).lower()
    assert "invalid" in msg


def test_schedule_rejects_past_date_on_confirm(client):
    h = _auth(client, "past@example.com")
    pid = _make_post(client, "past@example.com")
    s = client.post("/api/agent/sessions", json={"module": "general"}, headers=h).json()
    past = (datetime.now(timezone.utc) - timedelta(days=1)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    res = _schedule_message(client, h, s["id"], pid, past)
    # preview may be created (time parsing is valid); confirmation must reject past
    if res["kind"] == "preview":
        token = res["action"]["confirmation_token"]
        c = client.post(f"/api/agent/sessions/{s['id']}/confirm", json={"confirmation_token": token}, headers=h).json()
        assert c["action"]["status"] == "failed"
        assert "future" in (c["action"].get("error") or "").lower()
    else:
        assert res["action"]["status"] == "failed"
        assert "future" in ((res["action"].get("error") or "") + res["message"]["content"]).lower()
