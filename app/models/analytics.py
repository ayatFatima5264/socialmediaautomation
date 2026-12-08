"""Real social-analytics persistence.

These tables hold numbers a platform actually returned, and explicitly record
which requested metrics the platform or the granted scope did not provide. A
metric that was not returned is stored as unavailable with a reason - it is
never filled with a placeholder, an estimate or a zero that would read as a
real measurement.

All tables are Alembic-managed.
"""
from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import (
    JSON,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class AnalyticsAccountDaily(Base):
    """One day of account-level metrics for one connected account."""

    __tablename__ = "analytics_account_daily"
    __table_args__ = (
        UniqueConstraint(
            "social_account_id", "day", name="uq_analytics_account_daily_account_day"
        ),
        {"info": {"alembic_only": True}},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    social_account_id: Mapped[int] = mapped_column(
        ForeignKey("social_accounts.id", ondelete="CASCADE"), index=True, nullable=False
    )
    platform: Mapped[str] = mapped_column(String(20), index=True, nullable=False)
    day: Mapped[date] = mapped_column(Date, index=True, nullable=False)

    # Metric key -> numeric value, exactly what the platform returned.
    metrics: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    # Metric keys that were requested for this platform but not returned.
    available_metrics: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    # [{metric, reason}] so the UI can say why a number is missing.
    unavailable_metrics: Mapped[list] = mapped_column(JSON, default=list, nullable=False)

    # "platform_api" when at least one real number was fetched; "unavailable"
    # when the platform refused or the scope was missing.
    source: Mapped[str] = mapped_column(String(30), default="platform_api", nullable=False)
    error: Mapped[str | None] = mapped_column(Text, default=None)
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class AnalyticsPostMetric(Base):
    """Latest known metrics for one published post."""

    __tablename__ = "analytics_post_metrics"
    __table_args__ = (
        UniqueConstraint("post_id", name="uq_analytics_post_metrics_post"),
        {"info": {"alembic_only": True}},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    post_id: Mapped[int] = mapped_column(
        ForeignKey("posts.id", ondelete="CASCADE"), index=True, nullable=False
    )
    social_account_id: Mapped[int | None] = mapped_column(
        ForeignKey("social_accounts.id", ondelete="SET NULL"), index=True, default=None
    )
    platform: Mapped[str] = mapped_column(String(20), index=True, nullable=False)
    external_id: Mapped[str | None] = mapped_column(String(255), default=None)

    metrics: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    available_metrics: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    unavailable_metrics: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    source: Mapped[str] = mapped_column(String(30), default="platform_api", nullable=False)
    error: Mapped[str | None] = mapped_column(Text, default=None)
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class AnalyticsSyncRun(Base):
    """One sync attempt per account, so the UI can report freshness honestly."""

    __tablename__ = "analytics_sync_runs"
    __table_args__ = {"info": {"alembic_only": True}}

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    social_account_id: Mapped[int | None] = mapped_column(
        ForeignKey("social_accounts.id", ondelete="SET NULL"), index=True, default=None
    )
    platform: Mapped[str] = mapped_column(String(20), index=True, nullable=False)
    # completed | partial | failed | unavailable
    status: Mapped[str] = mapped_column(String(20), index=True, nullable=False)
    trigger: Mapped[str] = mapped_column(String(20), default="manual", nullable=False)
    days: Mapped[int] = mapped_column(Integer, default=30, nullable=False)
    metrics_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    unavailable: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    error: Mapped[str | None] = mapped_column(Text, default=None)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
