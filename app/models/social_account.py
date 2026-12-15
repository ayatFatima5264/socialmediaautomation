"""SocialAccount ORM model — a user's connected platform account.

Holds the per-account credentials the publisher adapters need (access token +
the platform's account/page ids) plus the display metadata the Accounts UI
shows (username, display name, avatar, status, sync times).

One row per (user, platform) — LinkedIn supports multiple destinations
(personal profile and company pages) by using account_id as the destination
identifier. Tokens are stored here so the background scheduler can publish
without the user present; they are never returned by the API (see
schemas.social_account.SocialAccountRead).

Tokens are encrypted at rest: `access_token` and `refresh_token` use the
`EncryptedString` column type, so they are ciphertext in the database and plain
values everywhere in the app. See app/core/crypto.py for the key handling.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.crypto import EncryptedString
from app.database import Base
from app.schemas.social_account import AccountStatus


class SocialAccount(Base):
    __tablename__ = "social_accounts"
    __table_args__ = (
        UniqueConstraint("user_id", "platform", "account_id", name="uq_social_account_user_platform_account"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )

    platform: Mapped[str] = mapped_column(String(20), nullable=False, index=True)

    account_id: Mapped[str] = mapped_column(String(255), nullable=False)
    page_id: Mapped[str | None] = mapped_column(String(255), default=None)
    platform_user_id: Mapped[str | None] = mapped_column(
        String(255), index=True, default=None
    )

    username: Mapped[str | None] = mapped_column(String(255), default=None)
    display_name: Mapped[str | None] = mapped_column(String(255), default=None)
    profile_picture: Mapped[str | None] = mapped_column(Text, default=None)

    access_token: Mapped[str] = mapped_column(EncryptedString, nullable=False)
    refresh_token: Mapped[str | None] = mapped_column(EncryptedString, default=None)
    token_expires_at: Mapped[datetime | None] = mapped_column(DateTime, default=None)
    scopes: Mapped[str | None] = mapped_column(Text, default=None)

    status: Mapped[str] = mapped_column(
        String(20), default=AccountStatus.connected.value, nullable=False
    )
    connected_at: Mapped[datetime | None] = mapped_column(DateTime, default=None)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime, default=None)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    def __repr__(self) -> str:  # pragma: no cover
        return (
            f"<SocialAccount id={self.id} user={self.user_id} "
            f"platform={self.platform} username={self.username!r} "
            f"status={self.status}>"
        )
