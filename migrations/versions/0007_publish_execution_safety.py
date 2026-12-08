"""Add durable publication claims and interruption recovery fields."""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    post_columns = {col["name"] for col in inspector.get_columns("posts")}
    if "publish_attempts" not in post_columns:
        op.add_column("posts", sa.Column("publish_attempts", sa.Integer(), nullable=False, server_default="0"))
        if bind.dialect.name != "sqlite":
            op.alter_column("posts", "publish_attempts", server_default=None)
    if "publishing_started_at" not in post_columns:
        op.add_column("posts", sa.Column("publishing_started_at", sa.DateTime(), nullable=True))
    if "publish_outcome_uncertain" not in post_columns:
        op.add_column("posts", sa.Column("publish_outcome_uncertain", sa.Boolean(), nullable=False, server_default=sa.false()))
        if bind.dialect.name != "sqlite":
            op.alter_column("posts", "publish_outcome_uncertain", server_default=None)
    if "ix_posts_publishing_started_at" not in {idx["name"] for idx in inspector.get_indexes("posts")}:
        op.create_index("ix_posts_publishing_started_at", "posts", ["publishing_started_at"])
    run_columns = {col["name"] for col in inspector.get_columns("autopilot_runs")}
    if "lease_token" not in run_columns:
        op.add_column("autopilot_runs", sa.Column("lease_token", sa.String(96), nullable=True))


def downgrade() -> None:
    op.drop_column("autopilot_runs", "lease_token")
    op.drop_index("ix_posts_publishing_started_at", table_name="posts")
    op.drop_column("posts", "publishing_started_at")
    op.drop_column("posts", "publish_outcome_uncertain")
    op.drop_column("posts", "publish_attempts")
