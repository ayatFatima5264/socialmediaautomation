"""Database-backed Autopilot lifecycle and recurring plan execution."""
from __future__ import annotations

import asyncio
import logging
import secrets
from datetime import timedelta

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.config import settings
from app.core.feature_gates import allowed
from app.core.timeutils import utcnow
from app.database import SessionLocal
from app.models.autopilot import AutopilotActivity, AutopilotAutomation, AutopilotRun
from app.models.content_plan import ContentPlan
from app.models.post import Post
from app.models.social_account import SocialAccount
from app.models.user import User
from app.schemas.post import Platform, PostStatus
from app.schemas.social_account import AccountStatus
from app.services.planner import scheduling, signals, strategy
from app.services.planner.runner import run_generation
from app.services.social_accounts.service import effective_status, missing_required_scopes

logger = logging.getLogger(__name__)
MAX_ATTEMPTS = 3
RETRY_DELAY = timedelta(minutes=5)


def add_activity(db: Session, automation: AutopilotAutomation, event_type: str, message: str, *, run: AutopilotRun | None = None, details: dict | None = None, error: str | None = None) -> AutopilotActivity:
    row = AutopilotActivity(automation_id=automation.id, user_id=automation.user_id, run_id=run.id if run else None, event_type=event_type, message=message, details=details or {}, error=error)
    db.add(row)
    return row


def _read_automation(db: Session, automation: AutopilotAutomation) -> dict:
    runs = db.scalars(select(AutopilotRun).where(AutopilotRun.automation_id == automation.id).order_by(AutopilotRun.started_at.desc()).limit(10)).all()
    activities = db.scalars(select(AutopilotActivity).where(AutopilotActivity.automation_id == automation.id).order_by(AutopilotActivity.created_at.desc()).limit(50)).all()
    return {
        "id": automation.id, "user_id": automation.user_id, "preview_plan_id": automation.preview_plan_id,
        "name": automation.name, "instructions": automation.instructions, "status": automation.status,
        "platforms": automation.platforms, "goals": automation.goals, "content_mix": automation.content_mix,
        "posts_per_week": automation.posts_per_week, "duration_days": automation.duration_days,
        "timezone": automation.timezone, "auto_publish": automation.auto_publish,
        "next_run_at": automation.next_run_at, "last_run_at": automation.last_run_at,
        "approved_at": automation.approved_at, "stopped_at": automation.stopped_at,
        "created_at": automation.created_at,
        "runs": [{"id": r.id, "scheduled_for": r.scheduled_for, "plan_id": r.plan_id, "status": r.status, "attempts": r.attempts, "generated_count": r.generated_count, "error": r.error, "started_at": r.started_at, "completed_at": r.completed_at} for r in runs],
        "activities": [{"id": a.id, "run_id": a.run_id, "event_type": a.event_type, "message": a.message, "details": a.details, "error": a.error, "created_at": a.created_at} for a in activities],
    }


def owned_automation(db: Session, automation_id: int, user: User) -> AutopilotAutomation:
    automation = db.get(AutopilotAutomation, automation_id)
    if automation is None or automation.user_id != user.id:
        raise HTTPException(status_code=404, detail="Autopilot automation not found")
    return automation


def list_automations(db: Session, user: User) -> list[dict]:
    rows = db.scalars(select(AutopilotAutomation).where(AutopilotAutomation.user_id == user.id).order_by(AutopilotAutomation.created_at.desc())).all()
    return [_read_automation(db, row) for row in rows]


def read_automation(db: Session, automation: AutopilotAutomation) -> dict:
    return _read_automation(db, automation)


def create_draft_from_plan(db: Session, user: User, plan: ContentPlan, instructions: str) -> AutopilotAutomation:
    row = AutopilotAutomation(
        user_id=user.id, preview_plan_id=plan.id, name=plan.name, instructions=instructions[:2000], status="draft",
        platforms=plan.platforms, goals=plan.goals, content_mix=plan.content_mix,
        posts_per_week=plan.posts_per_week, duration_days=plan.duration_days,
        timezone=plan.timezone, auto_publish=False,
    )
    db.add(row); db.flush()
    add_activity(db, row, "configuration_prepared", "Prepared a draft automation configuration for review.", details={"plan_id": plan.id, "theme": plan.theme, "summary": plan.summary, "platforms": plan.platforms, "posts_per_week": plan.posts_per_week, "duration_days": plan.duration_days, "auto_publish": False})
    db.commit(); db.refresh(row)
    return row


def update_automation(db: Session, automation: AutopilotAutomation, changes: dict) -> AutopilotAutomation:
    if automation.status not in {"draft", "paused"}:
        raise HTTPException(status_code=409, detail="Pause the automation before changing its rules")
    allowed = {"name", "instructions", "platforms", "goals", "content_mix", "posts_per_week", "duration_days", "timezone", "auto_publish"}
    changed: dict = {}
    before = {key: getattr(automation, key) for key in allowed}
    try:
        for key, value in changes.items():
            if key in allowed and value is not None:
                if key == "platforms":
                    try:
                        if isinstance(value, str):
                            value = [item.strip() for item in value.split(",") if item.strip()]
                        value = list(dict.fromkeys(Platform(str(platform).lower()).value for platform in value))
                    except (TypeError, ValueError) as exc:
                        raise HTTPException(status_code=422, detail="One or more requested platforms are not supported") from exc
                elif key in {"goals", "content_mix"}:
                    if isinstance(value, str):
                        value = [item.strip() for item in value.split(",") if item.strip()]
                    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
                        raise HTTPException(status_code=422, detail=f"{key.replace('_', ' ').capitalize()} must be a list of text values")
                elif key in {"posts_per_week", "duration_days"}:
                    try:
                        value = int(value)
                    except (TypeError, ValueError) as exc:
                        raise HTTPException(status_code=422, detail=f"{key.replace('_', ' ').capitalize()} must be a number") from exc
                setattr(automation, key, value)
                changed[key] = value
        if not automation.platforms:
            raise HTTPException(status_code=422, detail="Choose at least one platform")
        if not 1 <= automation.posts_per_week <= 7 or not 7 <= automation.duration_days <= 31:
            raise HTTPException(status_code=422, detail="Posting frequency must be 1–7 per week and plan length 7–31 days")
        if automation.auto_publish:
            _require_connected_accounts(db, automation)
    except Exception:
        for key, value in before.items():
            setattr(automation, key, value)
        raise
    strategy_fields = {"instructions", "platforms", "goals", "content_mix", "posts_per_week", "duration_days"}
    refresh_strategy = bool(strategy_fields.intersection(changed))
    if refresh_strategy:
        automation.preview_plan_id = None
    add_activity(db, automation, "configuration_updated", "Updated automation rules; the strategy preview will be rebuilt for these settings.", details={"changed": {key: value for key, value in changed.items() if key != "instructions"}, "strategy_refresh_required": refresh_strategy, "auto_publish": automation.auto_publish})
    db.commit()
    db.refresh(automation)
    return automation


def _require_connected_accounts(db: Session, automation: AutopilotAutomation) -> None:
    accounts = db.scalars(select(SocialAccount).where(SocialAccount.user_id == automation.user_id, SocialAccount.platform.in_(automation.platforms))).all()
    valid = {a.platform for a in accounts if effective_status(a) == AccountStatus.connected}
    missing = sorted(set(automation.platforms) - valid)
    if missing:
        raise HTTPException(status_code=409, detail=f"Reconnect these accounts before enabling auto-publishing: {', '.join(missing)}")
    scope_gaps = {a.platform: missing_required_scopes(a) for a in accounts if a.platform in automation.platforms}
    scope_gaps = {platform: scopes for platform, scopes in scope_gaps.items() if scopes}
    if scope_gaps:
        detail = "; ".join(f"{platform}: {', '.join(scopes)}" for platform, scopes in scope_gaps.items())
        raise HTTPException(status_code=409, detail=f"Reconnect accounts to grant publishing permissions: {detail}")


def activate(db: Session, automation: AutopilotAutomation, *, auto_publish: bool | None = None) -> AutopilotAutomation:
    if automation.status not in {"draft", "paused"}:
        raise HTTPException(status_code=409, detail=f"Automation cannot be activated from {automation.status}")
    requested_auto_publish = automation.auto_publish if auto_publish is None else bool(auto_publish)
    if not automation.platforms:
        raise HTTPException(status_code=422, detail="Automation needs at least one platform")
    if requested_auto_publish:
        _require_connected_accounts(db, automation)
    now = utcnow()
    automation.auto_publish = requested_auto_publish
    automation.status = "active"
    automation.approved_at = now
    automation.stopped_at = None
    automation.next_run_at = now
    add_activity(db, automation, "automation_started", "Automation configuration approved and activated.", details={"auto_publish": automation.auto_publish, "platforms": automation.platforms, "posts_per_week": automation.posts_per_week})
    db.commit()
    db.refresh(automation)
    return automation


def pause(db: Session, automation: AutopilotAutomation) -> AutopilotAutomation:
    if automation.status != "active":
        raise HTTPException(status_code=409, detail="Only an active automation can be paused")
    automation.status = "paused"
    automation.next_run_at = None
    cancelled = db.execute(update(AutopilotRun).where(
        AutopilotRun.automation_id == automation.id,
        AutopilotRun.status == "running",
    ).values(status="cancelled", completed_at=utcnow(), lease_token=None,
             error="Cancelled because the automation was paused."))
    add_activity(db, automation, "automation_paused", "Automation paused. Already scheduled posts will still publish; no new runs will start.", details={"inflight_runs_cancelled": cancelled.rowcount or 0, "scheduled_posts_continue": True})
    db.commit(); db.refresh(automation)
    return automation


def resume(db: Session, automation: AutopilotAutomation) -> AutopilotAutomation:
    if automation.status != "paused":
        raise HTTPException(status_code=409, detail="Only a paused automation can be resumed")
    if automation.auto_publish:
        _require_connected_accounts(db, automation)
    automation.status = "active"
    automation.next_run_at = utcnow()
    add_activity(db, automation, "automation_resumed", "Automation resumed by the user.")
    db.commit(); db.refresh(automation)
    return automation


def stop(db: Session, automation: AutopilotAutomation) -> AutopilotAutomation:
    if automation.status == "stopped":
        return automation
    automation.status = "stopped"
    automation.next_run_at = None
    automation.stopped_at = utcnow()
    runs = db.scalars(select(AutopilotRun).where(
        AutopilotRun.automation_id == automation.id,
        AutopilotRun.status.in_(["running", "awaiting_approval", "scheduled"]),
    )).all()
    plan_ids = [row.plan_id for row in runs if row.plan_id]
    post_ids: list[int] = []
    if plan_ids:
        pending_posts = db.scalars(select(Post).where(
            Post.plan_id.in_(plan_ids),
            Post.user_id == automation.user_id,
            Post.status.in_([PostStatus.draft.value, PostStatus.scheduled.value]),
        )).all()
        for post in pending_posts:
            post_ids.append(post.id)
            post.status = PostStatus.draft.value
            post.scheduled_time = None
            post.approval_status = "cancelled"
        for run in runs:
            run.status = "cancelled"
            run.completed_at = utcnow()
            run.lease_token = None
            run.error = "Cancelled because the automation was stopped."
    add_activity(db, automation, "automation_stopped", "Automation stopped. Pending approvals and future scheduled posts were cancelled; publishing already in progress was allowed to finish.", details={"cancelled_post_ids": post_ids, "cancelled_run_ids": [row.id for row in runs]})
    db.commit(); db.refresh(automation)
    return automation


def approve_run(db: Session, automation: AutopilotAutomation, run: AutopilotRun, *, approve: bool) -> dict:
    if run.automation_id != automation.id or run.status != "awaiting_approval":
        raise HTTPException(status_code=409, detail="This execution is not awaiting approval")
    posts = db.scalars(select(Post).where(Post.plan_id == run.plan_id, Post.user_id == automation.user_id, Post.approval_status == "pending")).all()
    if not posts:
        raise HTTPException(status_code=409, detail="No pending posts remain for this execution")
    if approve:
        for post in posts:
            if not post.scheduled_time or post.scheduled_time <= utcnow():
                post.scheduled_time = utcnow() + timedelta(hours=1)
            post.status = PostStatus.scheduled.value
            post.approval_status = "approved"
        run.status = "scheduled"
        add_activity(db, automation, "posts_approved", f"Approved {len(posts)} generated post(s).", run=run, details={"post_ids": [p.id for p in posts]})
        add_activity(db, automation, "posts_scheduled", f"Scheduled {len(posts)} approved post(s).", run=run, details={"post_ids": [p.id for p in posts]})
    else:
        for post in posts:
            post.approval_status = "rejected"
        run.status = "rejected"
        add_activity(db, automation, "posts_rejected", f"Rejected {len(posts)} generated post(s).", run=run, details={"post_ids": [p.id for p in posts]})
    run.completed_at = utcnow()
    db.commit()
    return {"run_id": run.id, "status": run.status, "post_count": len(posts)}


async def _create_run_plan(db: Session, automation: AutopilotAutomation) -> ContentPlan:
    user = db.get(User, automation.user_id)
    dates = scheduling.plan_dates(duration_days=automation.duration_days, frequency="custom", posts_per_week=automation.posts_per_week, tzname=automation.timezone)
    slots = [{"date": d.isoformat(), "weekday": d.strftime("%A")} for d in dates]
    planner_context = signals.PlannerContext(db=db, user_id=user.id, platforms=automation.platforms, goals=automation.goals, content_mix=automation.content_mix, duration_days=automation.duration_days, user_prompt=automation.instructions)
    gathered = await signals.gather_signals(planner_context)
    context, guidance = signals.assemble_context(gathered)
    result = await strategy.generate_strategy(slots=slots, goals=automation.goals, content_mix=automation.content_mix, platforms=automation.platforms, user_prompt=automation.instructions, business_context=context, extra_guidance=guidance)
    plan = ContentPlan(user_id=automation.user_id, name=f"{automation.name} — {utcnow().date().isoformat()}", source="autopilot", duration_days=automation.duration_days, frequency="custom", posts_per_week=automation.posts_per_week, platforms=automation.platforms, goals=automation.goals, content_mix=automation.content_mix, user_prompt=automation.instructions, timezone=automation.timezone, auto_mode=False, theme=result.get("theme"), summary=result.get("summary"), topics=result.get("topics", []), status="strategy")
    db.add(plan); db.flush()
    return plan


def _allowed_user_ids() -> list[int] | None:
    """Numeric users in the allowlist, or None when the test sentinel is set."""
    raw = settings.allowed_user_ids()
    if not raw:
        return []
    if "*" in raw:
        return None
    return [int(value) for value in raw if value.isdigit()]


def _apply_auto_publish_caps(
    db: Session,
    automation: AutopilotAutomation,
    plan: ContentPlan,
    posts: list[Post],
) -> tuple[list[Post], list[Post]]:
    """Split generated posts into auto-scheduled and held-for-review buckets.

    Caps are enforced twice: once for this execution and once for each calendar
    day already occupied by this user's Autopilot posts. A zero cap means hold
    everything. Held posts remain drafts with ``approval_status='pending'`` so
    they can still be approved manually.
    """
    run_cap = max(0, int(settings.autopilot_max_auto_publish_per_run))
    day_cap = max(0, int(settings.autopilot_max_auto_publish_per_day))
    ordered = sorted(posts, key=lambda post: (post.scheduled_time or utcnow(), post.id))
    scheduled: list[Post] = []
    held: list[Post] = []
    if run_cap == 0 or day_cap == 0:
        for post in ordered:
            post.status = PostStatus.draft.value
            post.approval_status = "pending"
            held.append(post)
        return scheduled, held

    dates = [post.scheduled_time.date() for post in ordered if post.scheduled_time]
    existing_by_day: dict = {}
    if dates:
        day_start = min(sorted(dates))
        day_end = max(sorted(dates)) + timedelta(days=1)
        scheduled_times = db.scalars(
            select(Post.scheduled_time)
            .join(AutopilotRun, AutopilotRun.plan_id == Post.plan_id)
            .where(
                AutopilotRun.automation_id != automation.id,
                Post.user_id == automation.user_id,
                Post.plan_id != plan.id,
                Post.status.in_([PostStatus.scheduled.value, PostStatus.published.value]),
                Post.scheduled_time >= day_start,
                Post.scheduled_time < day_end,
            )
        ).all()
        for value in scheduled_times:
            if value is not None:
                key = value.date()
                existing_by_day[key] = existing_by_day.get(key, 0) + 1

    run_count = 0
    batch_by_day: dict = {}
    for post in ordered:
        if post.scheduled_time is None:
            post.status = PostStatus.draft.value
            post.approval_status = "pending"
            held.append(post)
            continue
        key = post.scheduled_time.date()
        used_today = existing_by_day.get(key, 0) + batch_by_day.get(key, 0)
        if run_count >= run_cap or used_today >= day_cap:
            post.status = PostStatus.draft.value
            post.approval_status = "pending"
            held.append(post)
            continue
        post.status = PostStatus.scheduled.value
        post.approval_status = "approved"
        run_count += 1
        batch_by_day[key] = batch_by_day.get(key, 0) + 1
        scheduled.append(post)
    return scheduled, held


async def _execute_run(run_id: int, lease_token: str) -> None:
    with SessionLocal() as db:
        run = db.get(AutopilotRun, run_id)
        if run is None:
            return
        automation = db.get(AutopilotAutomation, run.automation_id)
        if run.status != "running" or run.lease_token != lease_token:
            # A stale/replaced worker has lost its fencing token. It must not
            # mutate the newer attempt or overwrite the interrupted state.
            return
        if automation is None or automation.status != "active":
            run.status = "cancelled"; run.completed_at = utcnow(); db.commit(); return
        if not allowed("autopilot", automation.user_id):
            run.status = "cancelled"
            run.error = "Autopilot is disabled for this user."
            run.completed_at = utcnow()
            db.commit()
            return
        try:
            if automation.auto_publish:
                _require_connected_accounts(db, automation)
            plan = db.get(ContentPlan, run.plan_id) if run.plan_id else None
            if plan is None:
                # First run may reuse the strategy shown and approved to the user.
                plan = db.get(ContentPlan, automation.preview_plan_id) if automation.preview_plan_id else None
                preview_matches = bool(
                    plan is not None
                    and plan.status == "strategy"
                    and plan.platforms == automation.platforms
                    and plan.goals == automation.goals
                    and plan.content_mix == automation.content_mix
                    and plan.posts_per_week == automation.posts_per_week
                    and plan.duration_days == automation.duration_days
                    and plan.timezone == automation.timezone
                    and (plan.user_prompt or "") == (automation.instructions or "")
                )
                if not preview_matches:
                    plan = None
            if plan is None:
                    plan = await _create_run_plan(db, automation)
            # Keep the strategy the user reviewed, but rebase its dates from
            # activation time so a delayed approval cannot bunch old slots.
            fresh_dates = scheduling.plan_dates(duration_days=automation.duration_days, frequency="custom", posts_per_week=automation.posts_per_week, tzname=automation.timezone)
            shifted_topics = []
            for index, topic in enumerate(plan.topics or []):
                if index >= len(fresh_dates):
                    break
                shifted_topics.append({**topic, "date": fresh_dates[index].isoformat(), "weekday": fresh_dates[index].strftime("%A")})
            if shifted_topics:
                plan.topics = shifted_topics
            run.plan_id = plan.id
            db.commit()
            def still_active() -> bool:
                db.expire(automation)
                db.expire(run)
                return automation.status == "active" and run.status == "running" and run.lease_token == lease_token
            await run_generation(plan.id, continue_check=still_active)
            db.refresh(plan); db.refresh(run)
            db.refresh(automation)
            if automation.status != "active" or run.status != "running" or run.lease_token != lease_token:
                for post in db.scalars(select(Post).where(Post.plan_id == plan.id, Post.user_id == automation.user_id, Post.status == PostStatus.draft.value)).all():
                    db.delete(post)
                if run.status == "running":
                    run.status = "cancelled"
                run.completed_at = run.completed_at or utcnow(); run.generated_count = 0
                event = "execution_interrupted" if run.status == "interrupted" else "execution_cancelled"
                message = "Discarded results from a worker whose execution lease expired." if event == "execution_interrupted" else "Execution stopped because the automation was paused or stopped."
                add_activity(db, automation, event, message, run=run)
                db.commit()
                return
            if plan.status == "failed":
                raise RuntimeError(plan.error or "Content generation failed")
            posts = db.scalars(select(Post).where(Post.plan_id == plan.id, Post.user_id == automation.user_id)).all()
            if not posts:
                raise RuntimeError(plan.error or "Content generation completed without any posts")
            scheduled_posts: list[Post] = []
            held_posts: list[Post] = []
            if automation.auto_publish:
                _require_connected_accounts(db, automation)
                scheduled_posts, held_posts = _apply_auto_publish_caps(
                    db, automation, plan, posts
                )
            run.generated_count = len(posts)
            run.status = (
                "scheduled"
                if automation.auto_publish and scheduled_posts
                else "awaiting_approval"
            )
            run.error = None; run.completed_at = utcnow()
            automation.last_run_at = run.completed_at
            automation.next_run_at = max(run.scheduled_for, utcnow()) + timedelta(days=automation.duration_days)
            add_activity(db, automation, "content_generated", f"Generated {len(posts)} post(s) across {len(automation.platforms)} platform(s).", run=run, details={"plan_id": plan.id, "post_ids": [p.id for p in posts]})
            if automation.auto_publish and scheduled_posts:
                add_activity(db, automation, "posts_scheduled", f"Scheduled {len(scheduled_posts)} posts under the approved auto-publishing rule.", run=run, details={"post_ids": [p.id for p in scheduled_posts], "auto_publish": True})
            if held_posts:
                add_activity(db, automation, "posts_held_for_review", f"Held {len(held_posts)} posts for review because the auto-publish cap was reached.", run=run, details={"post_ids": [p.id for p in held_posts], "auto_publish": True})
            if not automation.auto_publish:
                add_activity(db, automation, "approval_requested", f"{len(posts)} posts are ready for your review.", run=run, details={"plan_id": plan.id, "post_ids": [p.id for p in posts]})
            db.commit()
        except Exception as exc:
            logger.exception("Autopilot run %s failed", run_id)
            db.rollback()
            run = db.get(AutopilotRun, run_id)
            automation = db.get(AutopilotAutomation, run.automation_id) if run else None
            if run and automation and run.status == "running" and run.lease_token == lease_token:
                run.status = "failed"; run.error = str(exc)[:4000]; run.completed_at = utcnow()
                automation.last_run_at = run.completed_at
                if run.attempts < MAX_ATTEMPTS and automation.status == "active":
                    automation.next_run_at = utcnow() + RETRY_DELAY
                else:
                    automation.next_run_at = run.scheduled_for + timedelta(days=automation.duration_days)
                add_activity(db, automation, "execution_failed", "Automation execution failed.", run=run, error=str(exc)[:4000], details={"attempt": run.attempts})
                db.commit()


async def process_due_automations() -> int:
    """Claim and execute due rules for enabled, authorized users only.

    Disabled deployments and empty allowlists return without touching runs, so
    they cannot create claims or activities. Unique scheduled run keys still
    guard duplicate workers.
    """
    if not settings.autopilot_enabled:
        return 0
    allowed_ids = _allowed_user_ids()
    if allowed_ids == []:
        return 0
    now = utcnow()
    run_ids: list[tuple[int, str]] = []
    with SessionLocal() as db:
        stale_query = (
            select(AutopilotRun)
            .join(AutopilotAutomation, AutopilotAutomation.id == AutopilotRun.automation_id)
            .where(AutopilotRun.status == "running", AutopilotRun.started_at <= now - timedelta(minutes=15))
        )
        if allowed_ids is not None:
            stale_query = stale_query.where(AutopilotAutomation.user_id.in_(allowed_ids))
        stale = db.scalars(stale_query).all()
        for run in stale:
            stale_claim = db.execute(
                update(AutopilotRun)
                .where(AutopilotRun.id == run.id, AutopilotRun.status == "running", AutopilotRun.started_at <= now - timedelta(minutes=15))
                # Do not reclaim this run automatically: the worker may only
                # have lost its DB heartbeat while a provider call is still
                # running. Fencing prevents later writes; the next normal
                # automation cycle can proceed independently.
                .values(status="interrupted", error="Execution was interrupted before completion; this cycle was held to avoid overlapping a possibly-live worker.", completed_at=now, lease_token=None)
            )
            if stale_claim.rowcount != 1:
                continue
            automation = db.get(AutopilotAutomation, run.automation_id)
            if automation and automation.status == "active":
                add_activity(db, automation, "execution_interrupted", "A previous execution was interrupted. This cycle will not be retried automatically to avoid duplicate generation while an old worker might still be active.", run=run, error=run.error)
        db.commit()
        due_query = select(AutopilotAutomation).where(
            AutopilotAutomation.status == "active",
            AutopilotAutomation.next_run_at.is_not(None),
            AutopilotAutomation.next_run_at <= now,
        )
        if allowed_ids is not None:
            due_query = due_query.where(AutopilotAutomation.user_id.in_(allowed_ids))
        due = db.scalars(due_query.order_by(AutopilotAutomation.next_run_at).limit(20)).all()
        for automation in due:
            scheduled_for = automation.next_run_at
            try:
                claimed = db.execute(
                    update(AutopilotAutomation)
                    .where(AutopilotAutomation.id == automation.id, AutopilotAutomation.status == "active", AutopilotAutomation.next_run_at == scheduled_for)
                    .values(next_run_at=scheduled_for + timedelta(days=automation.duration_days))
                )
            except OperationalError:
                db.rollback()
                logger.info("Concurrent Autopilot claim lost for automation %s", automation.id)
                continue
            if claimed.rowcount != 1:
                db.rollback()
                continue
            prior_failed = db.scalars(select(AutopilotRun).where(AutopilotRun.automation_id == automation.id, AutopilotRun.status == "failed", AutopilotRun.attempts < MAX_ATTEMPTS).order_by(AutopilotRun.started_at.desc())).first()
            if prior_failed:
                run = prior_failed
                lease_token = secrets.token_urlsafe(32)
                try:
                    retry_claim = db.execute(
                        update(AutopilotRun)
                        .where(AutopilotRun.id == run.id, AutopilotRun.status == "failed", AutopilotRun.attempts == run.attempts)
                        .values(status="running", attempts=run.attempts + 1, started_at=now, completed_at=None, error=None, lease_token=lease_token)
                    )
                except OperationalError:
                    db.rollback()
                    continue
                if retry_claim.rowcount != 1:
                    db.rollback()
                    continue
                scheduled_for = run.scheduled_for
            else:
                lease_token = secrets.token_urlsafe(32)
                run = AutopilotRun(automation_id=automation.id, scheduled_for=scheduled_for, status="running", attempts=1, lease_token=lease_token)
                db.add(run)
            try:
                db.commit(); db.refresh(run); run_ids.append((run.id, lease_token))
                automation = db.get(AutopilotAutomation, automation.id)
                add_activity(db, automation, "execution_started" if not prior_failed else "execution_retrying", "Started a scheduled Autopilot execution." if not prior_failed else f"Retrying a failed execution (attempt {run.attempts}).", run=run, details={"scheduled_for": run.scheduled_for.isoformat(), "attempt": run.attempts})
                db.commit()
            except IntegrityError:
                db.rollback()
                logger.info("Duplicate Autopilot tick ignored for automation %s", automation.id)
    for run_id, lease_token in run_ids:
        await _execute_run(run_id, lease_token)
    return len(run_ids)
