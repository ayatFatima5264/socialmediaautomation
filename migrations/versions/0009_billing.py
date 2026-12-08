"""Add billing usage ledger, subscriptions and provider events."""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    existing = set(inspector.get_table_names())

    if "billing_usage" not in existing:
        op.create_table(
            "billing_usage",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("operation", sa.String(60), nullable=False),
            sa.Column("quantity", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("unit", sa.String(30), nullable=False, server_default="request"),
            sa.Column("cost", sa.Numeric(12, 4), nullable=False, server_default="0"),
            sa.Column("currency", sa.String(8), nullable=False, server_default="USD"),
            sa.Column("status", sa.String(20), nullable=False, server_default="reserved"),
            sa.Column("period", sa.String(7), nullable=False),
            sa.Column("idempotency_key", sa.String(255), nullable=False),
            sa.Column("priced", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("meta", sa.JSON(), nullable=False),
            sa.Column("error", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("committed_at", sa.DateTime(timezone=True), nullable=True),
            sa.UniqueConstraint("user_id", "idempotency_key", name="uq_billing_usage_user_idempotency"),
        )
        op.create_index("ix_billing_usage_user_id", "billing_usage", ["user_id"])
        op.create_index("ix_billing_usage_operation", "billing_usage", ["operation"])
        op.create_index("ix_billing_usage_status", "billing_usage", ["status"])
        op.create_index("ix_billing_usage_period", "billing_usage", ["period"])

    if "subscriptions" not in existing:
        op.create_table(
            "subscriptions",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("plan_id", sa.String(60), nullable=True),
            sa.Column("status", sa.String(20), nullable=False, server_default="none"),
            sa.Column("provider", sa.String(20), nullable=False, server_default="internal"),
            sa.Column("provider_customer_id", sa.String(255), nullable=True),
            sa.Column("provider_subscription_id", sa.String(255), nullable=True),
            sa.Column("current_period_start", sa.DateTime(timezone=True), nullable=True),
            sa.Column("current_period_end", sa.DateTime(timezone=True), nullable=True),
            sa.Column("cancel_at_period_end", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint("user_id", name="uq_subscriptions_user"),
        )
        op.create_index("ix_subscriptions_user_id", "subscriptions", ["user_id"])
        op.create_index("ix_subscriptions_status", "subscriptions", ["status"])
        op.create_index("ix_subscriptions_provider_customer_id", "subscriptions", ["provider_customer_id"])
        op.create_index("ix_subscriptions_provider_subscription_id", "subscriptions", ["provider_subscription_id"])

    if "billing_events" not in existing:
        op.create_table(
            "billing_events",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
            sa.Column("provider", sa.String(20), nullable=False, server_default="stripe"),
            sa.Column("event_id", sa.String(255), nullable=False),
            sa.Column("event_type", sa.String(100), nullable=False),
            sa.Column("status", sa.String(20), nullable=False, server_default="processed"),
            sa.Column("payload", sa.JSON(), nullable=False),
            sa.Column("error", sa.Text(), nullable=True),
            sa.Column("received_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint("provider", "event_id", name="uq_billing_events_provider_event"),
        )
        op.create_index("ix_billing_events_user_id", "billing_events", ["user_id"])
        op.create_index("ix_billing_events_event_type", "billing_events", ["event_type"])


def downgrade() -> None:
    op.drop_table("billing_events")
    op.drop_table("subscriptions")
    op.drop_table("billing_usage")
