"""End-to-end coverage for signup email verification."""
from __future__ import annotations

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

import app.models  # noqa: F401
from app.config import settings
from app.core.security import create_access_token, verify_password
from app.core.timeutils import utcnow
from app.database import Base, get_db
from app.main import app
from app.models.email_verification import EmailVerificationOTP
from app.models.user import User
from app.services import email_service

PASSWORD = "correct-horse-battery"


@pytest.fixture()
def verification_client(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "email_verification_required", True)
    engine = create_engine(
        f"sqlite:///{(tmp_path / 'verification.db').as_posix()}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    def override_get_db():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    sent = []

    def fake_send(to, otp):
        sent.append((to, otp))
        return True

    monkeypatch.setattr(email_service, "send_verification_otp", fake_send)
    yield TestClient(app), factory, sent
    app.dependency_overrides.clear()
    engine.dispose()


def _latest_code(sent):
    assert sent, "No verification email was sent"
    return sent[-1][1]


def _otp_row(factory, email):
    with factory() as db:
        return db.scalar(
            select(EmailVerificationOTP)
            .where(func.lower(EmailVerificationOTP.email) == email.lower())
            .order_by(EmailVerificationOTP.created_at.desc())
        )


def _register(client, email="verify@example.com"):
    return client.post(
        "/auth/register",
        json={"email": email, "password": PASSWORD, "full_name": "Verify User"},
    )


def _login(client, email, password=PASSWORD):
    return client.post(
        "/auth/login", data={"username": email, "password": password}
    )


def test_signup_is_unverified_and_login_blocked_until_code_is_verified(
    verification_client,
):
    client, _, sent = verification_client

    created = _register(client, "Verify@Example.com")
    assert created.status_code == 201, created.text
    assert created.json()["email"] == "verify@example.com"
    assert created.json()["email_verified"] is False

    blocked = _login(client, "VERIFY@example.com")
    assert blocked.status_code == 403
    assert blocked.json()["detail"] == "Please verify your email before signing in."

    code = _latest_code(sent)
    verified = client.post(
        "/auth/verify-email", json={"email": "VERIFY@example.com", "otp": code}
    )
    assert verified.status_code == 200, verified.text

    signed_in = _login(client, "verify@example.com")
    assert signed_in.status_code == 200, signed_in.text
    token = signed_in.json()["access_token"]
    me = client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200
    assert me.json()["email_verified"] is True


def test_bearer_token_for_unverified_user_is_rejected(verification_client):
    client, factory, _ = verification_client
    assert _register(client).status_code == 201

    with factory() as db:
        user = db.scalar(select(User).where(User.email == "verify@example.com"))
        token = create_access_token(user.id)

    response = client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 403
    assert response.json()["detail"] == "Email verification required"


def test_otp_is_hashed_and_expired_code_is_rejected(verification_client):
    client, factory, sent = verification_client
    assert _register(client).status_code == 201
    code = _latest_code(sent)

    with factory() as db:
        row = db.scalar(select(EmailVerificationOTP))
        row.expires_at = utcnow() - timedelta(minutes=1)
        db.commit()

    assert verify_password(code, _otp_row(factory, "verify@example.com").otp_hash)

    response = client.post(
        "/auth/verify-email", json={"email": "verify@example.com", "otp": code}
    )
    assert response.status_code == 400
    assert "expired" in response.json()["detail"]
    assert _login(client, "verify@example.com").status_code == 403


def test_resend_enforces_cooldown_and_invalidates_previous_code(verification_client):
    client, factory, sent = verification_client
    assert _register(client).status_code == 201
    first_code = _latest_code(sent)

    too_soon = client.post(
        "/auth/resend-verification", json={"email": "verify@example.com"}
    )
    assert too_soon.status_code == 429
    assert "Retry-After" in too_soon.headers

    with factory() as db:
        row = db.scalar(select(EmailVerificationOTP))
        row.created_at = utcnow() - timedelta(seconds=61)
        db.commit()

    resent = client.post(
        "/auth/resend-verification", json={"email": "verify@example.com"}
    )
    assert resent.status_code == 200, resent.text
    second_code = _latest_code(sent)
    assert second_code != first_code

    old = client.post(
        "/auth/verify-email", json={"email": "verify@example.com", "otp": first_code}
    )
    assert old.status_code == 400
    assert "Incorrect code" in old.json()["detail"]

    fresh = client.post(
        "/auth/verify-email", json={"email": "verify@example.com", "otp": second_code}
    )
    assert fresh.status_code == 200, fresh.text


def test_wrong_code_attempts_are_limited(verification_client):
    client, _, sent = verification_client
    assert _register(client).status_code == 201
    code = _latest_code(sent)
    wrong = "111111" if code == "000000" else "000000"

    for expected in (400, 400, 400, 400, 429):
        response = client.post(
            "/auth/verify-email", json={"email": "verify@example.com", "otp": wrong}
        )
        assert response.status_code == expected, response.text

    correct = client.post(
        "/auth/verify-email", json={"email": "verify@example.com", "otp": code}
    )
    assert correct.status_code == 400
    assert "new code" in correct.json()["detail"]


def test_duplicate_email_check_is_case_insensitive(verification_client):
    client, _, _ = verification_client
    assert _register(client, "Verify@Example.com").status_code == 201

    duplicate = _register(client, "verify@example.com")
    assert duplicate.status_code == 409
    assert duplicate.json()["detail"] == "Email already registered"


def test_failed_email_delivery_does_not_create_account(verification_client, monkeypatch):
    client, factory, _ = verification_client
    monkeypatch.setattr(email_service, "send_verification_otp", lambda to, otp: False)

    response = _register(client)
    assert response.status_code == 503
    with factory() as db:
        assert db.scalar(select(func.count()).select_from(User)) == 0
    assert _login(client, "verify@example.com").status_code == 401


def test_change_email_sends_code_to_new_address(verification_client):
    client, factory, sent = verification_client
    assert _register(client).status_code == 201

    wrong_password = client.post(
        "/auth/change-verification-email",
        json={
            "current_email": "verify@example.com",
            "new_email": "new@example.com",
            "password": "wrong-password",
        },
    )
    assert wrong_password.status_code == 401

    changed = client.post(
        "/auth/change-verification-email",
        json={
            "current_email": "verify@example.com",
            "new_email": "New@Example.com",
            "password": PASSWORD,
        },
    )
    assert changed.status_code == 200, changed.text
    assert sent[-1][0] == "new@example.com"

    with factory() as db:
        user = db.scalar(select(User).where(User.email == "new@example.com"))
        assert user is not None
        assert user.email_verified is False

    code = _latest_code(sent)
    assert (
        client.post(
            "/auth/verify-email", json={"email": "new@example.com", "otp": code}
        ).status_code
        == 200
    )
    assert _login(client, "new@example.com").status_code == 200


def test_verification_disabled_keeps_existing_signup_flow(verification_client, monkeypatch):
    client, _, sent = verification_client
    monkeypatch.setattr(settings, "email_verification_required", False)

    created = _register(client)
    assert created.status_code == 201, created.text
    assert created.json()["email_verified"] is True
    assert sent == []
    assert _login(client, "verify@example.com").status_code == 200
