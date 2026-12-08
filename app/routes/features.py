"""Authenticated feature visibility for the app shell."""
from __future__ import annotations

from fastapi import APIRouter, Depends

from app.core.deps import get_current_user
from app.core.feature_gates import feature_payload
from app.models.user import User

router = APIRouter(prefix="/api", tags=["features"])


@router.get("/features")
def get_features(user: User = Depends(get_current_user)) -> dict:
    """Return the features this signed-in user may navigate to.

    The frontend uses this response to hide nav items and guard routes. It is
    intentionally authenticated rather than public: the allowlist is per user.
    """
    return {"features": feature_payload(user.id)}
