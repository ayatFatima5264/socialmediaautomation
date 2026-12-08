"""User-scoped context assembly for agent sessions.

The agent must reason from real user data without exposing secrets or
cross-user information. This module assembles a compact, safe context object.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.business_profile import BusinessProfile
from app.models.content_plan import ContentPlan, PlannerSettings
from app.models.post import Post
from app.models.social_account import SocialAccount
from app.models.user import User
from app.schemas.social_account import AccountStatus
from app.services import business_profile_service
from app.services.social_accounts.service import effective_status


def _safe_account(account: SocialAccount) -> dict[str, Any]:
    status = effective_status(account)
    return {
        "id": account.id,
        "platform": account.platform,
        "status": status.value if isinstance(status, AccountStatus) else str(status),
        "username": account.username,
        "display_name": account.display_name,
        "connected_at": account.connected_at.isoformat() if account.connected_at else None,
        "last_synced_at": account.last_synced_at.isoformat() if account.last_synced_at else None,
    }


def build_agent_context(db: Session, user: User, *, module: str | None = None) -> dict[str, Any]:
    profile = business_profile_service.get_profile(db, user.id)
    accounts = db.scalars(
        select(SocialAccount).where(SocialAccount.user_id == user.id).order_by(SocialAccount.platform)
    ).all()
    planner_settings = db.scalars(
        select(PlannerSettings).where(PlannerSettings.user_id == user.id)
    ).first()
    recent_posts = db.scalars(
        select(Post).where(Post.user_id == user.id).order_by(Post.created_at.desc()).limit(8)
    ).all()
    recent_plans = db.scalars(
        select(ContentPlan).where(ContentPlan.user_id == user.id).order_by(ContentPlan.created_at.desc()).limit(5)
    ).all()

    return {
        "user": {
            "id": user.id,
            "email": user.email,
            "full_name": getattr(user, "full_name", None),
            "timezone": getattr(user, "timezone", "UTC") or "UTC",
        },
        "module": module,
        "business_profile": {
            "business_name": getattr(profile, "business_name", None),
            "industry": getattr(profile, "industry", None),
            "target_audience": getattr(profile, "target_audience", None),
            "brand_voice": getattr(profile, "brand_voice", None),
            "business_goals": getattr(profile, "business_goals", None),
            "website": getattr(profile, "website", None),
            "has_profile": bool(profile and business_profile_service.build_context(profile)),
        },
        "connected_accounts": [_safe_account(a) for a in accounts],
        "planner_settings": {
            "default_duration_days": getattr(planner_settings, "default_duration_days", 7),
            "default_frequency": getattr(planner_settings, "default_frequency", "daily"),
            "default_posts_per_week": getattr(planner_settings, "default_posts_per_week", 7),
            "default_platforms": getattr(planner_settings, "default_platforms", []) or [],
            "default_goals": getattr(planner_settings, "default_goals", []) or [],
            "default_content_mix": getattr(planner_settings, "default_content_mix", []) or [],
            "auto_mode": getattr(planner_settings, "auto_mode", False),
            "timezone": getattr(planner_settings, "timezone", getattr(user, "timezone", "UTC") or "UTC"),
        } if planner_settings else None,
        "recent_posts": [
            {
                "id": p.id,
                "platform": p.platform,
                "status": p.status,
                "scheduled_time": p.scheduled_time.isoformat() if p.scheduled_time else None,
                "published_time": p.published_time.isoformat() if p.published_time else None,
                "content_preview": (p.content or "")[:120],
            }
            for p in recent_posts
        ],
        "recent_plans": [
            {
                "id": p.id,
                "name": p.name,
                "status": p.status,
                "duration_days": p.duration_days,
                "platforms": p.platforms or [],
                "total_posts": p.total_posts,
                "generated_posts": p.generated_posts,
            }
            for p in recent_plans
        ],
        "capabilities": {
            "can_publish": bool(accounts),
            "can_schedule": True,
            "can_generate": True,
            "billing_enforced": False,
        },
    }
