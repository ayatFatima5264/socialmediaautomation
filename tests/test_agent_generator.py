"""Agent Generator uses the existing caption and copy editing services."""
from __future__ import annotations

import tempfile
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base, get_db
from app.main import app
from app.schemas.post import GeneratePostResponse, GeneratedPost


def _client():
    tmp = Path(tempfile.mkdtemp()) / "agent-generator.db"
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
    return TestClient(app), engine


def _auth(client: TestClient):
    email = "generator-agent@example.com"
    registered = client.post("/auth/register", json={"email": email, "password": "correct-horse", "full_name": "Generator Agent"})
    assert registered.status_code in (200, 201), registered.text
    token = client.post("/auth/login", data={"username": email, "password": "correct-horse"}).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def test_generator_agent_generates_and_revises_real_service_results(monkeypatch):
    client, engine = _client()
    try:
        headers = _auth(client)
        from app.services.agent.service import AgentService

        monkeypatch.setattr(AgentService, "_llm_available", lambda self: True)

        def plan_response(self, session, text):
            if "shorter" in text.lower():
                return {
                    "assistant_message": "I’ll shorten the current caption.",
                    "tool_call": {"name": "revise_social_posts", "input": {"instruction": "Make it shorter", "operation": "shorten", "platforms": ["instagram"]}},
                }
            return {
                "assistant_message": "I’ll create an Instagram caption.",
                "tool_call": {"name": "generate_social_posts", "input": {"topic": "A new coffee product", "platforms": ["instagram"], "tone": "professional", "include_hashtags": True}},
            }

        monkeypatch.setattr(AgentService, "_llm_generator_response", plan_response)

        async def fake_generate(req, business_context=None, extra_instructions=None):
            return GeneratePostResponse(
                provider="mock",
                model="test-model",
                results=[GeneratedPost(platform=req.platform, text="A new coffee product caption", hashtags=["coffee"], character_count=29)],
            )

        async def fake_assist(text, action, **kwargs):
            assert action == "shorten"
            return "Coffee, made better."

        monkeypatch.setattr("app.services.agent.service.generate_posts", fake_generate)
        monkeypatch.setattr("app.services.agent.service.assist_text", fake_assist)

        session = client.post("/api/agent/sessions", json={"module": "generator"}, headers=headers).json()
        generated = client.post(
            f"/api/agent/sessions/{session['id']}/messages",
            json={"content": "Create an Instagram post for my new coffee product"},
            headers=headers,
        )
        assert generated.status_code == 200, generated.text
        first_action = generated.json()["action"]
        assert first_action["tool_name"] == "generate_social_posts"
        assert first_action["result"]["results"][0]["text"] == "A new coffee product caption"

        revised = client.post(
            f"/api/agent/sessions/{session['id']}/messages",
            json={"content": "Make it shorter"},
            headers=headers,
        )
        assert revised.status_code == 200, revised.text
        second_action = revised.json()["action"]
        assert second_action["tool_name"] == "revise_social_posts"
        assert second_action["result"]["results"][0]["text"] == "Coffee, made better."
        assert second_action["result"]["revised"] is True
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
