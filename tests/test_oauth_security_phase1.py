"""Phase 1 P0 OAuth security and token-lifecycle tests.

Everything runs against throwaway SQLite databases and a stubbed HTTP transport:
no provider calls, no production migrations, no real credentials or posts.
"""
from __future__ import annotations

import contextlib
import importlib.util
import logging
from unittest import mock
from datetime import timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import jwt
import pytest
from alembic import command
from alembic.config import Config
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect as sa_inspect, text
from sqlalchemy.orm import Session, sessionmaker

from app.config import settings
from app.core import crypto
from app.core.timeutils import utcnow
from app.database import Base, get_db
from app.main import app
from app.models.oauth_state import OAuthStateNonce
from app.models.pending_connection import PendingConnection
from app.models.social_account import SocialAccount
from app.models.user import User
from app.schemas.post import Platform
from app.schemas.social_account import AccountStatus
from app.services.social_accounts import oauth_state, pending, service
from app.services.social_accounts.base import OAuthError, OAuthTokens, ProfileInfo
from app.services.social_accounts.registry import get_provider

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture()
def db_factory(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'oauth_security.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine, autoflush=False, autocommit=False)
    engine.dispose()


@pytest.fixture()
def encryption_key(monkeypatch):
    key = Fernet.generate_key().decode()
    monkeypatch.setattr(settings, "token_encryption_key", key)
    crypto.reset_cache()
    yield key
    crypto.reset_cache()


@pytest.fixture()
def client(db_factory):
    def override_get_db():
        db = db_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.fixture()
def state_secret(monkeypatch):
    secret = "oauth-state-only-secret-value-long-enough-for-hs256"
    monkeypatch.setattr(settings, "oauth_state_secret", secret)
    return secret


def _jti_of(state: str) -> str:
    return oauth_state.decode_state(state)["jti"]


def _register(client, email="phase1@example.com"):
    client.post(
        "/auth/register",
        json={"email": email, "password": "correct-horse", "full_name": "Phase One"},
    )
    token = client.post(
        "/auth/login", data={"username": email, "password": "correct-horse"}
    ).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _user_id(client, headers) -> int:
    return client.get("/auth/me", headers=headers).json()["id"]


def _mock_httpx(monkeypatch, handler):
    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda *a, **kw: real_client(
            *a, **{**kw, "transport": httpx.MockTransport(handler)}
        ),
    )


@contextlib.contextmanager
def _production_env(monkeypatch):
    monkeypatch.setattr(settings, "environment", "production")
    monkeypatch.delenv("RENDER", raising=False)
    monkeypatch.setattr(settings, "jwt_secret", "strong-production-jwt-secret-value")
    monkeypatch.setattr(
        settings, "oauth_state_secret", "distinct-oauth-state-secret-long-enough"
    )
    key = Fernet.generate_key().decode()
    monkeypatch.setattr(settings, "token_encryption_key", key)
    monkeypatch.setattr(settings, "backend_url", "https://api.real-example.org")
    monkeypatch.setattr(settings, "frontend_url", "https://app.real-example.org")
    monkeypatch.setattr(
        settings,
        "database_url",
        "postgresql+psycopg://user:pass@ep-example.neon.tech/neondb",
    )
    for name in (
        "meta_redirect_uri",
        "instagram_redirect_uri",
        "pinterest_redirect_uri",
        "threads_redirect_uri",
    ):
        monkeypatch.setattr(settings, name, None)
    crypto.reset_cache()
    try:
        yield
    finally:
        crypto.reset_cache()


# ---------------------------------------------------------------------------
# 1 & 2. Facebook / Instagram short-lived exchange and long-lived renewal
# ---------------------------------------------------------------------------
@pytest.mark.anyio
@pytest.mark.parametrize("slug", ["facebook", "instagram"])
async def test_meta_code_exchange_upgrades_to_long_lived_token(monkeypatch, slug):
    monkeypatch.setattr(settings, "meta_app_id", "meta-app-id")
    monkeypatch.setattr(settings, "meta_app_secret", "meta-app-secret")
    calls: list[tuple[str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        if params.get("grant_type") == "fb_exchange_token":
            calls.append(("exchange", params))
            return httpx.Response(
                200, json={"access_token": "long-lived-token", "expires_in": 5184000}
            )
        if request.url.path.endswith("/me/permissions"):
            calls.append(("permissions", params))
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"permission": "pages_show_list", "status": "granted"},
                        {"permission": "pages_manage_posts", "status": "granted"},
                        {"permission": "instagram_basic", "status": "denied"},
                    ]
                },
            )
        calls.append(("code", params))
        return httpx.Response(
            200, json={"access_token": "short-lived-token", "expires_in": 3600}
        )

    _mock_httpx(monkeypatch, handler)
    provider = get_provider(Platform(slug) if slug != "facebook" else Platform.facebook)
    tokens = await provider.exchange_code("auth-code")

    assert tokens.access_token == "long-lived-token"
    assert tokens.expires_in == 5184000
    assert [name for name, _ in calls] == ["code", "exchange", "permissions"]
    assert calls[1][1]["fb_exchange_token"] == "short-lived-token"
    assert calls[1][1]["grant_type"] == "fb_exchange_token"
    assert calls[1][1]["client_id"] == "meta-app-id"
    assert calls[1][1]["client_secret"] == "meta-app-secret"
    assert tokens.raw["scope"] == "pages_show_list,pages_manage_posts"


@pytest.mark.anyio
@pytest.mark.parametrize("slug", ["facebook", "instagram"])
async def test_meta_renewal_uses_fb_exchange_token_updates_expiry_and_preserves_scopes(
    db_factory, monkeypatch, encryption_key, slug
):
    monkeypatch.setattr(settings, "meta_app_id", "meta-app-id")
    monkeypatch.setattr(settings, "meta_app_secret", "meta-app-secret")
    calls: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        calls.append(params)
        return httpx.Response(
            200, json={"access_token": "renewed-long-lived", "expires_in": 5184000}
        )

    _mock_httpx(monkeypatch, handler)
    platform = Platform.facebook if slug == "facebook" else Platform.instagram
    db = db_factory()
    try:
        db.add(User(id=1, email="meta@example.com", hashed_password="x", is_active=True))
        account = SocialAccount(
            user_id=1,
            platform=platform.value,
            account_id="meta-user-1",
            platform_user_id="fb-user-1",
            access_token="old-long-lived",
            scopes="pages_show_list,pages_manage_posts",
            token_expires_at=utcnow() + timedelta(days=1),
            status=AccountStatus.connected.value,
        )
        db.add(account)
        db.commit()
        account_id = account.id
        db.expunge_all()

        loaded = db.get(SocialAccount, account_id)
        await service.refresh_tokens(db, loaded)
        db.expunge_all()

        fresh = db.get(SocialAccount, account_id)
        assert fresh.access_token == "renewed-long-lived"
        assert fresh.token_expires_at > utcnow() + timedelta(days=55)
        assert fresh.scopes == "pages_show_list,pages_manage_posts"
        assert fresh.platform_user_id == "fb-user-1"
        assert fresh.refresh_token is None
        stored = db.execute(
            text("SELECT access_token FROM social_accounts WHERE id = :id"),
            {"id": account_id},
        ).scalar_one()
        assert stored.startswith(crypto.PREFIX)
        assert "renewed-long-lived" not in stored
    finally:
        db.close()

    assert len(calls) == 1
    assert calls[0]["grant_type"] == "fb_exchange_token"
    assert calls[0]["fb_exchange_token"] == "old-long-lived"


@pytest.mark.anyio
@pytest.mark.parametrize("slug", ["facebook", "instagram"])
async def test_meta_exchange_fails_closed_without_app_credentials(monkeypatch, slug):
    monkeypatch.setattr(settings, "meta_app_id", None)
    monkeypatch.setattr(settings, "meta_app_secret", None)
    provider = get_provider(Platform.facebook if slug == "facebook" else Platform.instagram)
    with pytest.raises(OAuthError, match="META_APP_ID and META_APP_SECRET"):
        await provider.exchange_code("short-token-secret")


# ---------------------------------------------------------------------------
# 3. Scope parsing and accurate required publishing scopes
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("pages_show_list,pages_manage_posts", {"pages_show_list", "pages_manage_posts"}),
        ("tweet.read tweet.write", {"tweet.read", "tweet.write"}),
        (" instagram_basic, instagram_content_publish  pages_show_list ", {
            "instagram_basic", "instagram_content_publish", "pages_show_list"
        }),
        (None, set()),
        ("", set()),
    ],
)
def test_granted_scopes_accepts_comma_and_whitespace(db_factory, raw, expected):
    account = SocialAccount(
        user_id=1, platform=Platform.facebook.value, access_token="t", scopes=raw
    )
    assert service.granted_scopes(account) == expected


def test_missing_required_scopes_does_not_assume_requested_scopes(db_factory):
    account = SocialAccount(
        user_id=1, platform=Platform.facebook.value, access_token="t", scopes=None
    )
    assert set(service.missing_required_scopes(account)) == {
        "pages_show_list", "pages_manage_posts"
    }
    account.scopes = "pages_show_list,pages_manage_posts"
    assert service.missing_required_scopes(account) == []
    account.scopes = "pages_show_list"
    assert service.missing_required_scopes(account) == ["pages_manage_posts"]


def test_required_publishing_scopes_for_every_platform(db_factory):
    assert get_provider(Platform.facebook).required_scopes == [
        "pages_show_list", "pages_manage_posts"
    ]
    assert get_provider(Platform.instagram).required_scopes == [
        "instagram_basic",
        "instagram_content_publish",
        "pages_show_list",
        "pages_read_engagement",
    ]
    linkedin = get_provider(Platform.linkedin)
    assert linkedin.required_scopes == ["openid", "profile", "w_member_social"]
    org = SocialAccount(
        user_id=1, platform=Platform.linkedin.value, account_id="org:1234"
    )
    assert set(linkedin.required_scopes_for(org)) == {
        "openid",
        "profile",
        "w_member_social",
        "r_organization_admin",
        "w_organization_social",
        "r_organization_social",
    }
    assert set(get_provider(Platform.pinterest).required_scopes) == {
        "boards:read", "boards:write", "pins:read", "pins:write"
    }
    assert get_provider(Platform.threads).required_scopes == [
        "threads_basic", "threads_content_publish"
    ]
    assert set(get_provider(Platform.twitter).required_scopes) == {
        "tweet.read", "tweet.write", "users.read", "offline.access", "media.write"
    }


@pytest.mark.anyio
async def test_connect_never_fabricates_scopes_when_provider_omits_them(
    client, db_factory, monkeypatch, encryption_key, state_secret
):
    monkeypatch.setattr(settings, "pinterest_client_id", "pin-id")
    monkeypatch.setattr(settings, "pinterest_client_secret", "pin-secret")
    monkeypatch.setattr(settings, "pinterest_sandbox", True)

    def handler(request: httpx.Request) -> httpx.Response:
        if "/oauth/token" in request.url.path:
            return httpx.Response(
                200,
                json={"access_token": "pin-token", "expires_in": 2592000},
            )
        return httpx.Response(200, json={"username": "pinner"})

    _mock_httpx(monkeypatch, handler)
    headers = _register(client, "nominted-scopes@example.com")
    connect = client.post("/api/social/pinterest/connect", headers=headers).json()
    state = parse_qs(urlparse(connect["authorize_url"]).query)["state"][0]
    cookie = oauth_state.encode_session_cookie(
        jti=_jti_of(state), user_id=_user_id(client, headers)
    )
    callback = client.get(
        "/api/auth/pinterest/callback",
        params={"code": "pin-code", "state": state},
        cookies={oauth_state.STATE_COOKIE_NAME: cookie},
        follow_redirects=False,
    )
    assert "connected=pinterest" in callback.headers["location"]

    db = db_factory()
    try:
        account = db.query(SocialAccount).one()
        assert account.scopes is None
        assert service.reauth_required(account) is True
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 4. Pending connection token security and account selection
# ---------------------------------------------------------------------------
def test_pending_row_encrypts_both_tokens_and_preserves_scopes(
    db_factory, encryption_key
):
    db = db_factory()
    try:
        db.add(User(id=1, email="pending@example.com", hashed_password="x", is_active=True))
        db.commit()
        tokens = OAuthTokens(
            access_token="pending-access-secret",
            refresh_token="pending-refresh-secret",
            expires_in=3600,
            raw={"scope": "boards:read, boards:write"},
        )
        row = pending.create(
            db,
            user_id=1,
            platform=Platform.pinterest,
            tokens=tokens,
            candidates=[ProfileInfo(account_id="c1", username="one")],
        )
        db.expunge_all()

        raw = db.execute(
            text("SELECT access_token, refresh_token, scopes FROM pending_connections")
        ).one()
        assert raw[0].startswith(crypto.PREFIX)
        assert raw[1].startswith(crypto.PREFIX)
        assert "pending-access-secret" not in raw[0]
        assert "pending-refresh-secret" not in raw[1]
        assert raw[2] == "boards:read, boards:write"

        loaded = db.get(PendingConnection, row.id)
        recovered = pending.tokens_of(loaded)
        assert recovered.access_token == "pending-access-secret"
        assert recovered.refresh_token == "pending-refresh-secret"
        assert recovered.raw["scope"] == "boards:read, boards:write"
    finally:
        db.close()


@pytest.mark.anyio
async def test_select_account_preserves_refresh_token_and_raw_scopes(
    client, db_factory, monkeypatch, encryption_key, state_secret
):
    monkeypatch.setattr(settings, "pinterest_client_id", "pin-id")
    monkeypatch.setattr(settings, "pinterest_client_secret", "pin-secret")
    monkeypatch.setattr(settings, "pinterest_sandbox", True)

    def handler(request: httpx.Request) -> httpx.Response:
        if "/oauth/token" in request.url.path:
            return httpx.Response(
                200,
                json={
                    "access_token": "chosen-access",
                    "refresh_token": "chosen-refresh",
                    "expires_in": 2592000,
                    "scope": "boards:read,boards:write,pins:read,pins:write",
                },
            )
        return httpx.Response(404, json={})

    _mock_httpx(monkeypatch, handler)

    async def fake_list_accounts(tokens):
        return [
            ProfileInfo(account_id="board-a", username="alpha"),
            ProfileInfo(account_id="board-b", username="beta"),
        ]

    monkeypatch.setattr(
        get_provider(Platform.pinterest), "list_accounts", fake_list_accounts
    )
    headers = _register(client, "select@example.com")
    connect = client.post("/api/social/pinterest/connect", headers=headers).json()
    state = parse_qs(urlparse(connect["authorize_url"]).query)["state"][0]
    cookie = oauth_state.encode_session_cookie(
        jti=_jti_of(state), user_id=_user_id(client, headers)
    )
    callback = client.get(
        "/api/auth/pinterest/callback",
        params={"code": "pin-code", "state": state},
        cookies={oauth_state.STATE_COOKIE_NAME: cookie},
        follow_redirects=False,
    )
    assert "select=pinterest" in callback.headers["location"]
    pending_id = parse_qs(urlparse(callback.headers["location"]).query)["pending"][0]

    pending_view = client.get(
        f"/api/social/connections/pending/{pending_id}", headers=headers
    )
    assert pending_view.status_code == 200
    assert "chosen-access" not in pending_view.text
    assert "chosen-refresh" not in pending_view.text

    selected = client.post(
        "/api/social/connections/select",
        json={"pending_id": pending_id, "account_id": "board-b"},
        headers=headers,
    )
    assert selected.status_code == 200
    assert "chosen-access" not in selected.text
    assert "chosen-refresh" not in selected.text

    db = db_factory()
    try:
        row = db.get(PendingConnection, pending_id)
        assert row is None
        account = db.query(SocialAccount).one()
        assert account.account_id == "board-b"
        assert account.access_token == "chosen-access"
        assert account.refresh_token == "chosen-refresh"
        assert account.scopes == "boards:read,boards:write,pins:read,pins:write"
        stored = db.execute(
            text("SELECT access_token, refresh_token FROM social_accounts")
        ).one()
        assert all(value.startswith(crypto.PREFIX) for value in stored)
    finally:
        db.close()


def test_ciphertext_is_never_treated_as_plaintext_without_a_key(monkeypatch):
    monkeypatch.setattr(settings, "token_encryption_key", None)
    crypto.reset_cache()
    try:
        ciphertext = crypto.PREFIX + "not-decryptable-without-key"
        with mock.patch.object(crypto.logger, "error") as log_error:
            assert crypto.decrypt(ciphertext) is None
        assert crypto.encrypt(ciphertext) == ciphertext
        log_error.assert_called_once()
        message = log_error.call_args[0][0]
        assert "TOKEN_ENCRYPTION_KEY" in message
        assert ciphertext not in message
    finally:
        crypto.reset_cache()


# ---------------------------------------------------------------------------
# 5. Production encryption enforcement
# ---------------------------------------------------------------------------
def test_production_missing_encryption_key_fails_closed(monkeypatch):
    with _production_env(monkeypatch):
        monkeypatch.setattr(settings, "token_encryption_key", None)
        with pytest.raises(RuntimeError, match="TOKEN_ENCRYPTION_KEY is required"):
            settings.validate_production_config()
        with pytest.raises(RuntimeError, match="refusing to store OAuth tokens in plaintext"):
            crypto.encrypt("production-token")


def test_production_invalid_encryption_key_fails_closed(monkeypatch):
    with _production_env(monkeypatch):
        monkeypatch.setattr(settings, "token_encryption_key", "not-a-fernet-key")
        with pytest.raises(RuntimeError, match="not a valid Fernet key"):
            settings.validate_production_config()
        with pytest.raises(RuntimeError, match="refusing to store OAuth tokens in plaintext"):
            crypto.encrypt("production-token")


def test_existing_key_keeps_encrypted_data_readable_during_rotation(monkeypatch):
    old_key = Fernet.generate_key().decode()
    new_key = Fernet.generate_key().decode()
    monkeypatch.setattr(settings, "token_encryption_key", old_key)
    crypto.reset_cache()
    encrypted = crypto.encrypt("existing-token")
    try:
        monkeypatch.setattr(settings, "token_encryption_key", f"{new_key},{old_key}")
        crypto.reset_cache()
        assert crypto.decrypt(encrypted) == "existing-token"
        rotated = crypto.encrypt("new-token")
        assert crypto.decrypt(rotated) == "new-token"
        assert encrypted != rotated
    finally:
        crypto.reset_cache()


# ---------------------------------------------------------------------------
# 6. OAuth state security (dedicated secret, one-time JTI, browser binding)
# ---------------------------------------------------------------------------
def test_oauth_state_uses_dedicated_secret(state_secret, monkeypatch):
    state = oauth_state.encode_state(
        user_id=7, slug="x", code_verifier="cv", intent=None
    )
    assert oauth_state.decode_state(state)["user_id"] == 7
    monkeypatch.setattr(settings, "oauth_state_secret", None)
    with pytest.raises(jwt.PyJWTError):
        oauth_state.decode_state(state)


@pytest.mark.anyio
async def test_callback_rejects_replayed_state_and_cookie(
    client, db_factory, monkeypatch, state_secret
):
    monkeypatch.setattr(settings, "threads_client_id", "id")
    monkeypatch.setattr(settings, "threads_client_secret", "secret")
    headers = _register(client, "replay@example.com")
    user_id = _user_id(client, headers)
    connect = client.post("/api/social/threads/connect", headers=headers).json()
    state = parse_qs(urlparse(connect["authorize_url"]).query)["state"][0]
    cookie = oauth_state.encode_session_cookie(jti=_jti_of(state), user_id=user_id)

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/access_token"):
            return httpx.Response(200, json={"access_token": "fake"})
        if path.endswith("/v1.0/me"):
            return httpx.Response(200, json={"id": "th-1", "username": "replay"})
        return httpx.Response(400, json={"error": "unexpected"})

    _mock_httpx(monkeypatch, handler)
    first = client.get(
        "/api/auth/threads/callback",
        params={"code": "code", "state": state},
        cookies={oauth_state.STATE_COOKIE_NAME: cookie},
        follow_redirects=False,
    )
    assert "connected=threads" in first.headers["location"]
    assert oauth_state.STATE_COOKIE_NAME in first.headers.get("set-cookie", "")
    assert "Max-Age=0" in first.headers.get("set-cookie", "") or "expires=" in first.headers.get("set-cookie", "").lower()

    replay = client.get(
        "/api/auth/threads/callback",
        params={"code": "code", "state": state},
        cookies={oauth_state.STATE_COOKIE_NAME: cookie},
        follow_redirects=False,
    )
    assert "Invalid+or+expired+authorization+state" in replay.headers["location"]
    db = db_factory()
    try:
        assert db.query(SocialAccount).count() == 1
    finally:
        db.close()


@pytest.mark.anyio
async def test_callback_rejects_tampered_and_expired_state(
    client, db_factory, monkeypatch, state_secret
):
    monkeypatch.setattr(settings, "threads_client_id", "id")
    monkeypatch.setattr(settings, "threads_client_secret", "secret")
    headers = _register(client, "tamper@example.com")
    user_id = _user_id(client, headers)
    connect = client.post("/api/social/threads/connect", headers=headers).json()
    state = parse_qs(urlparse(connect["authorize_url"]).query)["state"][0]
    cookie = oauth_state.encode_session_cookie(jti=_jti_of(state), user_id=user_id)

    tampered = state[:-3] + "xxx"
    r = client.get(
        "/api/auth/threads/callback",
        params={"code": "code", "state": tampered},
        cookies={oauth_state.STATE_COOKIE_NAME: cookie},
        follow_redirects=False,
    )
    assert "Invalid+or+expired+authorization+state" in r.headers["location"]

    expired = jwt.encode(
        {
            "sub": str(user_id),
            "slug": "threads",
            "cv": None,
            "intent": None,
            "jti": _jti_of(state),
            "iat": utcnow() - timedelta(hours=1),
            "exp": utcnow() - timedelta(minutes=1),
        },
        state_secret,
        algorithm=settings.jwt_algorithm,
    )
    r = client.get(
        "/api/auth/threads/callback",
        params={"code": "code", "state": expired},
        cookies={oauth_state.STATE_COOKIE_NAME: cookie},
        follow_redirects=False,
    )
    assert "Invalid+or+expired+authorization+state" in r.headers["location"]


@pytest.mark.anyio
async def test_callback_rejects_wrong_user_and_wrong_browser_state(
    client, db_factory, monkeypatch, state_secret
):
    monkeypatch.setattr(settings, "threads_client_id", "id")
    monkeypatch.setattr(settings, "threads_client_secret", "secret")
    owner = _register(client, "owner-state@example.com")
    intruder = _register(client, "intruder-state@example.com")
    owner_id = _user_id(client, owner)
    intruder_id = _user_id(client, intruder)

    connect = client.post("/api/social/threads/connect", headers=owner).json()
    state = parse_qs(urlparse(connect["authorize_url"]).query)["state"][0]
    wrong_cookie = oauth_state.encode_session_cookie(
        jti=_jti_of(state), user_id=intruder_id
    )
    with pytest.raises(service.ConnectError, match="does not match this browser"):
        await service.complete_callback(
            db_factory(), "threads", "code", state, state_cookie=wrong_cookie
        )

    other_jti_cookie = oauth_state.encode_session_cookie(
        jti="a-different-flow", user_id=owner_id
    )
    with pytest.raises(service.ConnectError, match="does not match this browser"):
        await service.complete_callback(
            db_factory(), "threads", "code", state, state_cookie=other_jti_cookie
        )


@pytest.mark.anyio
async def test_production_requires_cookie_and_dedicated_secret(
    client, db_factory, monkeypatch
):
    with _production_env(monkeypatch):
        monkeypatch.setattr(settings, "threads_client_id", "id")
        monkeypatch.setattr(settings, "threads_client_secret", "secret")
        headers = _register(client, "prod-state@example.com")
        user_id = _user_id(client, headers)
        connect = client.post("/api/social/threads/connect", headers=headers).json()
        state = parse_qs(urlparse(connect["authorize_url"]).query)["state"][0]

        db = db_factory()
        with pytest.raises(service.ConnectError, match="does not match this browser"):
            await service.complete_callback(db, "threads", "code", state)
        db.close()

        db = db_factory()
        assert db.get(OAuthStateNonce, _jti_of(state)) is not None
        db.close()


# ---------------------------------------------------------------------------
# 7. Production configuration validation
# ---------------------------------------------------------------------------
def test_production_config_requires_distinct_state_secret(monkeypatch):
    with _production_env(monkeypatch):
        monkeypatch.setattr(settings, "oauth_state_secret", None)
        with pytest.raises(RuntimeError, match="OAUTH_STATE_SECRET is required"):
            settings.validate_production_config()
        monkeypatch.setattr(settings, "oauth_state_secret", settings.jwt_secret)
        with pytest.raises(RuntimeError, match="must differ from JWT_SECRET"):
            settings.validate_production_config()
        monkeypatch.setattr(
            settings, "oauth_state_secret", "distinct-oauth-state-secret-long-enough"
        )
        settings.validate_production_config()


def test_production_config_rejects_placeholder_and_http_urls(monkeypatch):
    with _production_env(monkeypatch):
        for bad in (
            "https://api.yourdomain.com",
            "https://api.your-domain.com",
            "http://localhost:8000",
        ):
            monkeypatch.setattr(settings, "backend_url", bad)
            with pytest.raises(RuntimeError, match="BACKEND_URL"):
                settings.validate_production_config()


# ---------------------------------------------------------------------------
# Migration 0011 — safe handling of plaintext and ciphertext pending rows
# ---------------------------------------------------------------------------
def _migration_config(db_url: str) -> Config:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    cfg.set_main_option("sqlalchemy.url", db_url.replace("%", "%%"))
    return cfg


def _migration_module():
    path = ROOT / "migrations" / "versions" / "0011_encrypt_pending_connections.py"
    spec = importlib.util.spec_from_file_location("migration_0011", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def legacy_pending_db(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path / 'legacy_pending.db'}"
    engine = create_engine(url, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(User(id=1, email="m@example.com", hashed_password="x", is_active=True))
        session.commit()
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE pending_connections DROP COLUMN refresh_token"))
        conn.execute(text("ALTER TABLE pending_connections DROP COLUMN scopes"))
        conn.execute(
            text(
                "INSERT INTO pending_connections "
                "(id, user_id, platform, access_token, candidates, created_at) "
                "VALUES ('p1', 1, 'pinterest', 'legacy-pending-token', '[]', "
                "CURRENT_TIMESTAMP)"
            )
        )
        conn.execute(
            text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)")
        )
        conn.execute(text("INSERT INTO alembic_version VALUES ('0010')"))
    crypto.reset_cache()
    yield url, engine
    engine.dispose()
    crypto.reset_cache()


def test_migration_0011_encrypts_plaintext_and_downgrades_safely(
    legacy_pending_db, encryption_key
):
    url, engine = legacy_pending_db
    cfg = _migration_config(url)
    module = _migration_module()
    assert module.down_revision == "0010"

    command.upgrade(cfg, "0011")
    with engine.connect() as conn:
        row = conn.execute(
            text("SELECT access_token, refresh_token, scopes FROM pending_connections")
        ).one()
        assert row[0].startswith(crypto.PREFIX)
        assert "legacy-pending-token" not in row[0]
        assert row[1] is None
        assert row[2] is None

    command.downgrade(cfg, "0010")
    with engine.connect() as conn:
        row = conn.execute(
            text("SELECT access_token FROM pending_connections")
        ).one()
        assert row[0] == "legacy-pending-token"
        assert "oauth_state_nonces" in sa_inspect(conn).get_table_names()


def test_migration_0011_never_reinterprets_ciphertext_without_key(
    legacy_pending_db, monkeypatch
):
    url, engine = legacy_pending_db
    monkeypatch.setattr(settings, "token_encryption_key", None)
    crypto.reset_cache()
    with engine.begin() as conn:
        conn.execute(
            text("UPDATE pending_connections SET access_token = :token"),
            {"token": crypto.PREFIX + "existing-ciphertext"},
        )
    with pytest.raises(RuntimeError, match="refusing to interpret ciphertext as plaintext"):
        command.upgrade(_migration_config(url), "0011")
    with engine.connect() as conn:
        assert (
            conn.execute(text("SELECT access_token FROM pending_connections")).scalar_one()
            == crypto.PREFIX + "existing-ciphertext"
        )


# ---------------------------------------------------------------------------
# No token or secret in API responses or logs
# ---------------------------------------------------------------------------
@pytest.mark.anyio
async def test_callback_responses_and_logs_never_expose_tokens_or_secrets(
    client, db_factory, monkeypatch, state_secret, caplog
):
    monkeypatch.setattr(settings, "meta_app_id", "meta-id")
    monkeypatch.setattr(settings, "meta_app_secret", "meta-secret-value")
    headers = _register(client, "secrecy@example.com")
    user_id = _user_id(client, headers)
    connect = client.post("/api/social/facebook/connect", headers=headers).json()
    state = parse_qs(urlparse(connect["authorize_url"]).query)["state"][0]
    cookie = oauth_state.encode_session_cookie(jti=_jti_of(state), user_id=user_id)

    def handler(request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        path = request.url.path
        if path.endswith("/oauth/access_token") and params.get("grant_type") == "fb_exchange_token":
            return httpx.Response(
                200, json={"access_token": "fb-long-lived-secret", "expires_in": 5184000}
            )
        if path.endswith("/me/permissions"):
            return httpx.Response(
                200,
                json={"data": [{"permission": "pages_manage_posts", "status": "granted"}]},
            )
        if path.endswith("/oauth/access_token"):
            return httpx.Response(
                200, json={"access_token": "fb-short-secret", "expires_in": 3600}
            )
        if path.endswith("/me"):
            return httpx.Response(200, json={"id": "fb-user-1", "name": "Page Owner"})
        return httpx.Response(400, json={})

    _mock_httpx(monkeypatch, handler)
    with caplog.at_level(logging.DEBUG):
        callback = client.get(
            "/api/auth/facebook/callback",
            params={"code": "auth-code-secret", "state": state},
            cookies={oauth_state.STATE_COOKIE_NAME: cookie},
            follow_redirects=False,
        )
        overview = client.get("/api/social/accounts", headers=headers)
        account = client.get("/api/social/facebook", headers=headers)

    secrets = [
        "fb-long-lived-secret",
        "fb-short-secret",
        "auth-code-secret",
        "meta-secret-value",
        state_secret,
        cookie,
        state,
    ]
    for response in (callback, overview, account):
        for value in secrets:
            assert value not in response.text
            assert value not in str(response.headers)
    for value in secrets:
        assert value not in caplog.text


@pytest.fixture()
def anyio_backend():
    return "asyncio"
