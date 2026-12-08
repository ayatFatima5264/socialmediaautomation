"""Add persistent Autopilot automation, execution, and activity tables."""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "autopilot_automations",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("preview_plan_id", sa.Integer(), sa.ForeignKey("content_plans.id", ondelete="SET NULL")),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("instructions", sa.Text(), nullable=False),
        sa.Column("status", sa.String(20), server_default="draft", nullable=False),
        sa.Column("platforms", sa.JSON(), nullable=False),
        sa.Column("goals", sa.JSON(), nullable=False),
        sa.Column("content_mix", sa.JSON(), nullable=False),
        sa.Column("posts_per_week", sa.Integer(), server_default="3", nullable=False),
        sa.Column("duration_days", sa.Integer(), server_default="30", nullable=False),
        sa.Column("timezone", sa.String(64), server_default="UTC", nullable=False),
        sa.Column("auto_publish", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("next_run_at", sa.DateTime(timezone=True)),
        sa.Column("last_run_at", sa.DateTime(timezone=True)),
        sa.Column("approved_at", sa.DateTime(timezone=True)),
        sa.Column("stopped_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_autopilot_automations_user_id", "autopilot_automations", ["user_id"])
    op.create_index("ix_autopilot_automations_status", "autopilot_automations", ["status"])
    op.create_index("ix_autopilot_automations_next_run_at", "autopilot_automations", ["next_run_at"])

    op.create_table(
        "autopilot_runs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("automation_id", sa.Integer(), sa.ForeignKey("autopilot_automations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("scheduled_for", sa.DateTime(timezone=True), nullable=False),
        sa.Column("plan_id", sa.Integer(), sa.ForeignKey("content_plans.id", ondelete="SET NULL")),
        sa.Column("status", sa.String(20), server_default="running", nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="1", nullable=False),
        sa.Column("generated_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("error", sa.Text()),
        sa.Column("started_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("automation_id", "scheduled_for", name="uq_autopilot_run_schedule"),
    )
    op.create_index("ix_autopilot_runs_automation_id", "autopilot_runs", ["automation_id"])
    op.create_index("ix_autopilot_runs_status", "autopilot_runs", ["status"])

    op.create_table(
        "autopilot_activities",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("automation_id", sa.Integer(), sa.ForeignKey("autopilot_automations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("run_id", sa.Integer(), sa.ForeignKey("autopilot_runs.id", ondelete="SET NULL")),
        sa.Column("event_type", sa.String(40), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("details", sa.JSON(), nullable=False),
        sa.Column("error", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    for col in ("automation_id", "user_id", "run_id", "event_type", "created_at"):
        op.create_index(f"ix_autopilot_activities_{col}", "autopilot_activities", [col])


def downgrade() -> None:
    for col in ("created_at", "event_type", "run_id", "user_id", "automation_id"):
        op.drop_index(f"ix_autopilot_activities_{col}", table_name="autopilot_activities")
    op.drop_table("autopilot_activities")
    op.drop_index("ix_autopilot_runs_status", table_name="autopilot_runs")
    op.drop_index("ix_autopilot_runs_automation_id", table_name="autopilot_runs")
    op.drop_table("autopilot_runs")
    op.drop_index("ix_autopilot_automations_next_run_at", table_name="autopilot_automations")
    op.drop_index("ix_autopilot_automations_status", table_name="autopilot_automations")
    op.drop_index("ix_autopilot_automations_user_id", table_name="autopilot_automations")
    op.drop_table("autopilot_automations")
