"""Add real platform analytics storage (account daily, post metrics, sync runs)."""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing = set(inspector.get_table_names())

    if "analytics_account_daily" not in existing:
        op.create_table(
            "analytics_account_daily",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("social_account_id", sa.Integer(), sa.ForeignKey("social_accounts.id", ondelete="CASCADE"), nullable=False),
            sa.Column("platform", sa.String(20), nullable=False),
            sa.Column("day", sa.Date(), nullable=False),
            sa.Column("metrics", sa.JSON(), nullable=False),
            sa.Column("available_metrics", sa.JSON(), nullable=False),
            sa.Column("unavailable_metrics", sa.JSON(), nullable=False),
            sa.Column("source", sa.String(30), nullable=False, server_default="platform_api"),
            sa.Column("error", sa.Text(), nullable=True),
            sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint("social_account_id", "day", name="uq_analytics_account_daily_account_day"),
        )
        op.create_index("ix_analytics_account_daily_user_id", "analytics_account_daily", ["user_id"])
        op.create_index("ix_analytics_account_daily_social_account_id", "analytics_account_daily", ["social_account_id"])
        op.create_index("ix_analytics_account_daily_platform", "analytics_account_daily", ["platform"])
        op.create_index("ix_analytics_account_daily_day", "analytics_account_daily", ["day"])

    if "analytics_post_metrics" not in existing:
        op.create_table(
            "analytics_post_metrics",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("post_id", sa.Integer(), sa.ForeignKey("posts.id", ondelete="CASCADE"), nullable=False),
            sa.Column("social_account_id", sa.Integer(), sa.ForeignKey("social_accounts.id", ondelete="SET NULL"), nullable=True),
            sa.Column("platform", sa.String(20), nullable=False),
            sa.Column("external_id", sa.String(255), nullable=True),
            sa.Column("metrics", sa.JSON(), nullable=False),
            sa.Column("available_metrics", sa.JSON(), nullable=False),
            sa.Column("unavailable_metrics", sa.JSON(), nullable=False),
            sa.Column("source", sa.String(30), nullable=False, server_default="platform_api"),
            sa.Column("error", sa.Text(), nullable=True),
            sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint("post_id", name="uq_analytics_post_metrics_post"),
        )
        op.create_index("ix_analytics_post_metrics_user_id", "analytics_post_metrics", ["user_id"])
        op.create_index("ix_analytics_post_metrics_post_id", "analytics_post_metrics", ["post_id"])
        op.create_index("ix_analytics_post_metrics_social_account_id", "analytics_post_metrics", ["social_account_id"])
        op.create_index("ix_analytics_post_metrics_platform", "analytics_post_metrics", ["platform"])

    if "analytics_sync_runs" not in existing:
        op.create_table(
            "analytics_sync_runs",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("social_account_id", sa.Integer(), sa.ForeignKey("social_accounts.id", ondelete="SET NULL"), nullable=True),
            sa.Column("platform", sa.String(20), nullable=False),
            sa.Column("status", sa.String(20), nullable=False),
            sa.Column("trigger", sa.String(20), nullable=False, server_default="manual"),
            sa.Column("days", sa.Integer(), nullable=False, server_default="30"),
            sa.Column("metrics_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("unavailable", sa.JSON(), nullable=False),
            sa.Column("error", sa.Text(), nullable=True),
            sa.Column("started_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        )
        op.create_index("ix_analytics_sync_runs_user_id", "analytics_sync_runs", ["user_id"])
        op.create_index("ix_analytics_sync_runs_social_account_id", "analytics_sync_runs", ["social_account_id"])
        op.create_index("ix_analytics_sync_runs_platform", "analytics_sync_runs", ["platform"])
        op.create_index("ix_analytics_sync_runs_status", "analytics_sync_runs", ["status"])


def downgrade() -> None:
    op.drop_table("analytics_sync_runs")
    op.drop_table("analytics_post_metrics")
    op.drop_table("analytics_account_daily")
