from __future__ import annotations

import math
import secrets
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import settings
from app.core.security import hash_password, verify_password
from app.core.timeutils import utcnow
from app.models.email_verification import EmailVerificationOTP
from app.models.user import User


class VerificationError(Exception):
    def __init__(
        self,
        status_code: int,
        detail: str,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.status_code = status_code
        self.detail = detail
        self.headers = headers or {}
        super().__init__(detail)


def normalize_email(value: str) -> str:
    return value.strip().lower()


def find_user_by_email(db: Session, email: str) -> User | None:
    return db.scalar(select(User).where(func.lower(User.email) == normalize_email(email)))


def generate_code() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


def issue_code(db: Session, user: User, *, email: str | None = None) -> str:
    now = utcnow()
    active = db.scalars(
        select(EmailVerificationOTP).where(
            EmailVerificationOTP.user_id == user.id,
            EmailVerificationOTP.consumed_at.is_(None),
        )
    ).all()
    for row in active:
        row.consumed_at = now

    code = generate_code()
    db.add(
        EmailVerificationOTP(
            user_id=user.id,
            email=normalize_email(email or user.email),
            otp_hash=hash_password(code),
            expires_at=now
            + timedelta(minutes=settings.email_verification_expire_minutes),
            attempts=0,
        )
    )
    db.flush()
    return code


def ensure_send_allowed(db: Session, email: str) -> None:
    email = normalize_email(email)
    now = utcnow()
    window_start = now - timedelta(hours=1)
    rows = db.scalars(
        select(EmailVerificationOTP)
        .where(
            EmailVerificationOTP.email == email,
            EmailVerificationOTP.created_at >= window_start,
        )
        .order_by(EmailVerificationOTP.created_at.desc())
    ).all()
    if not rows:
        return

    elapsed = (now - rows[0].created_at).total_seconds()
    cooldown = settings.email_verification_resend_cooldown_seconds
    if elapsed < cooldown:
        retry_after = max(1, math.ceil(cooldown - elapsed))
        raise VerificationError(
            429,
            f"Please wait {retry_after} seconds before requesting another code.",
            {"Retry-After": str(retry_after)},
        )
    if len(rows) >= settings.email_verification_max_requests_per_hour:
        raise VerificationError(
            429,
            "Too many verification codes requested. Please try again later.",
            {"Retry-After": "3600"},
        )


def verify_code(db: Session, email: str, code: str) -> str:
    email = normalize_email(email)
    user = find_user_by_email(db, email)
    if user is None:
        raise VerificationError(
            400, "No active verification code was found for that email address."
        )
    if user.email_verified:
        return "already_verified"
    if not user.is_active:
        raise VerificationError(403, "Inactive account")

    row = db.scalar(
        select(EmailVerificationOTP)
        .where(
            EmailVerificationOTP.email == email,
            EmailVerificationOTP.consumed_at.is_(None),
        )
        .order_by(EmailVerificationOTP.created_at.desc())
    )
    if row is None:
        raise VerificationError(
            400, "No active verification code. Request a new code to continue."
        )

    now = utcnow()
    if row.expires_at <= now:
        row.consumed_at = now
        db.commit()
        raise VerificationError(400, "This code has expired. Request a new code.")

    max_attempts = settings.email_verification_max_attempts
    if row.attempts >= max_attempts:
        row.consumed_at = now
        db.commit()
        raise VerificationError(
            429, "Too many incorrect attempts. Request a new code."
        )

    if not verify_password(code, row.otp_hash):
        row.attempts += 1
        remaining = max_attempts - row.attempts
        if remaining <= 0:
            row.consumed_at = now
            db.commit()
            raise VerificationError(
                429, "Too many incorrect attempts. Request a new code."
            )
        db.commit()
        raise VerificationError(
            400, f"Incorrect code. {remaining} attempts remaining."
        )

    row.consumed_at = now
    user.email_verified = True
    db.commit()
    return "verified"
