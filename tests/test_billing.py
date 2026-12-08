"""Billing/usage ledger: reserve-commit-refund, limits, idempotency, webhooks."""
from __future__ import annotations

import hashlib
import hmac
import json
import time
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

import app.models  # noqa: F401
from app.config import settings
from app.database import Base, get_db
from app.main import app
from app.models.billing import BillingEvent, BillingUsage, Subscription
from app.models.user import User
from app.services.billing import service as billing
from app.services.billing import stripe_provider
from app.services.billing.service import BillingLimitExceeded

PASSWORD = "correct-horse-battery"
PLANS = [
    {
        "id": "free",
        "name": "Free",
        "price": 0,
        "currency": "USD",
        "interval": "month",
        "limits": {"text_generation": 2, "image_generation": 1, "ai_operations": 5},
    },
    {
        "id": "pro",
        "name": "Pro",
        "price": 19,
        "currency": "USD",
        "interval": "month",
        "price_id": "price_pro_test",
        "limits": {"text_generation": 100, "image_generation": 50},
    },
]
COSTS = {
    "text_generation": {"cost": 0.01, "unit": "request"},
    "image_generation": {"cost": 0.02, "unit": "image"},
}


@pytest.fixture()
def billing_session_factory(tmp_path):
    engine = create_engine(
        f"sqlite:///{(tmp_path / 'billing.db').as_posix()}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    yield factory
    engine.dispose()


@pytest.fixture()
def billing_settings(monkeypatch):
    monkeypatch.setattr(settings, "billing_enabled", True)
    monkeypatch.setattr(settings, "billing_plans_json", json.dumps(PLANS))
    monkeypatch.setattr(settings, "billing_operation_costs_json", json.dumps(COSTS))
    monkeypatch.setattr(settings, "billing_default_plan", "free")
    monkeypatch.setattr(settings, "billing_currency", "USD")


@pytest.fixture()
def billing_client(billing_session_factory):
    factory = billing_session_factory

    def override_get_db():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.fixture()
def billing_headers(billing_client):
    billing_client.post(
        "/auth/register",
        json={"email": "billing@example.com", "password": PASSWORD, "full_name": "Billing"},
    )
    token = billing_client.post(
        "/auth/login",
        data={"username": "billing@example.com", "password": PASSWORD},
    ).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _user(db) -> User:
    return db.scalar(select(User).where(User.email == "billing@example.com"))


def test_plans_are_not_invented_when_unconfigured(
    billing_client, billing_headers, monkeypatch
):
    monkeypatch.setattr(settings, "billing_plans_json", None)
    body = billing_client.get("/api/billing/plans").json()
    assert body["configured"] is False
    assert body["plans"] == []
    assert body["note"]


def test_configured_plans_are_returned(
    billing_client, billing_headers, billing_settings
):
    body = billing_client.get("/api/billing/plans").json()
    assert body["configured"] is True
    assert [p["id"] for p in body["plans"]] == ["free", "pro"]
    assert body["plans"][1]["price"] == 19
    assert body["plans"][1]["limits"]["text_generation"] == 100


def test_reserve_commit_refund_and_limit(
    billing_settings, billing_session_factory
):
    db = billing_session_factory()
    user = _user(db) or User(email="ledger@example.com", hashed_password="x")
    if user.id is None:
        db.add(user)
        db.commit()
        db.refresh(user)

    first = billing.reserve(db, user, "text_generation")
    billing.commit(db, first)
    row = db.get(BillingUsage, first.usage_id)
    assert row.status == "committed"
    assert row.cost == Decimal("0.0100")
    assert row.priced is True

    second = billing.reserve(db, user, "text_generation")
    billing.refund(db, second, "provider failed")
    row = db.get(BillingUsage, second.usage_id)
    assert row.status == "refunded"
    assert row.cost == Decimal("0")
    db.close()

    # A refunded/failed operation does not consume the plan allowance.
    db = billing_session_factory()
    user = _user(db) or db.scalar(select(User).where(User.email == "ledger@example.com"))
    third = billing.reserve(db, user, "text_generation")
    billing.commit(db, third)
    with pytest.raises(BillingLimitExceeded):
        billing.reserve(db, user, "text_generation")
    db.close()


def test_idempotency_key_is_charged_once(billing_settings, billing_session_factory):
    db = billing_session_factory()
    user = _user(db) or User(email="idem@example.com", hashed_password="x")
    if user.id is None:
        db.add(user)
        db.commit()
        db.refresh(user)

    first = billing.reserve(db, user, "text_generation", idempotency_key="agent:42")
    billing.commit(db, first)
    replay = billing.reserve(db, user, "text_generation", idempotency_key="agent:42")
    billing.commit(db, replay)

    rows = db.scalars(select(BillingUsage)).all()
    assert len(rows) == 1
    assert replay.replayed is True
    assert rows[0].status == "committed"
    db.close()


def test_usage_api_reports_real_ledger(
    billing_client, billing_headers, billing_settings, billing_session_factory
):
    db = billing_session_factory()
    user = _user(db)
    first = billing.reserve(db, user, "text_generation")
    billing.commit(db, first)
    db.close()

    body = billing_client.get("/api/billing/usage", headers=billing_headers).json()
    assert body["plan"]["id"] == "free"
    item = next(i for i in body["items"] if i["operation"] == "text_generation")
    assert item["committed"] == 1
    assert item["limit"] == 2
    assert item["remaining"] == 1
    assert item["priced"] is True
    assert item["cost"] == 0.01
    assert body["total_cost"] == 0.01


def test_checkout_is_gated_on_configuration(
    billing_client, billing_headers, billing_settings, monkeypatch
):
    monkeypatch.setattr(settings, "stripe_secret_key", None)
    response = billing_client.post(
        "/api/billing/checkout", headers=billing_headers, json={"plan_id": "pro"}
    )
    assert response.status_code == 503
    assert response.headers.get("x-error-code") == "provider_not_configured"

    async def fake_checkout(**kwargs):
        return {"id": "cs_test", "url": "https://checkout.stripe.test/session"}

    monkeypatch.setattr(settings, "stripe_secret_key", "sk_test_fake")
    monkeypatch.setattr(stripe_provider, "create_checkout_session", fake_checkout)
    response = billing_client.post(
        "/api/billing/checkout", headers=billing_headers, json={"plan_id": "pro"}
    )
    assert response.status_code == 200, response.text
    assert response.json()["url"].startswith("https://checkout.stripe.test")


def _signed(payload: bytes, secret: str, timestamp: int | None = None) -> str:
    timestamp = timestamp or int(time.time())
    expected = hmac.new(
        secret.encode(), f"{timestamp}.".encode() + payload, hashlib.sha256
    ).hexdigest()
    return f"t={timestamp},v1={expected}"


def test_webhook_updates_subscription_and_is_idempotent(
    billing_client, billing_headers, billing_settings, billing_session_factory, monkeypatch
):
    secret = "whsec_test"
    monkeypatch.setattr(settings, "stripe_webhook_secret", secret)
    db = billing_session_factory()
    user = _user(db)
    user_id = user.id
    db.close()

    event = {
        "id": "evt_test_1",
        "type": "checkout.session.completed",
        "data": {
            "object": {
                "id": "cs_test",
                "status": "complete",
                "customer": "cus_test",
                "subscription": "sub_test",
                "metadata": {"user_id": str(user_id), "plan_id": "pro"},
            }
        },
    }
    payload = json.dumps(event).encode()
    response = billing_client.post(
        "/api/billing/webhook",
        content=payload,
        headers={
            "stripe-signature": _signed(payload, secret),
            "content-type": "application/json",
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "processed"

    subscription = billing_client.get(
        "/api/billing/subscription", headers=billing_headers
    ).json()
    assert subscription["status"] == "active"
    assert subscription["plan"]["id"] == "pro"

    replay = billing_client.post(
        "/api/billing/webhook",
        content=payload,
        headers={
            "stripe-signature": _signed(payload, secret),
            "content-type": "application/json",
        },
    )
    assert replay.status_code == 200
    db = billing_session_factory()
    assert db.scalar(select(BillingEvent).where(BillingEvent.event_id == "evt_test_1"))
    assert len(db.scalars(select(BillingEvent)).all()) == 1
    db.close()


def test_webhook_rejects_a_bad_signature(billing_client, billing_settings, monkeypatch):
    monkeypatch.setattr(settings, "stripe_webhook_secret", "whsec_test")
    payload = json.dumps({"id": "evt_bad", "type": "x", "data": {"object": {}}}).encode()
    response = billing_client.post(
        "/api/billing/webhook",
        content=payload,
        headers={"stripe-signature": "t=1,v1=deadbeef", "content-type": "application/json"},
    )
    assert response.status_code == 400
