"""Image Studio agent delegates layer edits to the existing image edit service."""
from __future__ import annotations

import tempfile
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base, get_db
from app.main import app


def test_image_agent_interprets_and_applies_supported_layer_edit(monkeypatch):
    tmp = Path(tempfile.mkdtemp()) / "agent-image.db"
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
            email = "image-agent@example.com"
            registered = client.post("/auth/register", json={"email": email, "password": "correct-horse", "full_name": "Image Agent"})
            assert registered.status_code in (200, 201), registered.text
            token = client.post("/auth/login", data={"username": email, "password": "correct-horse"}).json()["access_token"]
            headers = {"Authorization": f"Bearer {token}"}

            from app.services.agent.service import AgentService

            monkeypatch.setattr(AgentService, "_llm_available", lambda self: True)
            monkeypatch.setattr(
                AgentService,
                "_llm_image_response",
                lambda self, session, text: {
                    "assistant_message": "I’ll update the background.",
                    "tool_call": {"name": "edit_image_layers", "input": {"instruction": text}},
                },
            )
            calls = []

            async def fake_interpret(instruction, *, layers, style=None, business_context=None):
                calls.append({"instruction": instruction, "layers": layers, "style": style})
                return {
                    "operations": [{"op": "recolor", "target": "background", "color": "#6C3BFF"}],
                    "explanation": "Changed the background color.",
                    "needs_regeneration": False,
                }

            monkeypatch.setattr("app.services.agent.service.interpret_image_edit", fake_interpret)
            session = client.post("/api/agent/sessions", json={"module": "image"}, headers=headers).json()
            response = client.post(
                f"/api/agent/sessions/{session['id']}/messages",
                json={
                    "content": "Change the background to purple",
                    "module": "image",
                    "context": {"image": {"style": "minimal", "layers": [{"id": "background", "type": "background", "text": None}]}},
                },
                headers=headers,
            )
            assert response.status_code == 200, response.text
            action = response.json()["action"]
            assert action["tool_name"] == "edit_image_layers"
            assert action["result"]["operations"][0]["color"] == "#6C3BFF"
            assert calls == [{"instruction": "Change the background to purple", "layers": [{"id": "background", "type": "background", "text": None}], "style": "minimal"}]
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
