"""Schemas for the analytics API.

Every numeric field is optional. A metric the platform did not return is
`None` with a matching entry in `unavailable` - never a zero standing in for a
real measurement.
"""
from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel, Field


class UnavailableMetric(BaseModel):
    metric: str
    reason: str


class AccountDailyPoint(BaseModel):
    day: date
    metrics: dict[str, float | int] = Field(default_factory=dict)
    unavailable: list[UnavailableMetric] = Field(default_factory=list)


class AnalyticsAccountSummary(BaseModel):
    social_account_id: int
    platform: str
    username: str | None = None
    display_name: str | None = None
    profile_picture: str | None = None
    # Additive metrics summed over the requested window (e.g. impressions).
    totals: dict[str, float | int] = Field(default_factory=dict)
    # Audience snapshots and non-additive metrics: the latest value reported.
    latest: dict[str, float | int] = Field(default_factory=dict)
    unavailable: list[UnavailableMetric] = Field(default_factory=list)
    source: str = "unavailable"
    last_synced_at: datetime | None = None
    last_error: str | None = None
    daily: list[AccountDailyPoint] = Field(default_factory=list)


class TopPostMetric(BaseModel):
    post_id: int
    platform: str
    content_excerpt: str
    metrics: dict[str, float | int] = Field(default_factory=dict)
    unavailable: list[UnavailableMetric] = Field(default_factory=list)
    captured_at: datetime


class AnalyticsOverview(BaseModel):
    days: int
    accounts: list[AnalyticsAccountSummary] = Field(default_factory=list)
    # Sum of each additive metric across every connected account.
    totals: dict[str, float | int] = Field(default_factory=dict)
    # Gauge values per platform, e.g. {"instagram": {"followers_count": 1200}}.
    audiences: dict[str, dict[str, float | int]] = Field(default_factory=dict)
    top_posts: list[TopPostMetric] = Field(default_factory=list)
    low_posts: list[TopPostMetric] = Field(default_factory=list)
    changes: dict[str, dict[str, float | int | None]] = Field(default_factory=dict)
    last_synced_at: datetime | None = None
    # Platforms with no usable analytics and why.
    unavailable: list[UnavailableMetric] = Field(default_factory=list)


class AnalyticsStatus(BaseModel):
    connected_accounts: int
    accounts_with_data: int
    last_synced_at: datetime | None = None
    stale: bool
    sync_interval_minutes: int
    runs: list["AnalyticsSyncRunRead"] = Field(default_factory=list)


class AnalyticsSyncRunRead(BaseModel):
    id: int
    social_account_id: int | None = None
    platform: str
    status: str
    trigger: str
    days: int
    metrics_count: int
    unavailable: list[UnavailableMetric] = Field(default_factory=list)
    error: str | None = None
    started_at: datetime
    finished_at: datetime | None = None

    model_config = {"from_attributes": True}


class AnalyticsSyncResult(BaseModel):
    platform: str
    social_account_id: int
    status: str
    metrics_count: int
    unavailable: list[UnavailableMetric] = Field(default_factory=list)
    error: str | None = None


class AnalyticsSyncResponse(BaseModel):
    synced: list[AnalyticsSyncResult] = Field(default_factory=list)


AnalyticsStatus.model_rebuild()
