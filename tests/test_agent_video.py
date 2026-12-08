"""Video agent creates real AI projects through the existing video route."""
from __future__ import annotations

import tempfile
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base, get_db
from app.main import app


def test_video_agent_creates_project_through_existing_ai_video_api(monkeypatch):
    tmp = Path(tempfile.mkdtemp()) / "agent-video.db"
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
    try:
        with TestClient(app) as client:
            email = "video-agent@example.com"
            registered = client.post("/auth/register", json={"email": email, "password": "correct-horse", "full_name": "Video Agent"})
            assert registered.status_code in (200, 201), registered.text
            token = client.post("/auth/login", data={"username": email, "password": "correct-horse"}).json()["access_token"]
            headers = {"Authorization": f"Bearer {token}"}

            from app.services.agent.service import AgentService

            monkeypatch.setattr(AgentService, "_llm_available", lambda self: True)
            monkeypatch.setattr(
                AgentService,
                "_llm_video_response",
                lambda self, session, text: {
                    "assistant_message": "I’ll create the script and storyboard.",
                    "tool_call": {
                        "name": "create_ai_video_project",
                        "input": {"topic": "A launch video for a new coffee blend", "platform": "youtube_shorts", "duration_seconds": 30},
                    },
                },
            )
            called = []

            async def fake_create(body, db, user):
                called.append((body.topic, body.platform, user.id))
                return SimpleNamespace(
                    project_id=42,
                    project={"id": 42, "name": "Coffee launch", "status": "draft"},
                    scenes=[{"id": 1}, {"id": 2}],
                    summary={"scene_count": 2},
                    next_steps=["visuals", "voice", "subtitles", "build"],
                )

            monkeypatch.setattr("app.routes.video_ai.create_ai_project", fake_create)
            session = client.post("/api/agent/sessions", json={"module": "video"}, headers=headers).json()
            response = client.post(
                f"/api/agent/sessions/{session['id']}/messages",
                json={"content": "Make a 30 second video for my new coffee blend", "module": "video"},
                headers=headers,
            )
            assert response.status_code == 200, response.text
            action = response.json()["action"]
            assert action["tool_name"] == "create_ai_video_project"
            assert action["result"]["project_id"] == 42
            assert action["result"]["scene_count"] == 2
            assert called == [("A launch video for a new coffee blend", "youtube_shorts", 1)]
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
