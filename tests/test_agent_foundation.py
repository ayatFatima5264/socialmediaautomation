"""Phase 1 agent foundation tests."""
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
from app.models.agent import AgentAction, AgentAuditLog
from app.models.post import Post
from app.models.social_account import SocialAccount


@pytest.fixture()
def client():
    tmp = Path(tempfile.mkdtemp()) / "agent.db"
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


def _auth(client, email="agent@example.com"):
    r = client.post("/auth/register", json={"email": email, "password": "correct-horse", "full_name": "Agent User"})
    assert r.status_code in (200, 201), r.text
    token = client.post("/auth/login", data={"username": email, "password": "correct-horse"}).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _db(client):
    db = client._testing_session()  # type: ignore[attr-defined]
    try:
        yield db
    finally:
        db.close()


def test_agent_session_create_message_and_scope(client):
    h1 = _auth(client, "a1@example.com")
    h2 = _auth(client, "a2@example.com")
    r = client.post("/api/agent/sessions", json={"module": "general", "title": "Test"}, headers=h1)
    assert r.status_code == 201
    sid = r.json()["id"]
    m = client.post(f"/api/agent/sessions/{sid}/messages", json={"content": "Show my connected accounts"}, headers=h1)
    assert m.status_code == 200
    body = m.json()
    assert body["kind"] in {"ask", "execute", "propose", "preview", "confirm", "error"}
    detail = client.get(f"/api/agent/sessions/{sid}", headers=h1)
    assert detail.status_code == 200
    assert len(detail.json()["messages"]) >= 2
    assert client.get(f"/api/agent/sessions/{sid}", headers=h2).status_code == 404


def test_context_is_user_scoped_and_excludes_oauth_secrets(client):
    h1 = _auth(client, "ctx1@example.com")
    _auth(client, "ctx2@example.com")
    db = next(_db(client))
    from app.models.user import User
    u2 = db.scalars(select(User).where(User.email == "ctx2@example.com")).first()
    db.add(SocialAccount(user_id=u2.id, platform="instagram", status="connected", username="u2", account_id="acct-u2", access_token="SECRET_TOKEN", refresh_token="SECRET_REFRESH"))
    db.commit(); db.close()
    s = client.post("/api/agent/sessions", json={"module": "general"}, headers=h1).json()
    res = client.post(f"/api/agent/sessions/{s['id']}/messages", json={"content": "Show my connected accounts"}, headers=h1).json()
    text = str(res)
    assert "SECRET_TOKEN" not in text and "SECRET_REFRESH" not in text
    assert "u2" not in str(res["message"]["content"])


def test_sensitive_action_requires_confirmation_cancel_and_expiry(client, monkeypatch):
    h = _auth(client, "safe@example.com")
    db = next(_db(client))
    from app.models.user import User
    u = db.scalars(select(User).where(User.email == "safe@example.com")).first()
    post = Post(user_id=u.id, platform="instagram", content="hello", hashtags=[], status="draft")
    db.add(post); db.commit(); db.refresh(post); post_id = post.id; db.close()

    called = {"publish": 0}
    async def fake_publish(db, post):
        called["publish"] += 1
        post.status = "published"; db.commit(); db.refresh(post); return post
    monkeypatch.setattr("app.services.agent.service.publish_post", fake_publish)

    s = client.post("/api/agent/sessions", json={"module": "general"}, headers=h).json()
    res = client.post(f"/api/agent/sessions/{s['id']}/messages", json={"content": f"Publish post {post_id}"}, headers=h).json()
    assert res["kind"] == "preview"
    action = res["action"]
    assert action["status"] == "pending_confirmation" and action["confirmation_token"]
    assert called["publish"] == 0

    cancel = client.post(f"/api/agent/sessions/{s['id']}/actions/{action['id']}/cancel", json={"reason": "no"}, headers=h)
    assert cancel.status_code == 200
    assert cancel.json()["action"]["status"] == "cancelled"
    denied = client.post(f"/api/agent/sessions/{s['id']}/confirm", json={"confirmation_token": action["confirmation_token"]}, headers=h)
    assert denied.status_code == 409

    # expiry
    res2 = client.post(f"/api/agent/sessions/{s['id']}/messages", json={"content": f"Publish post {post_id}"}, headers=h).json()
    aid = res2["action"]["id"]
    db = next(_db(client))
    a = db.get(AgentAction, aid); a.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1); db.commit(); db.close()
    expired = client.post(f"/api/agent/sessions/{s['id']}/confirm", json={"confirmation_token": res2["action"]["confirmation_token"]}, headers=h)
    assert expired.status_code == 409
    actions = client.get(f"/api/agent/sessions/{s['id']}/actions", headers=h).json()["actions"]
    assert any(x["id"] == aid and x["status"] == "expired" for x in actions)
    assert called["publish"] == 0


def test_confirmation_idempotency_and_no_failed_retry(client, monkeypatch):
    h = _auth(client, "idem@example.com")
    db = next(_db(client))
    from app.models.user import User
    u = db.scalars(select(User).where(User.email == "idem@example.com")).first()
    post = Post(user_id=u.id, platform="instagram", content="hello", hashtags=[], status="draft")
    db.add(post); db.commit(); db.refresh(post); post_id = post.id; db.close()

    calls = {"n": 0}
    async def fake_publish(db, post):
        calls["n"] += 1
        post.status = "published"; db.commit(); db.refresh(post); return post
    monkeypatch.setattr("app.services.agent.service.publish_post", fake_publish)

    s = client.post("/api/agent/sessions", json={"module": "general"}, headers=h).json()
    res = client.post(f"/api/agent/sessions/{s['id']}/messages", json={"content": f"Publish post {post_id}"}, headers=h).json()
    token = res["action"]["confirmation_token"]
    c1 = client.post(f"/api/agent/sessions/{s['id']}/confirm", json={"confirmation_token": token, "idempotency_key": "k1"}, headers=h)
    c2 = client.post(f"/api/agent/sessions/{s['id']}/confirm", json={"confirmation_token": token, "idempotency_key": "k1"}, headers=h)
    assert c1.status_code == 200 and c2.status_code == 200
    assert c2.json()["context"].get("idempotent") is True
    assert calls["n"] == 1

    # failed action cannot be silently retried
    post2 = client.post("/api/posts", json={"platform": "instagram", "content": "x"}, headers=h).json()
    resf = client.post(f"/api/agent/sessions/{s['id']}/messages", json={"content": f"Delete post {post2['id']}"}, headers=h).json()
    db = next(_db(client)); db.delete(db.get(Post, post2['id'])); db.commit(); db.close()
    f1 = client.post(f"/api/agent/sessions/{s['id']}/confirm", json={"confirmation_token": resf['action']['confirmation_token']}, headers=h)
    assert f1.status_code == 200
    assert f1.json()["action"]["status"] == "failed"
    f2 = client.post(f"/api/agent/sessions/{s['id']}/confirm", json={"confirmation_token": resf['action']['confirmation_token']}, headers=h)
    assert f2.status_code == 409


def test_concurrent_confirmation_executes_once(client, monkeypatch):
    import threading
    h = _auth(client, "race@example.com")
    db = next(_db(client))
    from app.models.user import User
    u = db.scalars(select(User).where(User.email == "race@example.com")).first()
    post = Post(user_id=u.id, platform="instagram", content="race", hashtags=[], status="draft")
    db.add(post); db.commit(); db.refresh(post); post_id = post.id; db.close()

    calls = {"n": 0}
    lock = threading.Lock()
    async def fake_publish(db, post):
        with lock:
            calls["n"] += 1
        post.status = "published"; db.commit(); db.refresh(post); return post
    monkeypatch.setattr("app.services.agent.service.publish_post", fake_publish)

    s = client.post("/api/agent/sessions", json={"module": "general"}, headers=h).json()
    res = client.post(f"/api/agent/sessions/{s['id']}/messages", json={"content": f"Publish post {post_id}"}, headers=h).json()
    token = res["action"]["confirmation_token"]

    from app.database import get_db as real_get_db
    from app.main import app
    from app.services.agent.service import AgentService
    from app.models.agent import AgentSession
    SessionLocal = client._testing_session  # type: ignore[attr-defined]
    results = []
    errors = []
    start = threading.Barrier(3)

    def run_confirm():
        db2 = SessionLocal()
        try:
            user = db2.scalars(select(__import__('app.models.user', fromlist=['User']).User).where(__import__('app.models.user', fromlist=['User']).User.email == 'race@example.com')).first()
            svc = AgentService(db2, user)
            start.wait(timeout=5)
            r = svc.confirm_action(s['id'], confirmation_token=token, idempotency_key='race-k')
            results.append({'status': r.action.status, 'ctx': r.context})
        except Exception as e:
            errors.append(str(e))
        finally:
            db2.close()

    t1 = threading.Thread(target=run_confirm)
    t2 = threading.Thread(target=run_confirm)
    t1.start(); t2.start(); start.wait(timeout=5); t1.join(timeout=20); t2.join(timeout=20)
    assert not errors, errors
    assert calls["n"] == 1
    statuses = sorted(r["status"] for r in results)
    assert statuses in (["completed", "completed"], ["completed", "executing"])
    assert any(r.get("ctx", {}).get("idempotent") or r.get("ctx", {}).get("in_progress") or r["status"] == "completed" for r in results)


def test_actions_endpoint_and_audit_logs(client):
    h = _auth(client, "audit@example.com")
    s = client.post("/api/agent/sessions", json={"module": "general"}, headers=h).json()
    client.post(f"/api/agent/sessions/{s['id']}/messages", json={"content": "Show my connected accounts"}, headers=h)
    actions = client.get(f"/api/agent/sessions/{s['id']}/actions", headers=h)
    assert actions.status_code == 200
    assert isinstance(actions.json()["actions"], list)
    db = next(_db(client))
    logs = db.scalars(select(AgentAuditLog).where(AgentAuditLog.session_id == s["id"])).all()
    assert logs
    assert any(l.event_type == "session.created" for l in logs)
    assert any(l.event_type == "message.responded" for l in logs)
    db.close()
