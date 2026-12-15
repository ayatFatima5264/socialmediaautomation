"""Allow multiple LinkedIn destination rows per user.

Replaces unique constraint (user_id, platform) with (user_id, platform, account_id)
so a user can connect LinkedIn personal profile and one or more company pages.
Existing rows remain valid.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "social_accounts" not in inspector.get_table_names():
        return

    uniques = {u.get("name") for u in inspector.get_unique_constraints("social_accounts")}
    # SQLite needs batch mode for constraint changes.
    with op.batch_alter_table("social_accounts") as batch:
        if "uq_social_account_user_platform" in uniques:
            batch.drop_constraint("uq_social_account_user_platform", type_="unique")
        existing_after = {u.get("name") for u in inspector.get_unique_constraints("social_accounts")}
        # Inspector snapshot is stale inside batch; guard by name only.
        batch.create_unique_constraint(
            "uq_social_account_user_platform_account",
            ["user_id", "platform", "account_id"],
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "social_accounts" not in inspector.get_table_names():
        return
    with op.batch_alter_table("social_accounts") as batch:
        batch.drop_constraint("uq_social_account_user_platform_account", type_="unique")
        batch.create_unique_constraint("uq_social_account_user_platform", ["user_id", "platform"])
