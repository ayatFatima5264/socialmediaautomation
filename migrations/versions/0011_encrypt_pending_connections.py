"""Encrypt PendingConnection tokens at rest and preserve raw scopes.

`pending_connections` previously stored the freshly minted access token in
plaintext and had no columns for the refresh token or the raw granted scopes,
so multi-account selection lost both. This migration adds those columns and
encrypts existing plaintext tokens in place using TOKEN_ENCRYPTION_KEY.

Existing `enc:v1:` values are never treated as plaintext; if encrypted rows
are present without a usable key the migration fails closed rather than
corrupting them. The `oauth_state_nonces` table is created idempotently for
standalone upgrades and intentionally retained on downgrade so active OAuth
state nonces are never destroyed by a rollback.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from app.core import crypto

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "pending_connections" not in inspector.get_table_names():
        return

    columns = {col["name"] for col in inspector.get_columns("pending_connections")}
    with op.batch_alter_table("pending_connections") as batch:
        if "refresh_token" not in columns:
            batch.add_column(sa.Column("refresh_token", sa.Text(), nullable=True))
        if "scopes" not in columns:
            batch.add_column(sa.Column("scopes", sa.Text(), nullable=True))

    # One-time OAuth state nonces. `init_db` creates this legacy table via
    # create_all on boot, so skip it when already present; creating it here as
    # well keeps a standalone `alembic upgrade head` self-contained.
    if "oauth_state_nonces" not in inspector.get_table_names():
        op.create_table(
            "oauth_state_nonces",
            sa.Column("jti", sa.String(64), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("slug", sa.String(20), nullable=False),
            sa.Column("expires_at", sa.DateTime(), nullable=False),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("jti"),
        )
        op.create_index(
            "ix_oauth_state_nonces_user_id", "oauth_state_nonces", ["user_id"]
        )

    rows = bind.execute(
        sa.text("SELECT id, access_token, refresh_token FROM pending_connections")
    ).mappings().all()
    if not rows:
        return

    encrypted_without_key = any(
        crypto.is_encrypted(row["access_token"]) or crypto.is_encrypted(row["refresh_token"])
        for row in rows
    )
    if crypto.validate_key() is not None:
        if encrypted_without_key:
            raise RuntimeError(
                "pending_connections contains encrypted tokens but "
                "TOKEN_ENCRYPTION_KEY is missing or invalid; refusing to "
                "interpret ciphertext as plaintext"
            )
        return

    for row in rows:
        updates: dict[str, str] = {}
        for col in ("access_token", "refresh_token"):
            value = row[col]
            if value and not crypto.is_encrypted(value):
                updates[col] = crypto.encrypt(value)
        if not updates:
            continue
        assignments = ", ".join(f"{col} = :{col}" for col in updates)
        bind.execute(
            sa.text(f"UPDATE pending_connections SET {assignments} WHERE id = :id"),
            {**updates, "id": row["id"]},
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "pending_connections" not in inspector.get_table_names():
        return

    columns = {col["name"] for col in inspector.get_columns("pending_connections")}
    if "access_token" in columns and crypto.validate_key() is None:
        rows = bind.execute(
            sa.text("SELECT id, access_token FROM pending_connections")
        ).mappings().all()
        for row in rows:
            if crypto.is_encrypted(row["access_token"]):
                bind.execute(
                    sa.text("UPDATE pending_connections SET access_token = :token WHERE id = :id"),
                    {
                        "token": crypto.decrypt(row["access_token"]),
                        "id": row["id"],
                    },
                )
    elif "access_token" in columns:
        rows = bind.execute(
            sa.text("SELECT access_token FROM pending_connections")
        ).all()
        if any(crypto.is_encrypted(row[0]) for row in rows):
            raise RuntimeError(
                "Cannot downgrade encrypted pending tokens without a valid "
                "TOKEN_ENCRYPTION_KEY"
            )

    with op.batch_alter_table("pending_connections") as batch:
        if "refresh_token" in columns:
            batch.drop_column("refresh_token")
        if "scopes" in columns:
            batch.drop_column("scopes")
