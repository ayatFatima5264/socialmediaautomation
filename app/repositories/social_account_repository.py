"""Data access for connected social accounts, scoped to a user.

Supports multiple LinkedIn destination rows per user (personal + company pages).
Other platforms remain one-row-per-user-per-platform at the service layer.
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.social_account import SocialAccount
from app.schemas.post import Platform


class SocialAccountRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def list_for_user(self, user_id: int) -> list[SocialAccount]:
        return list(
            self.db.scalars(
                select(SocialAccount)
                .where(SocialAccount.user_id == user_id)
                .order_by(SocialAccount.platform, SocialAccount.id)
            ).all()
        )

    def list_for_platform(self, user_id: int, platform: Platform) -> list[SocialAccount]:
        return list(
            self.db.scalars(
                select(SocialAccount)
                .where(
                    SocialAccount.user_id == user_id,
                    SocialAccount.platform == platform.value,
                )
                .order_by(SocialAccount.id)
            ).all()
        )

    def get(self, user_id: int, platform: Platform) -> SocialAccount | None:
        """First account for platform. For LinkedIn prefer personal row for legacy callers."""
        rows = self.list_for_platform(user_id, platform)
        if not rows:
            return None
        if platform == Platform.linkedin:
            for row in rows:
                if not str(row.account_id).startswith("org:"):
                    return row
        return rows[0]

    def get_by_account_id(self, user_id: int, platform: Platform, account_id: str) -> SocialAccount | None:
        return self.db.scalars(
            select(SocialAccount).where(
                SocialAccount.user_id == user_id,
                SocialAccount.platform == platform.value,
                SocialAccount.account_id == account_id,
            )
        ).first()

    def get_linkedin_personal(self, user_id: int) -> SocialAccount | None:
        rows = self.list_for_platform(user_id, Platform.linkedin)
        for row in rows:
            if not str(row.account_id).startswith("org:"):
                return row
        return None

    def get_linkedin_org(self, user_id: int, organization_id: str) -> SocialAccount | None:
        return self.get_by_account_id(user_id, Platform.linkedin, f"org:{organization_id}")

    def exists(self, user_id: int, platform: Platform) -> bool:
        return self.get(user_id, platform) is not None

    def add(self, account: SocialAccount) -> SocialAccount:
        self.db.add(account)
        self.db.commit()
        self.db.refresh(account)
        return account

    def save(self, account: SocialAccount) -> SocialAccount:
        self.db.commit()
        self.db.refresh(account)
        return account

    def delete(self, account: SocialAccount) -> None:
        self.db.delete(account)
        self.db.commit()
