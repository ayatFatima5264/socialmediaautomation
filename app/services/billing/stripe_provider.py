"""Minimal Stripe client over httpx (no SDK dependency).

Only what a subscription checkout needs: create a Checkout Session, open the
Billing Portal, toggle cancellation, and verify a signed webhook. All calls are
gated on `STRIPE_SECRET_KEY`; without it callers get `BillingNotConfigured`
instead of a half-working payment flow.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
from typing import Any

import httpx

from app.config import settings
from app.services.billing.service import BillingNotConfigured, plan_price_id

logger = logging.getLogger(__name__)


class StripeError(Exception):
    """A Stripe API call failed. The message is safe to show the user."""


class WebhookVerificationError(Exception):
    """The webhook signature was missing, stale or did not match."""


def is_configured() -> bool:
    return bool(settings.stripe_secret_key)


def _require_secret() -> str:
    if not settings.stripe_secret_key:
        raise BillingNotConfigured(
            "Billing is not configured on this deployment (STRIPE_SECRET_KEY is unset)."
        )
    return settings.stripe_secret_key


async def _post(path: str, data: dict[str, Any]) -> dict:
    secret = _require_secret()
    url = f"{settings.stripe_api_base.rstrip('/')}{path}"
    try:
        async with httpx.AsyncClient(timeout=settings.ai_request_timeout) as client:
            resp = await client.post(
                url,
                data=data,
                headers={"Authorization": f"Bearer {secret}"},
            )
    except httpx.HTTPError as exc:
        raise StripeError(f"Stripe request failed: {exc}") from exc
    try:
        payload = resp.json() if resp.content else {}
    except ValueError:
        payload = {}
    if resp.status_code >= 400:
        message = ""
        if isinstance(payload, dict):
            message = (payload.get("error") or {}).get("message") or ""
        # Never echo request data (it contains no card data, but keep the rule).
        raise StripeError(message or f"Stripe returned HTTP {resp.status_code}.")
    return payload if isinstance(payload, dict) else {}


async def create_checkout_session(
    *,
    user_id: int,
    plan,
    success_url: str,
    cancel_url: str,
    customer_email: str | None = None,
    customer_id: str | None = None,
) -> dict:
    price_id = plan_price_id(plan)
    if not price_id:
        raise BillingNotConfigured(
            f"Plan '{plan.id}' has no Stripe price id configured."
        )
    data: dict[str, Any] = {
        "mode": "subscription",
        "success_url": success_url,
        "cancel_url": cancel_url,
        "client_reference_id": str(user_id),
        "line_items[0][price]": price_id,
        "line_items[0][quantity]": "1",
        "metadata[user_id]": str(user_id),
        "metadata[plan_id]": plan.id,
        "subscription_data[metadata][user_id]": str(user_id),
        "subscription_data[metadata][plan_id]": plan.id,
        "allow_promotion_codes": "true",
    }
    if customer_id:
        data["customer"] = customer_id
    elif customer_email:
        data["customer_email"] = customer_email
    session = await _post("/v1/checkout/sessions", data)
    if not session.get("url"):
        raise StripeError("Stripe did not return a checkout URL.")
    return {"id": session.get("id"), "url": session["url"]}


async def create_portal_session(*, customer_id: str, return_url: str) -> dict:
    session = await _post(
        "/v1/billing_portal/sessions",
        {"customer": customer_id, "return_url": return_url},
    )
    if not session.get("url"):
        raise StripeError("Stripe did not return a billing portal URL.")
    return {"url": session["url"]}


async def set_cancel_at_period_end(subscription_id: str, value: bool) -> dict:
    return await _post(
        f"/v1/subscriptions/{subscription_id}",
        {"cancel_at_period_end": "true" if value else "false"},
    )


def verify_webhook(payload: bytes, signature_header: str | None) -> dict:
    """Verify Stripe's `t=...,v1=...` HMAC scheme and return the parsed event."""
    secret = settings.stripe_webhook_secret
    if not secret:
        raise BillingNotConfigured(
            "Stripe webhooks are not configured (STRIPE_WEBHOOK_SECRET is unset)."
        )
    if not signature_header:
        raise WebhookVerificationError("Missing Stripe-Signature header.")

    timestamp: str | None = None
    signatures: list[str] = []
    for part in signature_header.split(","):
        key, _, value = part.partition("=")
        if key.strip() == "t":
            timestamp = value.strip()
        elif key.strip() == "v1":
            signatures.append(value.strip())
    if not timestamp or not signatures:
        raise WebhookVerificationError("Malformed Stripe-Signature header.")

    try:
        age = abs(time.time() - int(timestamp))
    except ValueError as exc:
        raise WebhookVerificationError("Invalid Stripe signature timestamp.") from exc
    if age > max(1, int(settings.stripe_webhook_tolerance_seconds)):
        raise WebhookVerificationError("Stripe webhook signature has expired.")

    signed = f"{timestamp}.".encode() + payload
    expected = hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
    if not any(hmac.compare_digest(expected, candidate) for candidate in signatures):
        raise WebhookVerificationError("Stripe webhook signature did not match.")

    try:
        event = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise WebhookVerificationError("Stripe webhook body is not valid JSON.") from exc
    if not isinstance(event, dict):
        raise WebhookVerificationError("Stripe webhook body is not an object.")
    return event
