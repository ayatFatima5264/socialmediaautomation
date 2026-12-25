"""One-time-use nonces for OAuth `state` tokens.

A signed JWT alone can be replayed within its 15-minute lifetime: a captured
callback URL could be opened a second time and mint another connection. Storing
the JTI in the database lets the callback consume it exactly once, atomically,
across processes. The rows expire with the state and are pruned opportunistically.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class OAuthStateNonce(Base):
    __tablename__ = "oauth_state_nonces"

    jti: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    slug: Mapped[str] = mapped_column(String(20), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    def __repr__(self) -> str:  # pragma: no cover
        return f"<OAuthStateNonce user={self.user_id} slug={self.slug}>"
