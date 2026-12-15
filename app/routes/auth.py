"""Authentication endpoints: register, login (JWT), current user, email
verification, and the email-based password reset flow."""
from __future__ import annotations

import logging

import jwt
from fastapi import APIRouter, Depends, HTTPException, Response, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.core.deps import get_current_user
from app.core.security import (
    create_access_token,
    create_reset_token,
    decode_reset_token,
    hash_password,
    verify_password,
)
from app.database import get_db
from app.models.user import User
from app.schemas.user import (
    DELETE_CONFIRMATION,
    ChangeVerificationEmailRequest,
    DeleteAccountRequest,
    ForgotPasswordRequest,
    MessageResponse,
    ResendVerificationRequest,
    ResetPasswordRequest,
    Token,
    UserCreate,
    UserRead,
    UserUpdate,
    VerifyEmailRequest,
)
from app.services import account_deletion, email_service, verification_service
from app.services.verification_service import VerificationError

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/auth", tags=["auth"])


def _email_taken(db: Session, email: str) -> bool:
    return (
        db.scalar(
            select(User.id).where(
                func.lower(User.email)
                == verification_service.normalize_email(email)
            )
        )
        is not None
    )


def _verification_http_error(exc: VerificationError) -> HTTPException:
    return HTTPException(
        status_code=exc.status_code, detail=exc.detail, headers=exc.headers or None
    )


def _delivery_failed() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="We could not send the verification email. Check the SMTP configuration and try again.",
    )


@router.post("/register", response_model=UserRead, status_code=status.HTTP_201_CREATED)
def register(data: UserCreate, db: Session = Depends(get_db)) -> User:
    email = verification_service.normalize_email(data.email)
    if _email_taken(db, email):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email already registered",
        )

    user = User(
        email=email,
        full_name=data.full_name,
        hashed_password=hash_password(data.password),
        email_verified=not settings.email_verification_required,
    )
    db.add(user)
    db.flush()

    if settings.email_verification_required:
        code = verification_service.issue_code(db, user)
        if not email_service.send_verification_otp(user.email, code):
            db.rollback()
            raise _delivery_failed()

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email already registered",
        ) from exc
    db.refresh(user)
    return user


@router.post("/verify-email", response_model=MessageResponse)
def verify_email(data: VerifyEmailRequest, db: Session = Depends(get_db)) -> MessageResponse:
    try:
        result = verification_service.verify_code(db, data.email, data.otp)
    except VerificationError as exc:
        raise _verification_http_error(exc) from exc
    if result == "already_verified":
        return MessageResponse(message="Your email is already verified.")
    return MessageResponse(
        message="Email verified successfully. You can now sign in to Xelobot."
    )


@router.post("/resend-verification", response_model=MessageResponse)
def resend_verification(
    data: ResendVerificationRequest,
    response: Response,
    db: Session = Depends(get_db),
) -> MessageResponse:
    email = verification_service.normalize_email(data.email)
    user = verification_service.find_user_by_email(db, email)
    if user is None or not user.is_active or user.email_verified:
        return MessageResponse(
            message="If this email still needs verification, a new code has been sent."
        )

    try:
        verification_service.ensure_send_allowed(db, email)
    except VerificationError as exc:
        response.headers.update(exc.headers)
        raise _verification_http_error(exc) from exc

    code = verification_service.issue_code(db, user, email=email)
    if not email_service.send_verification_otp(user.email, code):
        db.rollback()
        raise _delivery_failed()

    db.commit()
    response.headers["Retry-After"] = str(
        settings.email_verification_resend_cooldown_seconds
    )
    return MessageResponse(message="A new verification code has been sent.")


@router.post("/change-verification-email", response_model=MessageResponse)
def change_verification_email(
    data: ChangeVerificationEmailRequest,
    response: Response,
    db: Session = Depends(get_db),
) -> MessageResponse:
    current_email = verification_service.normalize_email(data.current_email)
    new_email = verification_service.normalize_email(data.new_email)
    user = verification_service.find_user_by_email(db, current_email)
    if user is None or not verify_password(data.password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
        )
    if user.email_verified:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This account is already verified.",
        )
    if new_email == current_email:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Enter a different email address.",
        )
    existing = verification_service.find_user_by_email(db, new_email)
    if existing is not None and existing.id != user.id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email already registered",
        )

    try:
        verification_service.ensure_send_allowed(db, new_email)
    except VerificationError as exc:
        response.headers.update(exc.headers)
        raise _verification_http_error(exc) from exc

    user.email = new_email
    user.email_verified = False
    code = verification_service.issue_code(db, user, email=new_email)
    if not email_service.send_verification_otp(user.email, code):
        db.rollback()
        raise _delivery_failed()

    db.commit()
    response.headers["Retry-After"] = str(
        settings.email_verification_resend_cooldown_seconds
    )
    return MessageResponse(message="Verification code sent to the new email address.")


@router.post("/login", response_model=Token)
def login(
    form: OAuth2PasswordRequestForm = Depends(),
    db: Session = Depends(get_db),
) -> Token:
    """OAuth2 password flow. `username` field is the user's email."""
    email = verification_service.normalize_email(form.username)
    user = db.scalar(select(User).where(func.lower(User.email) == email))
    if not user or not verify_password(form.password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Inactive account"
        )
    if settings.email_verification_required and not user.email_verified:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Please verify your email before signing in.",
        )
    return Token(access_token=create_access_token(user.id))


@router.get("/me", response_model=UserRead)
def read_me(current_user: User = Depends(get_current_user)) -> User:
    return current_user


@router.patch("/me", response_model=UserRead)
def update_me(
    data: UserUpdate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> User:
    """Update the signed-in user's own profile.

    Only fields present in the request body are touched, so a client sending
    just `full_name` can't accidentally null out anything else.
    """
    fields = data.model_dump(exclude_unset=True)

    if "full_name" in fields:
        name = (fields["full_name"] or "").strip()
        # Treat an all-whitespace name as "cleared" rather than storing blanks.
        current_user.full_name = name or None

    db.commit()
    db.refresh(current_user)
    return current_user


@router.delete("/me", response_model=MessageResponse)
def delete_me(
    data: DeleteAccountRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MessageResponse:
    """Permanently delete the signed-in user's account and all of their data.

    Multi-tenancy: the account deleted is the one `get_current_user` resolved
    from the bearer token. The request body carries no user id and none is
    accepted, so there is no input a client could vary to reach another account.

    The typed confirmation is checked server-side as well as in the UI — a modal
    is a convenience, not a control, and this endpoint is reachable without one.
    """
    if data.confirmation.strip() != DELETE_CONFIRMATION:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f'Type "{DELETE_CONFIRMATION}" to confirm deleting your account.',
        )

    account_deletion.delete_user_account(db, current_user)
    return MessageResponse(
        message=(
            "Your account and all of its data have been permanently deleted. "
            "Any connected social accounts have been disconnected and their "
            "access tokens erased."
        )
    )


@router.post("/forgot-password", response_model=MessageResponse)
def forgot_password(
    data: ForgotPasswordRequest, db: Session = Depends(get_db)
) -> MessageResponse:
    """Email a password-reset link if the account exists.

    Always returns the same generic message so the endpoint can't be used to
    discover which emails are registered (no user enumeration).
    """
    email = verification_service.normalize_email(data.email)
    user = db.scalar(select(User).where(func.lower(User.email) == email))
    if user and user.is_active:
        token = create_reset_token(user.id)
        reset_link = f"{settings.frontend_url.rstrip('/')}/reset-password?token={token}"
        email_service.send_password_reset(user.email, reset_link)
    else:
        logger.info("Password reset requested for unknown/inactive email: %s", email)
    return MessageResponse(
        message="If an account exists for that email, we've sent password reset instructions."
    )


@router.post("/reset-password", response_model=MessageResponse)
def reset_password(
    data: ResetPasswordRequest, db: Session = Depends(get_db)
) -> MessageResponse:
    """Set a new password using a valid reset token."""
    invalid = HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail="This reset link is invalid or has expired. Please request a new one.",
    )
    try:
        payload = decode_reset_token(data.token)
    except jwt.PyJWTError as exc:
        raise invalid from exc

    subject = payload.get("sub")
    user = db.get(User, int(subject)) if subject is not None else None
    if user is None or not user.is_active:
        raise invalid

    user.hashed_password = hash_password(data.password)
    db.commit()
    logger.info("Password reset completed for user %s", user.id)
    return MessageResponse(
        message="Your password has been reset. You can now sign in with your new password."
    )
