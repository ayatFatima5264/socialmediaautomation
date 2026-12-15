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


def test_generator_agent_removes_images_without_regenerating_captions(monkeypatch):
    client, engine = _client()
    try:
        headers = _auth(client)
        from app.services.agent.service import AgentService

        monkeypatch.setattr(AgentService, "_llm_available", lambda self: True)
        llm_calls: list[str] = []

        def plan_response(self, session, text):
            llm_calls.append(text)
            return {
                "assistant_message": "I’ll create platform-specific posts.",
                "tool_call": {
                    "name": "generate_social_posts",
                    "input": {
                        "topic": "A new coffee product",
                        "platforms": ["instagram", "facebook"],
                        "tone": "professional",
                        "include_hashtags": True,
                    },
                },
            }

        generate_calls: list[str] = []

        async def fake_generate(req, business_context=None, extra_instructions=None):
            generate_calls.append(req.platform.value)
            return GeneratePostResponse(
                provider="mock",
                model="test-model",
                results=[GeneratedPost(
                    platform=req.platform,
                    text=f"{req.platform.value} caption",
                    hashtags=["coffee"],
                    character_count=29,
                )],
            )

        async def fake_assist(text, action, **kwargs):
            raise AssertionError("Image removal must not revise captions")

        monkeypatch.setattr(AgentService, "_llm_generator_response", plan_response)
        monkeypatch.setattr("app.services.agent.service.generate_posts", fake_generate)
        monkeypatch.setattr("app.services.agent.service.assist_text", fake_assist)

        session = client.post("/api/agent/sessions", json={"module": "generator"}, headers=headers).json()
        generated = client.post(
            f"/api/agent/sessions/{session['id']}/messages",
            json={"content": "Create an Instagram and Facebook post for my new coffee product"},
            headers=headers,
        )
        assert generated.status_code == 200, generated.text
        assert generated.json()["action"]["tool_name"] == "generate_social_posts"
        assert generate_calls == ["instagram", "facebook"]

        context = {
            "generator": {
                "topic": "A new coffee product",
                "platforms": ["instagram", "facebook"],
                "posts": [
                    {"index": 1, "platform": "instagram", "hasImage": True, "imageCount": 1},
                    {"index": 2, "platform": "facebook", "hasImage": True, "imageCount": 1},
                ],
            }
        }

        platform_removal = client.post(
            f"/api/agent/sessions/{session['id']}/messages",
            json={
                "content": "Remove images from Instagram posts only",
                "module": "generator",
                "context": context,
            },
            headers=headers,
        )
        assert platform_removal.status_code == 200, platform_removal.text
        platform_action = platform_removal.json()["action"]
        assert platform_action["tool_name"] == "remove_generated_images"
        assert platform_action["result"]["images_removed"] is True
        assert platform_action["result"]["preserve_content"] is True
        assert platform_action["result"]["platforms"] == ["instagram"]
        assert platform_action["result"]["post_indices"] == [1]
        assert platform_action["result"]["removed_count"] == 1
        assert platform_action["result"]["results"][0]["platform"] == "instagram"
        assert platform_action["result"]["results"][0]["text"] == "instagram caption"
        assert platform_action["result"]["results"][0]["images"] == []

        all_removal = client.post(
            f"/api/agent/sessions/{session['id']}/messages",
            json={
                "content": "Keep captions but remove media",
                "module": "generator",
                "context": context,
            },
            headers=headers,
        )
        assert all_removal.status_code == 200, all_removal.text
        all_action = all_removal.json()["action"]
        assert all_action["tool_name"] == "remove_generated_images"
        assert all_action["result"]["remove_all"] is True
        assert all_action["result"]["removed_count"] == 2

        single_removal = client.post(
            f"/api/agent/sessions/{session['id']}/messages",
            json={
                "content": "Remove the image from post 2, keep the caption",
                "module": "generator",
                "context": context,
            },
            headers=headers,
        )
        assert single_removal.status_code == 200, single_removal.text
        single_action = single_removal.json()["action"]
        assert single_action["tool_name"] == "remove_generated_images"
        assert single_action["result"]["post_indices"] == [2]
        assert single_action["result"]["platforms"] == ["facebook"]
        assert single_action["result"]["removed_count"] == 1

        assert generate_calls == ["instagram", "facebook"]
        assert llm_calls == ["Create an Instagram and Facebook post for my new coffee product"]
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
