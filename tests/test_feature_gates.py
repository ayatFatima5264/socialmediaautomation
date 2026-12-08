"""Feature-gate regression coverage: fail closed, route contract, and caps."""
from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

import app.models  # noqa: F401
from app.config import Settings, settings
from app.core.feature_gates import FEATURES, FeatureDisabled, allowed, require_agent_tool
from app.core.timeutils import utcnow
from app.database import Base, get_db
from app.main import app
from app.models.analytics import AnalyticsSyncRun
from app.models.autopilot import AutopilotAutomation, AutopilotRun
from app.models.content_plan import ContentPlan
from app.models.post import Post
from app.models.social_account import SocialAccount
from app.models.user import User
from app.services.analytics import service as analytics_service
from app.services import autopilot as autopilot_service
from app.services.autopilot import _apply_auto_publish_caps

PASSWORD = "correct-horse-battery"


@pytest.fixture()
def gate_session_factory(tmp_path):
    engine = create_engine(
        f"sqlite:///{(tmp_path / 'gates.db').as_posix()}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    yield factory
    engine.dispose()


@pytest.fixture()
def gate_client(gate_session_factory):
    def override_get_db():
        db = gate_session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    yield TestClient(app)
    app.dependency_overrides.clear()


def _register(client, email="gates@example.com"):
    client.post(
        "/auth/register",
        json={"email": email, "password": PASSWORD, "full_name": "Gates"},
    )
    token = client.post(
        "/auth/login",
        data={"username": email, "password": PASSWORD},
    ).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _user(factory, email="gates@example.com") -> User:
    db = factory()
    try:
        return db.scalar(select(User).where(User.email == email))
    finally:
        db.close()


def test_production_defaults_are_disabled():
    """Declared defaults must stay off so a fresh deployment fails closed.

    The autouse ``enable_feature_gates`` fixture forces the settings *instance*
    on for the rest of the suite, which would hide a regression in the real
    production defaults. Asserting the class field defaults directly keeps the
    shipped posture covered instead of masked by that fixture.
    """
    fields = Settings.model_fields
    for feature in FEATURES:
        assert fields[f"{feature}_enabled"].default is False, f"{feature} must default to disabled"
    assert fields["feature_allowed_user_ids"].default == ""
    assert fields["agent_allowed_tools"].default == ""


def test_empty_feature_allowlist_fails_closed(gate_client, monkeypatch):
    """An enabled feature with an empty allowlist allows nobody."""
    headers = _register(gate_client)
    monkeypatch.setattr(settings, "analytics_enabled", True)
    monkeypatch.setattr(settings, "feature_allowed_user_ids", "")
    assert allowed("analytics", 1) is False
    response = gate_client.get("/api/analytics/status", headers=headers)
    assert response.status_code == 503
    assert response.json() == {"error": "feature_disabled", "feature": "analytics"}


def test_disabled_feature_returns_exact_503_contract(gate_client, gate_session_factory, monkeypatch):
    headers = _register(gate_client)
    user = _user(gate_session_factory)
    monkeypatch.setattr(settings, "analytics_enabled", False)
    response = gate_client.get("/api/analytics/status", headers=headers)
    assert response.status_code == 503
    assert response.json() == {"error": "feature_disabled", "feature": "analytics"}

    monkeypatch.setattr(settings, "analytics_enabled", True)
    monkeypatch.setattr(settings, "feature_allowed_user_ids", str(user.id + 1000))
    response = gate_client.get("/api/analytics/status", headers=headers)
    assert response.status_code == 503
    assert response.json()["feature"] == "analytics"


def test_allowlisted_user_sees_and_reaches_feature(gate_client, gate_session_factory, monkeypatch):
    headers = _register(gate_client)
    user = _user(gate_session_factory)
    monkeypatch.setattr(settings, "feature_allowed_user_ids", str(user.id))

    payload = gate_client.get("/api/features", headers=headers)
    assert payload.status_code == 200
    assert payload.json()["features"]["analytics"] is True
    assert gate_client.get("/api/analytics/status", headers=headers).status_code == 200


def test_anonymous_generator_is_denied_without_test_sentinel(gate_client, gate_session_factory, monkeypatch):
    _register(gate_client)
    user = _user(gate_session_factory)
    monkeypatch.setattr(settings, "feature_allowed_user_ids", str(user.id))
    blocked = gate_client.get("/api/meta")
    assert blocked.status_code == 503
    assert blocked.json() == {"error": "feature_disabled", "feature": "generator"}

    monkeypatch.setattr(settings, "feature_allowed_user_ids", "*")
    assert gate_client.get("/api/meta").status_code == 200


def test_analytics_disabled_writes_no_sync_rows(gate_session_factory, gate_client, monkeypatch):
    _register(gate_client)
    user = _user(gate_session_factory)
    db = gate_session_factory()
    try:
        db.add(
            SocialAccount(
                user_id=user.id,
                platform="instagram",
                access_token="safe-test-token",
                account_id="gate-account",
                status="connected",
                scopes="instagram_content_publish",
            )
        )
        db.commit()
        monkeypatch.setattr(settings, "analytics_enabled", False)
        results = asyncio.run(analytics_service.sync_user(db, user.id))
        assert results == []
        assert db.scalar(select(func.count()).select_from(AnalyticsSyncRun)) == 0
    finally:
        db.close()


def test_autopilot_disabled_claims_nothing(gate_session_factory, gate_client, monkeypatch):
    _register(gate_client)
    user = _user(gate_session_factory)
    db = gate_session_factory()
    try:
        db.add(
            AutopilotAutomation(
                user_id=user.id,
                name="Gate test",
                instructions="test",
                status="active",
                platforms=["instagram"],
                goals=["engagement"],
                content_mix=["Educational"],
                next_run_at=utcnow() - timedelta(seconds=1),
            )
        )
        db.commit()
    finally:
        db.close()

    monkeypatch.setattr("app.services.autopilot.SessionLocal", gate_session_factory)
    monkeypatch.setattr(settings, "autopilot_enabled", False)
    assert asyncio.run(autopilot_service.process_due_automations()) == 0
    db = gate_session_factory()
    try:
        assert db.scalar(select(func.count()).select_from(AutopilotRun)) == 0
    finally:
        db.close()


def test_agent_tools_and_features_fail_closed(gate_session_factory, gate_client, monkeypatch):
    _register(gate_client)
    user = _user(gate_session_factory)
    monkeypatch.setattr(settings, "agent_allowed_tools", "")
    with pytest.raises(HTTPException) as exc:
        require_agent_tool("get_context", user.id)
    assert exc.value.status_code == 403

    monkeypatch.setattr(settings, "agent_allowed_tools", "*")
    monkeypatch.setattr(settings, "planner_enabled", False)
    with pytest.raises(FeatureDisabled) as exc:
        require_agent_tool("create_content_plan", user.id)
    assert exc.value.feature == "planner"


def test_autopilot_caps_hold_excess_for_review(gate_session_factory, gate_client, monkeypatch):
    _register(gate_client)
    user = _user(gate_session_factory)
    db = gate_session_factory()
    try:
        plan = ContentPlan(user_id=user.id, name="Caps", platforms=["instagram"])
        db.add(plan)
        db.flush()
        automation = AutopilotAutomation(
            user_id=user.id,
            name="Caps",
            instructions="test",
            status="active",
            platforms=["instagram"],
            auto_publish=True,
        )
        db.add(automation)
        db.flush()
        start = utcnow()
        posts = [
            Post(
                user_id=user.id,
                plan_id=plan.id,
                platform="instagram",
                content=f"post {index}",
                status="draft",
                scheduled_time=start + timedelta(minutes=index),
            )
            for index in range(3)
        ]
        db.add_all(posts)
        db.commit()
        monkeypatch.setattr(settings, "autopilot_max_auto_publish_per_run", 1)
        monkeypatch.setattr(settings, "autopilot_max_auto_publish_per_day", 1)
        scheduled, held = _apply_auto_publish_caps(db, automation, plan, posts)
        assert len(scheduled) == 1 and len(held) == 2
        assert all(post.status == "draft" and post.approval_status == "pending" for post in held)
    finally:
        db.close()


def test_migration_failure_is_fatal(monkeypatch):
    import app.database as database

    def boom(*args, **kwargs):
        raise RuntimeError("migration boom")

    monkeypatch.setattr("alembic.command.upgrade", boom)
    with pytest.raises(RuntimeError, match="migration boom"):
        database.run_migrations()
