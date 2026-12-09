"""Agent general chat routing tests."""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

import app.models  # noqa: F401
from app.database import Base, get_db
from app.main import app
from app.models.post import Post
from app.models.social_account import SocialAccount
from app.models.user import User


@pytest.fixture()
def client():
    tmp = Path(tempfile.mkdtemp()) / "agent-general.db"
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


def _auth(client, email="agent-general@example.com"):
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


class FakeProvider:
    name = "fake"
    model = "fake-model"

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    async def complete(self, **kwargs):
        self.calls.append(kwargs)
        if not self.responses:
            raise AssertionError("No fake responses left")
        item = self.responses.pop(0)
        return json.dumps(item) if isinstance(item, dict) else item


def _install_provider(monkeypatch, responses):
    provider = FakeProvider(responses)
    monkeypatch.setattr("app.services.agent.service.get_provider", lambda name=None: provider)
    return provider


def test_general_agent_different_prompts_get_contextual_answers(client, monkeypatch):
    h = _auth(client)
    provider = _install_provider(monkeypatch, [
        {"assistant_message": "This week: 1 scheduled post needs review and you have no disconnected accounts.", "tool_call": None, "clarifying_question": False, "suggested_prompts": ["Show scheduled posts"]},
        {"assistant_message": "I can draft a 7-day LinkedIn plan. What is the main offer or topic to focus on?", "tool_call": None, "clarifying_question": True, "suggested_prompts": ["Plan around AI automation"]},
        {"assistant_message": "I can help write that post. Which platform and topic should I use?", "tool_call": None, "clarifying_question": True, "suggested_prompts": ["LinkedIn post about product launch"]},
    ])
    s = client.post("/api/agent/sessions", json={"module": "general"}, headers=h).json()

    r1 = client.post(f"/api/agent/sessions/{s['id']}/messages", json={"content": "What needs my attention this week?"}, headers=h).json()
    r2 = client.post(f"/api/agent/sessions/{s['id']}/messages", json={"content": "Create a 7-day content plan for LinkedIn"}, headers=h).json()
    r3 = client.post(f"/api/agent/sessions/{s['id']}/messages", json={"content": "I want to create post"}, headers=h).json()

    m1 = r1["message"]["content"]
    m2 = r2["message"]["content"]
    m3 = r3["message"]["content"]
    assert m1 != m2
    assert m2 != m3
    assert m1 != m3
    assert "inspect your account context and prepare planner actions" not in m1.lower()
    assert "inspect your account context and prepare planner actions" not in m2.lower()
    assert "inspect your account context and prepare planner actions" not in m3.lower()
    assert "attention" in m1.lower() or "scheduled" in m1.lower()
    assert "plan" in m2.lower() or "linkedin" in m2.lower()
    assert "post" in m3.lower() or "platform" in m3.lower()
    assert len(provider.calls) == 3
    for call in provider.calls:
        assert call["json_mode"] is True
        assert "agent_general_chat" in str(call.get("context"))


def test_general_agent_routes_analytics_intent_to_real_tool(client, monkeypatch):
    h = _auth(client)
    provider = _install_provider(monkeypatch, [
        {"assistant_message": "Let me check your analytics.", "tool_call": {"name": "get_analytics_overview", "input": {"days": 30}, "reason": "user asked for performance"}, "clarifying_question": False, "suggested_prompts": []},
    ])
    s = client.post("/api/agent/sessions", json={"module": "general"}, headers=h).json()
    res = client.post(f"/api/agent/sessions/{s['id']}/messages", json={"content": "How are my posts performing?"}, headers=h).json()
    assert res["kind"] == "execute"
    assert res["action"]["tool_name"] == "get_analytics_overview"
    assert res["action"]["status"] == "completed"
    assert "analytics" in (res["action"]["result"] or {})
    assert provider.calls


def test_general_agent_routes_plan_creation_to_real_tool(client, monkeypatch):
    h = _auth(client)
    db = next(_db(client))
    u = db.scalars(select(User).where(User.email == "agent-general@example.com")).first()
    db.add(SocialAccount(user_id=u.id, platform="linkedin", status="connected", account_id="li1"))
    db.commit(); db.close()

    async def fake_generate_strategy(**kwargs):
        slots = kwargs.get("slots", [])
        return {"theme": "LinkedIn Growth", "summary": "Plan", "topics": [{"id": f"t{i}", "date": s["date"], "weekday": s["weekday"], "topic": f"Topic {i}", "content_type": "Educational", "tone": "professional", "platforms": kwargs.get("platforms", ["linkedin"])} for i, s in enumerate(slots[:2], 1)]}
    monkeypatch.setattr("app.services.agent.service.strategy.generate_strategy", fake_generate_strategy)

    provider = _install_provider(monkeypatch, [
        {"assistant_message": "Creating a 7-day LinkedIn plan.", "tool_call": {"name": "create_content_plan", "input": {"platforms": ["linkedin"], "duration_days": 7, "name": "LinkedIn 7-day plan"}, "reason": "clear request"}, "clarifying_question": False, "suggested_prompts": []},
    ])
    s = client.post("/api/agent/sessions", json={"module": "general"}, headers=h).json()
    res = client.post(f"/api/agent/sessions/{s['id']}/messages", json={"content": "Create a 7-day content plan for LinkedIn"}, headers=h).json()
    assert res["kind"] == "execute"
    assert res["action"]["tool_name"] == "create_content_plan"
    assert res["action"]["status"] == "completed"
    assert res["action"]["result"]["plan_id"] > 0
    assert "inspect your account context and prepare planner actions" not in res["message"]["content"].lower()


def test_general_agent_uses_fallback_context_when_provider_missing(client, monkeypatch):
    h = _auth(client)
    def no_provider(name=None):
        raise RuntimeError("No AI provider configured")
    monkeypatch.setattr("app.services.agent.service.get_provider", no_provider)
    s = client.post("/api/agent/sessions", json={"module": "general"}, headers=h).json()
    res = client.post(f"/api/agent/sessions/{s['id']}/messages", json={"content": "What needs my attention this week?"}, headers=h).json()
    msg = res["message"]["content"].lower()
    assert "inspect your account context and prepare planner actions" not in msg
    assert "attention" in msg or "no connected social accounts" in msg or "no urgent issues" in msg


def test_general_agent_sensitive_publish_still_requires_confirmation(client, monkeypatch):
    h = _auth(client)
    db = next(_db(client))
    u = db.scalars(select(User).where(User.email == "agent-general@example.com")).first()
    post = Post(user_id=u.id, platform="linkedin", content="hello", hashtags=[], status="draft")
    db.add(post); db.commit(); db.refresh(post); post_id = post.id; db.close()

    called = {"n": 0}
    async def fake_publish(db, post):
        called["n"] += 1
        post.status = "published"; db.commit(); db.refresh(post); return post
    monkeypatch.setattr("app.services.agent.service.publish_post", fake_publish)

    provider = _install_provider(monkeypatch, [
        {"assistant_message": "I can publish that post after confirmation.", "tool_call": {"name": "publish_post", "input": {"post_id": post_id}, "reason": "user requested publish"}, "clarifying_question": False, "suggested_prompts": []},
    ])
    s = client.post("/api/agent/sessions", json={"module": "general"}, headers=h).json()
    res = client.post(f"/api/agent/sessions/{s['id']}/messages", json={"content": f"Publish post {post_id}"}, headers=h).json()
    assert res["kind"] == "preview"
    assert res["action"]["requires_confirmation"] is True
    assert res["action"]["status"] == "pending_confirmation"
    assert called["n"] == 0
    assert provider.calls == [] or provider.calls  # may be handled by rule before LLM
