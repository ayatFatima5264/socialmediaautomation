"""Auth/user API schemas."""
from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field


class UserCreate(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=72)
    full_name: str | None = Field(default=None, max_length=255)


class UserUpdate(BaseModel):
    """Fields a signed-in user may change about their own account.

    Deliberately narrow. Email changes go through verification, and password
    changes go through the existing reset-token flow rather than a plain field
    here.
    """

    full_name: str | None = Field(default=None, max_length=255)


class UserRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    email: EmailStr
    full_name: str | None
    is_active: bool
    email_verified: bool
    onboarding_completed: bool
    created_at: datetime


class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"


class ForgotPasswordRequest(BaseModel):
    email: EmailStr


class ResetPasswordRequest(BaseModel):
    token: str = Field(min_length=10)
    password: str = Field(min_length=8, max_length=72)


class VerifyEmailRequest(BaseModel):
    email: EmailStr
    otp: str = Field(pattern=r"^\d{6}$")


class ResendVerificationRequest(BaseModel):
    email: EmailStr


class ChangeVerificationEmailRequest(BaseModel):
    current_email: EmailStr
    new_email: EmailStr
    password: str = Field(min_length=8, max_length=72)


class MessageResponse(BaseModel):
    message: str


# The word a user must type to confirm account deletion. Deliberately not
# localized: it is a deliberate-action check, not a message to be read.
DELETE_CONFIRMATION = "DELETE"


class DeleteAccountRequest(BaseModel):
    """Confirmation for permanent account deletion.

    The account deleted is always the one the bearer token authenticates — this
    body carries no user id, deliberately, so it cannot name someone else.
    `confirmation` must be exactly "DELETE": deletion is irreversible, and a
    typed word is what separates it from a mis-click on a button.
    """

    confirmation: str = Field(
        description=f'Must be exactly "{DELETE_CONFIRMATION}".',
        max_length=20,
    )
