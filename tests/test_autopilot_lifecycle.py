"""Safe Autopilot lifecycle tests using isolated storage and fake providers."""
from __future__ import annotations

import asyncio
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, inspect, select
from sqlalchemy.orm import sessionmaker

import app.models  # noqa: F401
from app.core.timeutils import utcnow
from app.database import Base, _create_all_tables, get_db
from app.main import app
from app.models.autopilot import AutopilotActivity, AutopilotAutomation, AutopilotRun
from app.models.content_plan import ContentPlan
from app.models.post import Post
from app.models.social_account import SocialAccount
from app.models.user import User
from app.schemas.post import GeneratedPost, GeneratePostResponse
from app.services import autopilot as autopilot_service
from app.services.planner import runner as planner_runner
from app.services.scheduler import publish_post, scheduler_loop


def test_autopilot_migration_applies_on_fresh_sqlite_database(tmp_path: Path):
    db_path = tmp_path / "migration.db"
    root = Path(__file__).resolve().parents[1]
    config = Config(str(root / "alembic.ini"))
    config.set_main_option("script_location", str(root / "migrations"))
    config.set_main_option("sqlalchemy.url", f"sqlite:///{db_path.as_posix()}")
    legacy_engine = create_engine(f"sqlite:///{db_path}")
    Base.metadata.create_all(legacy_engine, tables=_create_all_tables())
    legacy_engine.dispose()
    command.upgrade(config, "head")
    engine = create_engine(f"sqlite:///{db_path}")
    tables = set(inspect(engine).get_table_names())
    assert {"autopilot_automations", "autopilot_runs", "autopilot_activities"}.issubset(tables)
    assert {"publish_attempts", "publishing_started_at", "publish_outcome_uncertain"}.issubset(
        {col["name"] for col in inspect(engine).get_columns("posts")}
    )
    assert "lease_token" in {col["name"] for col in inspect(engine).get_columns("autopilot_runs")}
    unique_constraints = inspect(engine).get_unique_constraints("autopilot_runs")
    assert any(constraint["name"] == "uq_autopilot_run_schedule" for constraint in unique_constraints)
    engine.dispose()


@pytest.fixture()
def autopilot_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'autopilot.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    def override_db():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    monkeypatch.setattr("app.main.init_db", lambda: None)
    monkeypatch.setattr("app.services.autopilot.SessionLocal", factory)
    monkeypatch.setattr("app.services.planner.runner.SessionLocal", factory)
    monkeypatch.setattr("app.services.scheduler.SessionLocal", factory)
    app.dependency_overrides[get_db] = override_db
    with TestClient(app) as client:
        client._autopilot_factory = factory  # type: ignore[attr-defined]
        yield client
    app.dependency_overrides.clear()
    engine.dispose()


def auth(client: TestClient, email: str = "autopilot-e2e@example.com") -> dict[str, str]:
    response = client.post("/auth/register", json={"email": email, "password": "correct-horse", "full_name": "Autopilot Test"})
    assert response.status_code in (200, 201), response.text
    token = client.post("/auth/login", data={"username": email, "password": "correct-horse"}).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


async def strategy_result(**kwargs):
    return {"theme": "Product stories and customer value", "summary": "Promotional and educational themes grounded in the brand voice.", "topics": [
        {"id": f"topic-{i}", "date": slot["date"], "weekday": slot["weekday"], "topic": f"Product benefit {i}", "content_type": "Promotional", "tone": "promotional", "platforms": kwargs["platforms"]}
        for i, slot in enumerate(kwargs["slots"], 1)
    ]}


async def fake_generate_posts(request, *args, **kwargs):
    return GeneratePostResponse(provider="test", model="fixture", results=[GeneratedPost(platform=request.platform, text=f"Safe test post about {request.topic}", hashtags=["TestContent"])])


def db_session(client: TestClient):
    return client._autopilot_factory()  # type: ignore[attr-defined]


async def run_scheduler_until(client: TestClient, automation_id: int):
    stop_event = asyncio.Event()
    task = asyncio.create_task(scheduler_loop(stop_event))
    try:
        for _ in range(500):
            db = db_session(client)
            done = db.scalars(select(AutopilotRun).where(AutopilotRun.automation_id == automation_id, AutopilotRun.status.in_(["awaiting_approval", "scheduled", "failed"]))).first()
            db.close()
            if done:
                return done
            await asyncio.sleep(0.01)
        raise AssertionError("The existing scheduler did not execute the due Autopilot rule")
    finally:
        stop_event.set()
        await task


def test_natural_language_activation_recurring_review_pause_resume_stop_and_publish_activity(autopilot_client, monkeypatch):
    client = autopilot_client
    headers = auth(client)
    monkeypatch.setattr("app.services.agent.service.strategy.generate_strategy", strategy_result)
    monkeypatch.setattr("app.services.planner.runner.generate_posts", fake_generate_posts)
    session = client.post("/api/agent/sessions", json={"module": "autopilot", "title": "Autopilot"}, headers=headers).json()
    response = client.post(
        f"/api/agent/sessions/{session['id']}/messages",
        json={"content": "Manage my Instagram and Facebook content. Publish three times per week, use my brand voice, and focus on product promotions."},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["action"], body["message"].get("content")
    result = body["action"]["result"]
    automation_id, plan_id = result["automation_id"], result["plan_id"]
    assert response.json()["action"]["tool_name"] == "create_autopilot_rule"
    assert result["auto_publish"] is False
    other_headers = auth(client, "autopilot-other-user@example.com")
    assert client.get(f"/api/autopilot/automations/{automation_id}", headers=other_headers).status_code == 404

    db = db_session(client)
    automation = db.get(AutopilotAutomation, automation_id)
    assert automation.status == "draft" and automation.auto_publish is False
    assert automation.platforms == ["instagram", "facebook"]
    assert automation.posts_per_week == 3 and automation.duration_days == 30
    assert automation.content_mix == ["Promotional", "Product Update"]
    db.close()

    changed = client.post(f"/api/agent/sessions/{session['id']}/messages", json={"content": f"Change automation {automation_id} to two posts per week."}, headers=headers)
    assert changed.status_code == 200 and changed.json()["action"]["tool_name"] == "update_autopilot_rule"
    db = db_session(client); assert db.get(AutopilotAutomation, automation_id).posts_per_week == 2; db.close()
    restored = client.post(f"/api/agent/sessions/{session['id']}/messages", json={"content": f"Set automation {automation_id} to three posts per week."}, headers=headers)
    assert restored.status_code == 200 and restored.json()["action"]["result"]["posts_per_week"] == 3

    # Agent activation presents the full rule in the Agent Foundation's
    # confirmation card; only confirmation changes the persistent status.
    proposal = client.post(f"/api/agent/sessions/{session['id']}/messages", json={"content": f"Activate automation {automation_id} with approvals required."}, headers=headers)
    assert proposal.status_code == 200 and proposal.json()["kind"] == "preview"
    assert proposal.json()["action"]["requires_confirmation"] is True
    assert proposal.json()["action"]["preview"]["configuration"]["auto_publish"] is False
    db = db_session(client); assert db.get(AutopilotAutomation, automation_id).status == "draft"; db.close()
    activated = client.post(f"/api/agent/sessions/{session['id']}/confirm", json={"confirmation_token": proposal.json()["action"]["confirmation_token"]}, headers=headers)
    assert activated.status_code == 200, activated.text
    assert activated.json()["action"]["result"]["status"] == "active" and activated.json()["action"]["result"]["auto_publish"] is False
    db = db_session(client); assert db.get(AutopilotAutomation, automation_id).next_run_at is not None; db.close()

    # Run the same processor wired into the production scheduler against this test DB.
    db = db_session(client)
    row = db.get(AutopilotAutomation, automation_id)
    row.next_run_at = utcnow() - timedelta(seconds=1)
    db.commit(); db.close()
    scheduled_run = asyncio.run(run_scheduler_until(client, automation_id))
    assert scheduled_run.status == "awaiting_approval"
    assert asyncio.run(autopilot_service.process_due_automations()) == 0  # duplicate scheduler tick

    db = db_session(client)
    runs = db.scalars(select(AutopilotRun).where(AutopilotRun.automation_id == automation_id)).all()
    assert len(runs) == 1 and runs[0].status == "awaiting_approval"
    run_plan_id = runs[0].plan_id
    assert run_plan_id and run_plan_id != plan_id and runs[0].generated_count > 0
    posts = db.scalars(select(Post).where(Post.plan_id == run_plan_id)).all()
    assert posts and all(p.status == "draft" and p.approval_status == "pending" for p in posts)
    db.close()

    run_id = runs[0].id
    approved = client.post(f"/api/autopilot/automations/{automation_id}/runs/{run_id}/review", json={"approve": True}, headers=headers)
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "scheduled"
    db = db_session(client)
    assert db.scalar(select(func.count()).select_from(Post).where(Post.plan_id == run_plan_id, Post.status == "scheduled")) == len(posts)
    scheduled_post = db.scalars(select(Post).where(Post.plan_id == run_plan_id)).first()
    user = db.get(User, scheduled_post.user_id)
    for platform in ("instagram", "facebook"):
        db.add(SocialAccount(user_id=user.id, platform=platform, access_token=f"safe-{platform}-token", account_id=f"test-{platform}-account", status="connected", scopes="instagram_content_publish pages_manage_posts"))
    db.commit()
    db.close()

    # Publishing test uses a fake adapter; no real platform API can be called.
    class FakePublisher:
        async def publish(self, **kwargs):
            return SimpleNamespace(success=True, external_id="test-external-id", error=None)

    monkeypatch.setattr("app.services.scheduler.get_publisher", lambda *args, **kwargs: FakePublisher())
    db = db_session(client)
    scheduled_post = db.get(Post, scheduled_post.id)
    asyncio.run(publish_post(db, scheduled_post))
    assert scheduled_post.status == "published"
    assert db.scalar(select(func.count()).select_from(AutopilotActivity).where(AutopilotActivity.automation_id == automation_id, AutopilotActivity.event_type == "post_published")) == 1
    db.close()

    # Pause blocks due work; resume starts a new cycle; stop is terminal.
    assert client.post(f"/api/autopilot/automations/{automation_id}/pause", headers=headers).json()["status"] == "paused"
    assert asyncio.run(autopilot_service.process_due_automations()) == 0
    resumed = client.post(f"/api/autopilot/automations/{automation_id}/resume", headers=headers)
    assert resumed.status_code == 200 and resumed.json()["status"] == "active"
    db = db_session(client); row = db.get(AutopilotAutomation, automation_id); row.next_run_at = utcnow() - timedelta(seconds=1); db.commit(); db.close()
    assert asyncio.run(autopilot_service.process_due_automations()) == 1
    db = db_session(client)
    assert db.scalar(select(func.count()).select_from(AutopilotRun).where(AutopilotRun.automation_id == automation_id)) == 2
    second_run = db.scalars(select(AutopilotRun).where(AutopilotRun.automation_id == automation_id).order_by(AutopilotRun.id.desc())).first()
    db.close()
    # Existing Planner approval remains a supported path and updates the
    # Autopilot run/activity state instead of leaving a stale review badge.
    planner_approved = client.post(f"/api/planner/{second_run.plan_id}/approve", json={"all": True}, headers=headers)
    assert planner_approved.status_code == 200, planner_approved.text
    db = db_session(client); assert db.get(AutopilotRun, second_run.id).status == "scheduled"; db.close()
    assert client.post(f"/api/autopilot/automations/{automation_id}/stop", headers=headers).json()["status"] == "stopped"
    assert asyncio.run(autopilot_service.process_due_automations()) == 0


def test_autopilot_retry_after_generation_failure_and_reject_batch(autopilot_client, monkeypatch):
    client = autopilot_client
    headers = auth(client, "autopilot-retry@example.com")
    monkeypatch.setattr("app.services.agent.service.strategy.generate_strategy", strategy_result)
    monkeypatch.setattr("app.services.autopilot.strategy.generate_strategy", strategy_result)
    monkeypatch.setattr("app.services.planner.runner.generate_posts", fake_generate_posts)
    session = client.post("/api/agent/sessions", json={"module": "autopilot"}, headers=headers).json()
    created = client.post(f"/api/agent/sessions/{session['id']}/messages", json={"content": "Create an Instagram automation for three posts per week and focus on engagement."}, headers=headers).json()
    automation_id = created["action"]["result"]["automation_id"]
    assert client.post(f"/api/autopilot/automations/{automation_id}/activate", json={"auto_publish": False}, headers=headers).status_code == 200
    db = db_session(client); row = db.get(AutopilotAutomation, automation_id); row.next_run_at = utcnow() - timedelta(seconds=1); db.commit(); db.close()

    real_runner = planner_runner.run_generation
    calls = {"count": 0}
    async def flaky_runner(plan_id, with_images=False, continue_check=None):
        calls["count"] += 1
        if calls["count"] == 1:
            raise RuntimeError("fixture generation outage")
        await real_runner(plan_id, with_images=with_images)

    monkeypatch.setattr("app.services.autopilot.run_generation", flaky_runner)
    assert asyncio.run(autopilot_service.process_due_automations()) == 1
    db = db_session(client); run = db.scalars(select(AutopilotRun).where(AutopilotRun.automation_id == automation_id)).one(); assert run.status == "failed" and "fixture generation outage" in run.error; row = db.get(AutopilotAutomation, automation_id); row.next_run_at = utcnow() - timedelta(seconds=1); db.commit(); db.close()
    assert asyncio.run(autopilot_service.process_due_automations()) == 1
    assert asyncio.run(autopilot_service.process_due_automations()) == 0
    db = db_session(client); run = db.scalars(select(AutopilotRun).where(AutopilotRun.automation_id == automation_id)).one(); assert run.attempts == 2 and run.status == "awaiting_approval"; db.close()
    rejected = client.post(f"/api/autopilot/automations/{automation_id}/runs/{run.id}/review", json={"approve": False}, headers=headers)
    assert rejected.status_code == 200 and rejected.json()["status"] == "rejected"
    db = db_session(client); assert db.scalar(select(func.count()).select_from(AutopilotActivity).where(AutopilotActivity.automation_id == automation_id, AutopilotActivity.event_type == "execution_failed")) == 1; db.close()


def test_auto_publish_requires_explicit_opt_in_and_live_connected_permissions(autopilot_client, monkeypatch):
    client = autopilot_client
    headers = auth(client, "autopilot-permissions@example.com")
    monkeypatch.setattr("app.services.agent.service.strategy.generate_strategy", strategy_result)
    session = client.post("/api/agent/sessions", json={"module": "autopilot"}, headers=headers).json()
    created = client.post(f"/api/agent/sessions/{session['id']}/messages", json={"content": "Create an Instagram automation for two posts per week."}, headers=headers).json()
    automation_id = created["action"]["result"]["automation_id"]
    blocked = client.post(f"/api/autopilot/automations/{automation_id}/activate", json={"auto_publish": True}, headers=headers)
    assert blocked.status_code == 409
    assert "Reconnect" in blocked.json()["detail"]
    db = db_session(client); row = db.get(AutopilotAutomation, automation_id); assert row.status == "draft" and row.auto_publish is False; db.close()

    # A connected test account plus explicit opt-in activates the permitted
    # path. The fake generation and publisher fixtures still prevent any live
    # platform publication.
    monkeypatch.setattr("app.services.planner.runner.generate_posts", fake_generate_posts)
    monkeypatch.setattr("app.services.autopilot.strategy.generate_strategy", strategy_result)
    db = db_session(client)
    user = db.scalars(select(User).where(User.email == "autopilot-permissions@example.com")).first()
    db.add(SocialAccount(user_id=user.id, platform="instagram", access_token="safe-test-token", account_id="test-account-id", status="connected", scopes="instagram_content_publish"))
    db.commit(); row = db.get(AutopilotAutomation, automation_id); db.close()
    enabled = client.post(f"/api/autopilot/automations/{automation_id}/activate", json={"auto_publish": True}, headers=headers)
    assert enabled.status_code == 200, enabled.text
    assert enabled.json()["auto_publish"] is True
    db = db_session(client); row = db.get(AutopilotAutomation, automation_id); row.next_run_at = utcnow() - timedelta(seconds=1); db.commit(); db.close()
    assert asyncio.run(autopilot_service.process_due_automations()) == 1
    db = db_session(client)
    posts = db.scalars(select(Post).where(Post.plan_id == created["action"]["result"]["plan_id"])).all()
    assert posts and all(post.status == "scheduled" and post.approval_status == "approved" for post in posts)
    due_post = posts[0]
    due_post.scheduled_time = utcnow() - timedelta(seconds=1)
    account = db.scalars(select(SocialAccount).where(SocialAccount.user_id == due_post.user_id, SocialAccount.platform == due_post.platform)).first()
    db.delete(account); db.commit()
    asyncio.run(publish_post(db, due_post))
    assert due_post.status == "failed" and "no longer connected" in due_post.error
    db.close()
