"""Database-backed scheduler/publisher safety tests; external publishers are fakes."""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import pytest
import httpx
from sqlalchemy import Column, Integer, create_engine, select, Table, MetaData
from sqlalchemy.orm import sessionmaker

import app.models  # noqa: F401
from app.core.timeutils import utcnow
from app.database import Base
from app.models.autopilot import AutopilotAutomation, AutopilotRun
from app.models.content_plan import ContentPlan
from app.models.post import Post
from app.models.social_account import SocialAccount
from app.models.user import User
from app.schemas.post import Platform, PostStatus
from app.services import autopilot, scheduler
from app.services.publisher import PublishResult


@pytest.fixture()
def db_factory(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{(tmp_path / 'scheduler.db').as_posix()}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    monkeypatch.setattr("app.services.scheduler.SessionLocal", factory)
    monkeypatch.setattr("app.services.autopilot.SessionLocal", factory)
    monkeypatch.setattr("app.services.planner.runner.SessionLocal", factory)
    yield factory
    engine.dispose()


def _user(db):
    user = User(email="scheduler@example.com", hashed_password="not-used")
    db.add(user); db.commit(); db.refresh(user)
    return user


def _post(db, user_id, *, status="scheduled", scheduled_time=None, plan_id=None):
    row = Post(user_id=user_id, platform="facebook", content="Safe test content", hashtags=[], status=status,
               scheduled_time=scheduled_time or utcnow() - timedelta(minutes=1), plan_id=plan_id)
    db.add(row); db.commit(); db.refresh(row)
    return row


def _automation(db, user_id, *, status="active", next_run_at=None):
    row = AutopilotAutomation(user_id=user_id, name="Test autopilot", instructions="Test only", status=status,
        platforms=["facebook"], goals=["engagement"], content_mix=["tips"], posts_per_week=3,
        duration_days=30, timezone="UTC", auto_publish=False, next_run_at=next_run_at)
    db.add(row); db.commit(); db.refresh(row)
    return row


def test_two_scheduler_processes_claim_a_due_post_once(db_factory, monkeypatch):
    db = db_factory(); user = _user(db); post = _post(db, user.id); post_id = post.id
    url = str(db.get_bind().url)
    calls = Table("fake_platform_calls", MetaData(), Column("id", Integer, primary_key=True), Column("post_id", Integer))
    calls.create(db.get_bind())
    db.close()
    worker = r'''import asyncio, sys, sqlalchemy as sa
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from app.services import scheduler
from app.services.publisher import PublishResult
url, post_id = sys.argv[1], int(sys.argv[2])
engine = create_engine(url, connect_args={"check_same_thread": False})
factory = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
scheduler.SessionLocal = factory
class FakePublisher:
    async def publish(self, **kwargs):
        calls = sa.Table("fake_platform_calls", sa.MetaData(), autoload_with=engine)
        with engine.begin() as conn:
            conn.execute(sa.insert(calls).values(post_id=post_id))
        await asyncio.sleep(0.1)
        return PublishResult(success=True, external_id="fake-external-id")
scheduler.get_publisher = lambda *args, **kwargs: FakePublisher()
asyncio.run(scheduler.process_due_posts())
engine.dispose()
'''
    root = Path(__file__).resolve().parents[1]
    command = [sys.executable, "-c", worker, url, str(post_id)]
    first = subprocess.Popen(command, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    second = subprocess.Popen(command, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    out1, err1 = first.communicate(timeout=30)
    out2, err2 = second.communicate(timeout=30)
    assert first.returncode == 0, err1 or out1
    assert second.returncode == 0, err2 or out2
    db = db_factory(); saved = db.get(Post, post_id)
    call_count = db.execute(select(calls.c.id)).all()
    assert len(call_count) == 1
    assert saved.status == PostStatus.published.value
    assert saved.publish_attempts == 1
    db.close()


def test_concurrent_autopilot_processes_create_one_run(db_factory):
    db = db_factory(); user = _user(db)
    automation = _automation(db, user.id, next_run_at=utcnow() - timedelta(seconds=1)); automation_id = automation.id
    url = str(db.get_bind().url)
    calls = Table("fake_autopilot_calls", MetaData(), Column("id", Integer, primary_key=True), Column("run_id", Integer))
    calls.create(db.get_bind())
    db.close()
    worker = r'''import asyncio, sys, sqlalchemy as sa
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from app.services import autopilot
url = sys.argv[1]
engine = create_engine(url, connect_args={"check_same_thread": False})
factory = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
autopilot.SessionLocal = factory
async def fake_execute(run_id, lease_token):
    calls = sa.Table("fake_autopilot_calls", sa.MetaData(), autoload_with=engine)
    with engine.begin() as conn:
        conn.execute(sa.insert(calls).values(run_id=run_id))
    await asyncio.sleep(0.1)
autopilot._execute_run = fake_execute
asyncio.run(autopilot.process_due_automations())
engine.dispose()
'''
    root = Path(__file__).resolve().parents[1]
    command = [sys.executable, "-c", worker, url]
    env = {
        **os.environ,
        "AUTOPILOT_ENABLED": "true",
        "FEATURE_ALLOWED_USER_IDS": "*",
    }
    first = subprocess.Popen(command, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
    second = subprocess.Popen(command, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
    out1, err1 = first.communicate(timeout=30)
    out2, err2 = second.communicate(timeout=30)
    assert first.returncode == 0, err1 or out1
    assert second.returncode == 0, err2 or out2
    db = db_factory()
    runs = list(db.scalars(select(AutopilotRun).where(AutopilotRun.automation_id == automation_id)).all())
    call_count = db.execute(select(calls.c.id)).all()
    assert len(call_count) == 1
    assert len(runs) == 1
    assert runs[0].lease_token
    db.close()


def test_stale_publishing_claim_recovers_as_uncertain_without_auto_retry(db_factory, monkeypatch):
    db = db_factory(); user = _user(db)
    post = _post(db, user.id, status="publishing", scheduled_time=utcnow() - timedelta(hours=1))
    post.publishing_started_at = utcnow() - timedelta(minutes=20); post.publish_attempts = 1
    post_id = post.id; db.commit(); db.close()
    assert scheduler.recover_stale_publications(now=utcnow()) == 1
    calls = []
    monkeypatch.setattr(scheduler, "get_publisher", lambda *args, **kwargs: calls.append(1))
    asyncio.run(scheduler.process_due_posts())
    db = db_factory(); saved = db.get(Post, post_id)
    assert saved.status == "failed"
    assert saved.publish_outcome_uncertain is True
    assert "outcome is unknown" in saved.error
    assert "before retrying" in saved.error
    assert saved.publish_attempts == 1
    assert calls == []
    db.close()


def test_interrupted_autopilot_run_is_fenced_and_not_retried_over_a_stale_worker(db_factory, monkeypatch):
    db = db_factory(); user = _user(db)
    automation = _automation(db, user.id, next_run_at=utcnow() + timedelta(days=20))
    run = AutopilotRun(automation_id=automation.id, scheduled_for=utcnow() - timedelta(minutes=20),
        status="running", attempts=1, lease_token="old-worker-token", started_at=utcnow() - timedelta(minutes=20))
    db.add(run); db.commit(); run_id = run.id; old_token = run.lease_token; db.close()
    invoked = []
    monkeypatch.setattr(autopilot, "_create_run_plan", lambda *args, **kwargs: invoked.append("plan"))
    assert asyncio.run(autopilot.process_due_automations()) == 0
    asyncio.run(autopilot._execute_run(run_id, old_token))
    db = db_factory(); saved = db.get(AutopilotRun, run_id)
    assert saved.status == "interrupted"
    assert saved.lease_token is None
    assert "held to avoid overlapping" in saved.error
    assert invoked == []
    db.close()


def test_pause_preserves_posts_already_scheduled_but_cancels_inflight_generation(db_factory):
    db = db_factory(); user = _user(db); automation = _automation(db, user.id)
    plan = ContentPlan(user_id=user.id, name="Already approved", source="autopilot", duration_days=30,
        frequency="custom", posts_per_week=3, platforms=["facebook"], goals=[], content_mix=[],
        timezone="UTC", auto_mode=False, topics=[], status="scheduled")
    db.add(plan); db.flush()
    run = AutopilotRun(automation_id=automation.id, scheduled_for=utcnow(), plan_id=plan.id, status="scheduled", attempts=1)
    db.add(run); db.flush()
    post = _post(db, user.id, plan_id=plan.id)
    running = AutopilotRun(automation_id=automation.id, scheduled_for=utcnow() + timedelta(seconds=1), status="running", attempts=1, lease_token="active-lease")
    db.add(running); db.commit()
    result = autopilot.pause(db, automation)
    db.refresh(post); db.refresh(run); db.refresh(running)
    assert result.status == "paused"
    assert post.status == "scheduled"
    assert run.status == "scheduled"
    assert running.status == "cancelled"
    db.close()


def test_stop_cancels_pending_automation_runs_and_future_posts(db_factory):
    db = db_factory(); user = _user(db); automation = _automation(db, user.id)
    plan = ContentPlan(user_id=user.id, name="Pending plan", source="autopilot", duration_days=30,
        frequency="custom", posts_per_week=3, platforms=["facebook"], goals=[], content_mix=[],
        timezone="UTC", auto_mode=False, topics=[], status="scheduled")
    db.add(plan); db.flush()
    run = AutopilotRun(automation_id=automation.id, scheduled_for=utcnow(), plan_id=plan.id, status="awaiting_approval", attempts=1)
    db.add(run); db.flush()
    queued = _post(db, user.id, status="scheduled", plan_id=plan.id)
    pending = _post(db, user.id, status="draft", plan_id=plan.id)
    autopilot.stop(db, automation)
    db.refresh(run); db.refresh(queued); db.refresh(pending)
    assert automation.status == "stopped"
    assert run.status == "cancelled"
    assert queued.status == "draft" and queued.scheduled_time is None and queued.approval_status == "cancelled"
    assert pending.status == "draft" and pending.approval_status == "cancelled"
    db.close()


def test_timeout_is_not_automatically_retried_and_explicit_retry_is_counted(db_factory, monkeypatch):
    db = db_factory(); user = _user(db); post = _post(db, user.id, status="draft"); post_id = post.id; db.close()
    attempts = 0

    class TimeoutThenSuccess:
        async def publish(self, **kwargs):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise TimeoutError("fixture timeout")
            return PublishResult(success=True, external_id="explicit-retry-id")

    monkeypatch.setattr(scheduler, "get_publisher", lambda *args, **kwargs: TimeoutThenSuccess())
    db = db_factory(); row = db.get(Post, post_id)
    first = asyncio.run(scheduler.publish_post(db, row))
    assert first.status == "failed"
    assert "may have accepted" in first.error
    assert first.publish_outcome_uncertain is True
    # The scheduler only selects status=scheduled, so retry occurs only after
    # an explicit user publish-now request on this failed post.
    assert asyncio.run(scheduler.process_due_posts()) == 0
    with pytest.raises(Exception, match="outcome is unknown"):
        asyncio.run(scheduler.publish_post(db, first))
    retry = asyncio.run(scheduler.publish_post(db, first, confirm_uncertain=True))
    assert retry.status == "published"
    assert retry.publish_attempts == 2
    assert attempts == 2
    db.close()


def test_expired_account_is_blocked_and_simulated_success_is_not_published(db_factory, monkeypatch):
    db = db_factory(); user = _user(db)
    account = SocialAccount(user_id=user.id, platform="facebook", access_token="test-token", account_id="page",
        status="connected", token_expires_at=utcnow() - timedelta(minutes=1), scopes="pages_manage_posts")
    db.add(account); db.commit()
    post = _post(db, user.id, status="draft"); post_id = post.id
    calls = []
    monkeypatch.setattr(scheduler, "get_publisher", lambda *args, **kwargs: calls.append(1))
    expired = asyncio.run(scheduler.publish_post(db, post))
    assert expired.status == "failed" and "token_expired" in expired.error
    assert calls == []
    db.delete(account); db.commit()
    simulated_post = _post(db, user.id, status="draft")
    monkeypatch.setattr(scheduler, "get_publisher", lambda *args, **kwargs: __import__("app.services.publisher.simulated", fromlist=["SimulatedPublisher"]).SimulatedPublisher(Platform.facebook))
    simulated = asyncio.run(scheduler.publish_post(db, simulated_post))
    assert simulated.status == "simulated"
    assert simulated.published_time is None
    assert "No social media platform received" in simulated.error
    assert simulated.external_id.startswith("sim_facebook_")
    db.close()


def test_expired_refreshable_account_is_refreshed_before_real_publish(db_factory, monkeypatch):
    db = db_factory(); user = _user(db)
    account = SocialAccount(user_id=user.id, platform="pinterest", access_token="expired-token", account_id="board",
        status="connected", token_expires_at=utcnow() - timedelta(minutes=1),
        scopes="boards:read boards:write pins:read pins:write")
    db.add(account); db.commit()
    post = _post(db, user.id, status="draft"); post.platform = "pinterest"; db.commit()
    refreshed = []
    async def fake_refresh(session, row):
        refreshed.append(row.id)
        row.access_token = "fresh-token"
        row.token_expires_at = utcnow() + timedelta(days=1)
        row.status = "connected"
        session.commit()
        return row
    class RealPublisher:
        async def publish(self, **kwargs):
            assert account.access_token == "fresh-token"
            return PublishResult(success=True, external_id="real-pin-id")
    monkeypatch.setattr(scheduler, "refresh_tokens", fake_refresh)
    monkeypatch.setattr(scheduler, "get_publisher", lambda *args, **kwargs: RealPublisher())
    result = asyncio.run(scheduler.publish_post(db, post))
    assert refreshed == [account.id]
    assert result.status == "published" and result.external_id == "real-pin-id"
    db.close()


def test_missing_required_scope_blocks_publisher_call(db_factory, monkeypatch):
    db = db_factory(); user = _user(db)
    account = SocialAccount(user_id=user.id, platform="pinterest", access_token="test-token", account_id="board",
        status="connected", scopes="user_accounts:read")
    db.add(account); db.commit()
    post = _post(db, user.id, status="draft")
    post.platform = "pinterest"
    db.commit()
    calls = []
    monkeypatch.setattr(scheduler, "get_publisher", lambda *args, **kwargs: calls.append(1))
    result = asyncio.run(scheduler.publish_post(db, post))
    assert result.status == "failed"
    assert "missing publishing permissions" in result.error
    assert calls == []
    db.close()


@pytest.mark.parametrize("client", ["x", "linkedin"])
def test_non_idempotent_platform_post_is_not_retried_after_server_error(monkeypatch, client):
    calls = []

    class ServerErrorClient:
        def __init__(self, *args, **kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *args): return False
        async def request(self, *args, **kwargs):
            calls.append(1)
            return httpx.Response(500, json={"message": "temporary server error"})

    monkeypatch.setattr(httpx, "AsyncClient", ServerErrorClient)
    if client == "x":
        from app.services.social import x_api
        async def invoke():
            with pytest.raises(x_api.XAPIError):
                await x_api._request("POST", "tweets", access_token="test-token", json={"text": "test"})
    else:
        from app.services.social import linkedin_api
        async def invoke():
            with pytest.raises(linkedin_api.LinkedInAPIError):
                await linkedin_api._send("POST", "posts", access_token="test-token", json={"commentary": "test"})
    asyncio.run(invoke())
    assert calls == [1]


def test_revoked_permissions_return_failure_without_scheduler_retry(db_factory, monkeypatch):
    db = db_factory(); user = _user(db)
    account = SocialAccount(user_id=user.id, platform="pinterest", access_token="test-token", account_id="board",
        status="connected", scopes="boards:read boards:write pins:read pins:write")
    db.add(account); db.commit()
    post = _post(db, user.id, status="scheduled")
    post.platform = "pinterest"; db.commit(); post_id = post.id
    calls = []

    class RevokedPublisher:
        async def publish(self, **kwargs):
            calls.append(1)
            return PublishResult(success=False, error="Pinterest rejected this request: permissions revoked")

    monkeypatch.setattr(scheduler, "get_publisher", lambda *args, **kwargs: RevokedPublisher())
    result = asyncio.run(scheduler.publish_post(db, post))
    assert result.status == "failed"
    assert "permissions revoked" in result.error
    assert asyncio.run(scheduler.process_due_posts()) == 0
    assert calls == [1]
    db.close()
