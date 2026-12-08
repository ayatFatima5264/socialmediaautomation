"""Phase 2 Content Planner Agent tests."""
from __future__ import annotations

import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

import app.models  # noqa: F401
from app.database import Base, get_db
from app.main import app
from app.models.content_plan import ContentPlan, PlannerSettings
from app.models.post import Post
from app.models.user import User


@pytest.fixture()
def client():
    tmp = Path(tempfile.mkdtemp()) / "agent-planner.db"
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


def _auth(client, email="planner-agent@example.com"):
    r = client.post("/auth/register", json={"email": email, "password": "correct-horse", "full_name": "Planner Agent"})
    assert r.status_code in (200, 201), r.text
    token = client.post("/auth/login", data={"username": email, "password": "correct-horse"}).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _db(client):
    db = client._testing_session()  # type: ignore[attr-defined]
    try:
        yield db
    finally:
        db.close()


def test_agent_creates_planner_strategy_without_confirmation(client, monkeypatch):
    h = _auth(client)
    db = next(_db(client))
    u = db.scalars(select(User).where(User.email == "planner-agent@example.com")).first()
    user_id = u.id
    db.add(PlannerSettings(user_id=user_id, default_platforms=["linkedin"], default_frequency="daily", default_duration_days=7, default_posts_per_week=7))
    db.commit(); db.close()

    async def fake_generate_strategy(**kwargs):
        slots = kwargs.get("slots", [])
        return {"theme": "AI Growth", "summary": "Test plan", "topics": [{"id": f"t{i}", "date": s["date"], "weekday": s["weekday"], "topic": f"Topic {i}", "content_type": "Educational", "tone": "professional", "platforms": kwargs.get("platforms", ["linkedin"])} for i, s in enumerate(slots[:3], 1)]}

    monkeypatch.setattr("app.services.agent.service.strategy.generate_strategy", fake_generate_strategy)

    s = client.post("/api/agent/sessions", json={"module": "planner"}, headers=h).json()
    res = client.post(f"/api/agent/sessions/{s['id']}/messages", json={"content": "Create a 7-day content plan for LinkedIn"}, headers=h)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["kind"] == "execute"
    assert body["action"]["tool_name"] == "create_content_plan"
    assert body["action"]["status"] == "completed"
    assert body["action"]["requires_confirmation"] is False
    plan_id = body["action"]["result"]["plan_id"]

    db = next(_db(client))
    plan = db.get(ContentPlan, plan_id)
    assert plan is not None and plan.user_id == user_id
    assert plan.status == "strategy"
    assert len(plan.topics or []) == 3
    db.close()


def test_agent_generate_plan_requires_confirmation_and_executes(client, monkeypatch):
    h = _auth(client, "gen@example.com")
    db = next(_db(client))
    u = db.scalars(select(User).where(User.email == "gen@example.com")).first()
    plan = ContentPlan(user_id=u.id, name="Plan A", source="manual", duration_days=7, frequency="daily", posts_per_week=7, platforms=["linkedin"], goals=[], content_mix=["Educational"], timezone="UTC", auto_mode=False, status="strategy", topics=[{"id":"t1","date":"2026-12-05","weekday":"Saturday","topic":"A","content_type":"Educational","tone":"professional","platforms":["linkedin"]}])
    db.add(plan); db.commit(); db.refresh(plan); plan_id = plan.id; db.close()

    calls = {"n": 0}
    async def fake_run_generation(pid, with_images=False):
        calls["n"] += 1
        db2 = next(_db(client))
        p = db2.get(ContentPlan, pid)
        p.status = "ready"; p.generated_posts = 1; p.total_posts = 1
        db2.add(Post(user_id=p.user_id, plan_id=p.id, platform="linkedin", content="Generated", hashtags=[], status="draft", approval_status="pending", scheduled_time=None))
        db2.commit(); db2.close()

    monkeypatch.setattr("app.services.agent.service.run_generation", fake_run_generation)

    s = client.post("/api/agent/sessions", json={"module": "planner"}, headers=h).json()
    res = client.post(f"/api/agent/sessions/{s['id']}/messages", json={"content": f"Generate plan {plan_id}"}, headers=h).json()
    assert res["kind"] == "preview"
    assert res["action"]["requires_confirmation"] is True
    assert res["action"]["tool_name"] == "generate_content_plan"
    assert calls["n"] == 0

    token = res["action"]["confirmation_token"]
    c1 = client.post(f"/api/agent/sessions/{s['id']}/confirm", json={"confirmation_token": token}, headers=h)
    assert c1.status_code == 200, c1.text
    assert c1.json()["action"]["status"] == "completed"
    assert calls["n"] == 1

    c2 = client.post(f"/api/agent/sessions/{s['id']}/confirm", json={"confirmation_token": token}, headers=h)
    assert c2.status_code == 200
    assert c2.json()["context"].get("idempotent") is True
    assert calls["n"] == 1


def test_agent_approve_plan_requires_confirmation_and_schedules(client):
    h = _auth(client, "approve@example.com")
    db = next(_db(client))
    u = db.scalars(select(User).where(User.email == "approve@example.com")).first()
    plan = ContentPlan(user_id=u.id, name="Plan B", source="manual", duration_days=7, frequency="daily", posts_per_week=7, platforms=["linkedin"], goals=[], content_mix=[], timezone="UTC", auto_mode=False, status="ready", total_posts=1, generated_posts=1)
    db.add(plan); db.commit(); db.refresh(plan)
    post = Post(user_id=u.id, plan_id=plan.id, platform="linkedin", content="Pending", hashtags=[], status="draft", approval_status="pending")
    db.add(post); db.commit(); db.refresh(post); plan_id = plan.id; post_id = post.id; db.close()

    s = client.post("/api/agent/sessions", json={"module": "planner"}, headers=h).json()
    res = client.post(f"/api/agent/sessions/{s['id']}/messages", json={"content": f"Approve plan {plan_id}"}, headers=h).json()
    assert res["kind"] == "preview"
    assert res["action"]["tool_name"] == "approve_content_plan"
    token = res["action"]["confirmation_token"]

    ok = client.post(f"/api/agent/sessions/{s['id']}/confirm", json={"confirmation_token": token}, headers=h)
    assert ok.status_code == 200, ok.text
    assert ok.json()["action"]["status"] == "completed"

    db = next(_db(client))
    p = db.get(Post, post_id); plan2 = db.get(ContentPlan, plan_id)
    assert p.approval_status == "approved"
    assert p.status == "scheduled"
    assert p.scheduled_time is not None
    assert plan2.status == "scheduled"
    db.close()
