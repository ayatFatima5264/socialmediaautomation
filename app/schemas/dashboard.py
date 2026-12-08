"""Dashboard overview — counts, the queue, and the real analytics roll-up."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from app.schemas.analytics import AnalyticsOverview


class DashboardStats(BaseModel):
    total_posts: int = 0
    drafts: int = 0
    scheduled: int = 0
    publishing: int = 0
    published: int = 0
    simulated: int = 0
    failed: int = 0
    pending_approvals: int = 0
    connected_accounts: int = 0


class DashboardPost(BaseModel):
    id: int
    platform: str
    excerpt: str
    status: str
    approval_status: str | None = None
    scheduled_time: datetime | None = None
    published_time: datetime | None = None
    external_id: str | None = None
    error: str | None = None


class DashboardOverview(BaseModel):
    stats: DashboardStats
    upcoming: list[DashboardPost] = Field(default_factory=list)
    recent_published: list[DashboardPost] = Field(default_factory=list)
    attention_posts: list[DashboardPost] = Field(default_factory=list)
    accounts: list[dict[str, Any]] = Field(default_factory=list)
    reminders: list[dict[str, Any]] = Field(default_factory=list)
    next_steps: list[dict[str, Any]] = Field(default_factory=list)
    analytics: AnalyticsOverview
    usage: dict[str, Any] = Field(default_factory=dict)
    subscription: dict[str, Any] | None = None
    generated_at: datetime
