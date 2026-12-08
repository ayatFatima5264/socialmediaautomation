"""Billing + usage ledger.

Plans, prices and operation costs come from configuration. Nothing here
hard-codes a price: an operation with no configured cost is recorded with a
zero cost and flagged as unpriced, never charged an invented amount.

Usage is reserved before an AI call and committed only on success. A failed
call is refunded, so the ledger never charges for output the user did not get.
All tables are Alembic-managed.
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class BillingUsage(Base):
    __tablename__ = "billing_usage"
    __table_args__ = (
        UniqueConstraint(
            "user_id", "idempotency_key", name="uq_billing_usage_user_idempotency"
        ),
        {"info": {"alembic_only": True}},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    operation: Mapped[str] = mapped_column(String(60), index=True, nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    unit: Mapped[str] = mapped_column(String(30), default="request", nullable=False)
    # Minor-unit precision is enough for the configured costs we display.
    cost: Mapped[Decimal] = mapped_column(
        Numeric(12, 4), default=Decimal("0"), nullable=False
    )
    currency: Mapped[str] = mapped_column(String(8), default="USD", nullable=False)
    # reserved | committed | refunded
    status: Mapped[str] = mapped_column(
        String(20), default="reserved", index=True, nullable=False
    )
    period: Mapped[str] = mapped_column(String(7), index=True, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(255), nullable=False)
    priced: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    meta: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    error: Mapped[str | None] = mapped_column(Text, default=None)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    committed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )


class Subscription(Base):
    __tablename__ = "subscriptions"
    __table_args__ = (
        UniqueConstraint("user_id", name="uq_subscriptions_user"),
        {"info": {"alembic_only": True}},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    plan_id: Mapped[str | None] = mapped_column(String(60), default=None)
    # active | trialing | past_due | canceled | incomplete | none
    status: Mapped[str] = mapped_column(
        String(20), default="none", index=True, nullable=False
    )
    provider: Mapped[str] = mapped_column(String(20), default="internal", nullable=False)
    provider_customer_id: Mapped[str | None] = mapped_column(
        String(255), index=True, default=None
    )
    provider_subscription_id: Mapped[str | None] = mapped_column(
        String(255), index=True, default=None
    )
    current_period_start: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    current_period_end: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    cancel_at_period_end: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class BillingEvent(Base):
    __tablename__ = "billing_events"
    __table_args__ = (
        UniqueConstraint("provider", "event_id", name="uq_billing_events_provider_event"),
        {"info": {"alembic_only": True}},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True, default=None
    )
    provider: Mapped[str] = mapped_column(String(20), default="stripe", nullable=False)
    event_id: Mapped[str] = mapped_column(String(255), nullable=False)
    event_type: Mapped[str] = mapped_column(String(100), index=True, nullable=False)
    # processed | ignored | failed
    status: Mapped[str] = mapped_column(String(20), default="processed", nullable=False)
    payload: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    error: Mapped[str | None] = mapped_column(Text, default=None)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
