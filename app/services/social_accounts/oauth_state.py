"""Signed, one-time-use OAuth `state` tokens.

The `state` round-tripped through the provider must (a) identify the user who
started the flow — the public callback has no auth header — (b) carry the PKCE
code_verifier so the token exchange is stateless, and (c) be impossible to
replay or redirect into another browser/user session.

To that end each state carries a random JTI, and a matching one-time nonce row
is stored when the flow starts. The callback consumes that row atomically, and
also checks a short-lived HttpOnly cookie set on the browser that initiated the
connect. Signature uses a dedicated `OAUTH_STATE_SECRET` in production so login
tokens and OAuth states are cryptographically distinct.
"""
from __future__ import annotations

import logging
import secrets
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import Response
from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.config import settings
from app.core.timeutils import utcnow
from app.models.oauth_state import OAuthStateNonce

logger = logging.getLogger(__name__)

# OAuth round-trips are quick; keep the window tight to limit replay.
_STATE_TTL_MINUTES = 15
STATE_COOKIE_NAME = "xelobot_oauth_state"


def _signing_key() -> str:
    key = (settings.oauth_state_secret or "").strip()
    if key:
        return key
    if settings.is_production:
        raise RuntimeError("OAUTH_STATE_SECRET is required in production")
    return settings.jwt_secret


def new_jti() -> str:
    return secrets.token_urlsafe(24)


def encode_state(
    *,
    user_id: int,
    slug: str,
    code_verifier: str | None,
    intent: str | None = None,
    jti: str | None = None,
) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user_id),
        "slug": slug,
        "cv": code_verifier,
        "intent": intent,
        "jti": jti or new_jti(),
        "iat": now,
        "exp": now + timedelta(minutes=_STATE_TTL_MINUTES),
    }
    return jwt.encode(payload, _signing_key(), algorithm=settings.jwt_algorithm)


def decode_state(state: str) -> dict:
    """Return {user_id, slug, code_verifier, intent, jti}. Raises PyJWTError."""
    data = jwt.decode(
        state,
        _signing_key(),
        algorithms=[settings.jwt_algorithm],
        options={"require": ["sub", "exp", "jti"]},
    )
    return {
        "user_id": int(data["sub"]),
        "slug": data.get("slug"),
        "code_verifier": data.get("cv"),
        "intent": data.get("intent"),
        "jti": data["jti"],
    }


def mint_nonce(db: Session, *, jti: str, user_id: int, slug: str) -> None:
    """Record a state's JTI so the callback can consume it exactly once."""
    db.execute(delete(OAuthStateNonce).where(OAuthStateNonce.expires_at <= utcnow()))
    db.add(
        OAuthStateNonce(
            jti=jti,
            user_id=user_id,
            slug=slug,
            expires_at=utcnow() + timedelta(minutes=_STATE_TTL_MINUTES),
        )
    )
    db.commit()


def consume_nonce(db: Session, *, jti: str, user_id: int, slug: str) -> bool:
    """Atomically consume a live nonce; False means replayed/expired/wrong user."""
    result = db.execute(
        delete(OAuthStateNonce).where(
            OAuthStateNonce.jti == jti,
            OAuthStateNonce.user_id == user_id,
            OAuthStateNonce.slug == slug,
            OAuthStateNonce.expires_at > utcnow(),
        )
    )
    db.commit()
    return result.rowcount == 1


def encode_session_cookie(*, jti: str, user_id: int) -> str:
    now = datetime.now(timezone.utc)
    return jwt.encode(
        {"sub": str(user_id), "jti": jti, "iat": now,
         "exp": now + timedelta(minutes=_STATE_TTL_MINUTES)},
        _signing_key(),
        algorithm=settings.jwt_algorithm,
    )


def set_state_cookie(response: Response, *, jti: str, user_id: int) -> None:
    response.set_cookie(
        STATE_COOKIE_NAME,
        encode_session_cookie(jti=jti, user_id=user_id),
        max_age=_STATE_TTL_MINUTES * 60,
        httponly=True,
        samesite="lax",
        secure=settings.is_production,
        path="/",
    )


def clear_state_cookie(response: Response) -> None:
    response.delete_cookie(
        STATE_COOKIE_NAME,
        path="/",
        httponly=True,
        samesite="lax",
        secure=settings.is_production,
    )


def verify_state_cookie(
    cookie: str | None, *, jti: str, user_id: int, required: bool
) -> bool:
    """Check the browser that started this flow is the one completing it.

    In production the cookie is mandatory; in development/test it is checked
    when present so direct callback calls remain convenient without weakening
    the deployed flow.
    """
    if not cookie:
        return not required
    try:
        data = jwt.decode(
            cookie,
            _signing_key(),
            algorithms=[settings.jwt_algorithm],
            options={"require": ["sub", "jti", "exp"]},
        )
    except jwt.PyJWTError:
        return False
    return data["jti"] == jti and str(data["sub"]) == str(user_id)
