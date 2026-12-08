"""Regression tests for the video agent's billing and rewrite path.

Covers the QA findings: the agent rewrite crashed on argument order, agent
video tools double-charged because both the agent and the route reserved, AI
images were billed even when no AI image was produced, and `image_edit` had no
price in the configurable catalogue.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

import app.models  # noqa: F401
from app.config import Settings, settings
from app.database import Base, get_db
from app.main import app
from app.models.billing import BillingUsage
from app.models.user import User
from app.services.agent.service import TOOL_OPERATIONS, AgentService

PASSWORD = "correct-horse-battery"
PLANS = [
    {
        "id": "free",
        "name": "Free",
        "price": 0,
        "currency": "USD",
        "interval": "month",
        "limits": {
            "text_generation": 100,
            "image_generation": 100,
            "image_edit": 100,
            "voice_generation": 100,
            "video_generation": 100,
            "ai_operations": 1000,
        },
    }
]
COSTS = {
    "text_generation": {"cost": 0.01, "unit": "request"},
    "image_generation": {"cost": 0.02, "unit": "image"},
    "image_edit": {"cost": 0.03, "unit": "image"},
    "voice_generation": {"cost": 0.04, "unit": "request"},
    "video_generation": {"cost": 0.05, "unit": "request"},
}

SCRIPT = {
    "title": "Coffee launch",
    "hook": "Original hook.",
    "introduction": "Meet our newest coffee.",
    "main_points": [{"heading": "Taste", "text": "Bright and smooth."}],
    "ending": "Try it today.",
    "cta": "Order now.",
    "keywords": ["coffee", "launch"],
    "brief": {
        "topic": "coffee launch",
        "platform": "youtube_shorts",
        "duration_seconds": 30,
        "language": "en-US",
        "visual_mode": "natural",
    },
}


@pytest.fixture()
def video_agent(tmp_path, monkeypatch):
    engine = create_engine(
        f"sqlite:///{(tmp_path / 'agent-video-billing.db').as_posix()}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    def override_get_db():
        db = Session()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    monkeypatch.setattr(settings, "billing_enabled", True)
    monkeypatch.setattr(settings, "billing_default_plan", "free")
    monkeypatch.setattr(settings, "billing_plans_json", json.dumps(PLANS))
    monkeypatch.setattr(settings, "billing_operation_costs_json", json.dumps(COSTS))

    email = "video-agent-billing@example.com"
    with TestClient(app) as client:
        registered = client.post(
            "/auth/register",
            json={"email": email, "password": PASSWORD, "full_name": "Video Billing"},
        )
        assert registered.status_code in (200, 201), registered.text
        token = client.post(
            "/auth/login", data={"username": email, "password": PASSWORD}
        ).json()["access_token"]
        yield SimpleNamespace(
            client=client,
            Session=Session,
            email=email,
            headers={"Authorization": f"Bearer {token}"},
        )
    app.dependency_overrides.clear()
    engine.dispose()


def _user(Session, email: str):
    db = Session()
    try:
        return db.scalar(select(User).where(User.email == email))
    finally:
        db.close()


def _rows(Session, email: str) -> list[BillingUsage]:
    db = Session()
    try:
        user = db.scalar(select(User).where(User.email == email))
        return list(
            db.scalars(
                select(BillingUsage)
                .where(BillingUsage.user_id == user.id)
                .order_by(BillingUsage.id.asc())
            ).all()
        )
    finally:
        db.close()


def _committed(Session, email: str) -> list[tuple[str, float, bool]]:
    return [
        (row.operation, float(row.cost), bool(row.priced))
        for row in _rows(Session, email)
        if row.status == "committed"
    ]


def _make_project(Session, email: str, name: str = "Test") -> tuple[int, list[int]]:
    from app.services.video import projects as project_service, storyboard

    db = Session()
    try:
        user = db.scalar(select(User).where(User.email == email))
        project = project_service.create_project(
            db,
            user_id=user.id,
            name=name,
            project_type="ai",
            platform="youtube_shorts",
            apply_brand=False,
        )
        project_service.update_project(db, project=project, patch={"script": SCRIPT})
        scenes = storyboard.scenes_from_script(SCRIPT)
        rows = storyboard.apply_scenes(db, project=project, scenes=scenes)
        return project.id, [row.id for row in rows]
    finally:
        db.close()


def _tool_response(tool: str, tool_input: dict):
    return lambda self, session, text: {
        "assistant_message": "Working on it.",
        "tool_call": {"name": tool, "input": tool_input},
    }


def _send(video_agent, tool: str, tool_input: dict, monkeypatch, content: str = "Do it"):
    monkeypatch.setattr(AgentService, "_llm_available", lambda self: True)
    monkeypatch.setattr(
        AgentService, "_llm_video_response", _tool_response(tool, tool_input)
    )
    session = video_agent.client.post(
        "/api/agent/sessions", json={"module": "video"}, headers=video_agent.headers
    ).json()
    response = video_agent.client.post(
        f"/api/agent/sessions/{session['id']}/messages",
        json={"content": content, "module": "video"},
        headers=video_agent.headers,
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_rewrite_through_agent_returns_section_and_bills_once(
    video_agent, monkeypatch
):
    project_id, _ = _make_project(video_agent.Session, video_agent.email, "Rewrite")

    async def fake_regenerate(brief, current, section, **kwargs):
        out = dict(current)
        out[section] = "Rewritten hook."
        return out

    monkeypatch.setattr(
        "app.services.video.scripting.regenerate_section", fake_regenerate
    )

    body = _send(
        video_agent,
        "rewrite_video_script",
        {"project_id": project_id, "section": "hook"},
        monkeypatch,
        "Rewrite the hook",
    )
    action = body["action"]
    assert action["status"] == "completed", action.get("error")
    assert action["result"]["script"]["hook"] == "Rewritten hook."
    assert _committed(video_agent.Session, video_agent.email) == [
        ("text_generation", 0.01, True)
    ]


def test_create_project_through_agent_bills_one_text_generation(
    video_agent, monkeypatch
):
    from app.services.video import scripting, storyboard

    async def fake_script(brief):
        return dict(SCRIPT)

    async def fake_describe(scenes, script=None, **kwargs):
        return scenes

    monkeypatch.setattr(scripting, "generate_script", fake_script)
    monkeypatch.setattr(storyboard, "describe_visuals", fake_describe)

    body = _send(
        video_agent,
        "create_ai_video_project",
        {
            "topic": "coffee launch",
            "platform": "youtube_shorts",
            "duration_seconds": 30,
        },
        monkeypatch,
        "Make a launch video",
    )
    action = body["action"]
    assert action["status"] == "completed", action.get("error")
    assert action["result"]["project_id"] > 0
    # The route owns the single charge; the agent must not add video_generation.
    assert _committed(video_agent.Session, video_agent.email) == [
        ("text_generation", 0.01, True)
    ]


def test_voice_through_agent_bills_one_voice_generation(video_agent, monkeypatch):
    from app.services.video import voice as voice_service

    project_id, scene_ids = _make_project(
        video_agent.Session, video_agent.email, "Voice"
    )

    async def fake_synthesize(db, **kwargs):
        return SimpleNamespace(id=999999, duration_seconds=3.0), None

    monkeypatch.setattr(voice_service, "synthesize", fake_synthesize)

    body = _send(
        video_agent,
        "generate_video_scene_voice",
        {"project_id": project_id, "scene_id": scene_ids[0], "voice_id": "v1"},
        monkeypatch,
        "Narrate the first scene",
    )
    action = body["action"]
    assert action["status"] == "completed", action.get("error")
    assert _committed(video_agent.Session, video_agent.email) == [
        ("voice_generation", 0.04, True)
    ]


def test_ai_image_visual_bills_one_image_generation(video_agent, monkeypatch):
    from app.services.video import visuals
    from app.services.video import assets as asset_service
    from app.services import image_service

    project_id, scene_ids = _make_project(
        video_agent.Session, video_agent.email, "AI visual"
    )

    async def fake_generate(prompt, **kwargs):
        return "https://images.example/generated.png", "fake-model"

    async def fake_fetch(url):
        return b"fake-image-bytes", "image/png"

    def fake_store(db, **kwargs):
        return SimpleNamespace(id=4242)

    monkeypatch.setattr(image_service, "generate_with_fallback", fake_generate)
    monkeypatch.setattr(visuals, "fetch_image", fake_fetch)
    monkeypatch.setattr(asset_service, "store_asset", fake_store)

    body = _send(
        video_agent,
        "generate_video_scene_visual",
        {"project_id": project_id, "scene_id": scene_ids[0], "strategy": "ai_image"},
        monkeypatch,
        "Generate an AI image",
    )
    action = body["action"]
    assert action["status"] == "completed", action.get("error")
    assert _committed(video_agent.Session, video_agent.email) == [
        ("image_generation", 0.02, True)
    ]


@pytest.mark.parametrize("strategy", ["stock", "color"])
def test_non_ai_visuals_are_not_billed(video_agent, monkeypatch, strategy):
    from app.services.video import visuals

    project_id, scene_ids = _make_project(
        video_agent.Session, video_agent.email, f"{strategy} visual"
    )

    if strategy == "stock":
        async def fake_stock(db, **kwargs):
            return SimpleNamespace(id=4243)

        monkeypatch.setattr(visuals, "attach_stock", fake_stock)
    else:
        def fake_card(db, **kwargs):
            return SimpleNamespace(id=4244)

        monkeypatch.setattr(visuals, "attach_card", fake_card)

    body = _send(
        video_agent,
        "generate_video_scene_visual",
        {"project_id": project_id, "scene_id": scene_ids[0], "strategy": strategy},
        monkeypatch,
        f"Use a {strategy} visual",
    )
    action = body["action"]
    assert action["status"] == "completed", action.get("error")
    assert _committed(video_agent.Session, video_agent.email) == []


def test_failed_ai_image_visual_is_refunded(video_agent, monkeypatch):
    from app.services import image_service

    project_id, scene_ids = _make_project(
        video_agent.Session, video_agent.email, "Failing visual"
    )

    async def boom(prompt, **kwargs):
        raise RuntimeError("simulated image outage")

    monkeypatch.setattr(image_service, "generate_with_fallback", boom)

    body = _send(
        video_agent,
        "generate_video_scene_visual",
        {"project_id": project_id, "scene_id": scene_ids[0], "strategy": "ai_image"},
        monkeypatch,
        "Generate an AI image",
    )
    action = body["action"]
    assert action["status"] == "failed"
    rows = _rows(video_agent.Session, video_agent.email)
    assert [(row.operation, row.status) for row in rows] == [
        ("image_generation", "refunded")
    ]
    assert _committed(video_agent.Session, video_agent.email) == []


def test_image_edit_is_a_priced_operation(video_agent):
    from app.services.billing import service as billing

    assert TOOL_OPERATIONS["edit_image_layers"] == "image_edit"
    db = video_agent.Session()
    try:
        user = db.scalar(select(User).where(User.email == video_agent.email))
        reservation = billing.reserve(db, user, "image_edit")
        billing.commit(db, reservation)
        row = db.get(BillingUsage, reservation.usage_id)
        assert row.operation == "image_edit"
        assert row.priced is True
        assert float(row.cost) == 0.03
    finally:
        db.close()


def test_missing_pricing_is_flagged_never_silently_charged(video_agent, monkeypatch):
    from app.services.billing import service as billing

    monkeypatch.setattr(
        settings,
        "billing_operation_costs_json",
        json.dumps({"text_generation": {"cost": 0.01, "unit": "request"}}),
    )
    db = video_agent.Session()
    try:
        user = db.scalar(select(User).where(User.email == video_agent.email))
        reservation = billing.reserve(db, user, "image_edit")
        billing.commit(db, reservation)
        row = db.get(BillingUsage, reservation.usage_id)
        assert row.priced is False
        assert float(row.cost) == 0
    finally:
        db.close()


def test_operation_costs_env_alias(monkeypatch):
    monkeypatch.setenv("AI_OPERATION_COSTS_JSON", json.dumps(COSTS))
    monkeypatch.delenv("BILLING_OPERATION_COSTS_JSON", raising=False)
    configured = Settings(_env_file=None)
    parsed = json.loads(configured.billing_operation_costs_json)
    assert parsed["image_edit"]["cost"] == 0.03

    monkeypatch.delenv("AI_OPERATION_COSTS_JSON")
    monkeypatch.setenv("BILLING_OPERATION_COSTS_JSON", json.dumps(COSTS))
    configured = Settings(_env_file=None)
    assert json.loads(configured.billing_operation_costs_json)["image_edit"]


def test_video_prompt_does_not_claim_render_or_export(video_agent, monkeypatch):
    captured = {}

    class FakeProvider:
        async def complete(self, **kwargs):
            captured["system"] = kwargs["system"]
            return json.dumps({"assistant_message": "Ready.", "tool_call": None})

    monkeypatch.setattr(
        "app.services.agent.service.get_provider", lambda: FakeProvider()
    )
    monkeypatch.setattr(AgentService, "_llm_available", lambda self: True)

    session = video_agent.client.post(
        "/api/agent/sessions", json={"module": "video"}, headers=video_agent.headers
    ).json()
    response = video_agent.client.post(
        f"/api/agent/sessions/{session['id']}/messages",
        json={"content": "Can you render and export it?", "module": "video"},
        headers=video_agent.headers,
    )
    assert response.status_code == 200, response.text
    system = captured["system"]
    assert "cannot render or export" in system
    assert "Never publish or export without" not in system
