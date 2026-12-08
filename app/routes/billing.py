"""Billing, subscription and usage API."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.core.deps import get_current_user
from app.core.feature_gates import require_billing_enabled
from app.database import get_db
from app.models.billing import Subscription
from app.models.user import User
from app.schemas.billing import (
    BillingEventRead,
    CancelRequest,
    CheckoutRequest,
    CheckoutResponse,
    PlansResponse,
    PortalRequest,
    PortalResponse,
    SubscriptionResponse,
    UsageResponse,
    WebhookResponse,
)
from app.services.billing import service as billing
from app.services.billing import stripe_provider

router = APIRouter(prefix="/api/billing", tags=["billing"])


def _frontend(path: str) -> str:
    return f"{settings.frontend_url.rstrip('/')}{path}"


@router.get("/plans", response_model=PlansResponse)
def get_plans():
    payload = billing.plans_payload()
    if not payload["configured"]:
        payload["note"] = (
            "No plans are configured on this deployment. Set BILLING_PLANS_JSON "
            "to enable subscriptions; no prices are assumed."
        )
    elif not payload["plans"]:
        payload["note"] = "BILLING_PLANS_JSON is set but contains no usable plans."
    return payload


@router.get("/subscription", response_model=SubscriptionResponse)
def get_subscription(
    db: Session = Depends(get_db), user: User = Depends(get_current_user)
):
    return billing.subscription_payload(db, user.id)


@router.get("/usage", response_model=UsageResponse)
def get_usage(
    period: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}$"),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return billing.usage_summary(db, user.id, period=period)


@router.get("/events", response_model=list[BillingEventRead])
def get_events(
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return billing.events_payload(db, user.id, limit=limit)


@router.post(
    "/checkout",
    response_model=CheckoutResponse,
    dependencies=[Depends(require_billing_enabled)],
)
async def create_checkout(
    body: CheckoutRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if not settings.billing_enabled:
        raise HTTPException(
            status_code=503,
            detail="Billing is disabled on this deployment (BILLING_ENABLED is false).",
            headers={"X-Error-Code": "billing_disabled"},
        )
    plan = billing.catalog().by_id(body.plan_id)
    if plan is None:
        raise HTTPException(status_code=404, detail="Plan not found.")
    if not stripe_provider.is_configured():
        raise HTTPException(
            status_code=503,
            detail="Checkout is not configured (STRIPE_SECRET_KEY is unset).",
            headers={"X-Error-Code": "provider_not_configured"},
        )
    subscription = db.scalar(select(Subscription).where(Subscription.user_id == user.id))
    success_url = (
        body.success_url
        or settings.billing_checkout_success_url
        or _frontend("/billing?checkout=success")
    )
    cancel_url = (
        body.cancel_url
        or settings.billing_checkout_cancel_url
        or _frontend("/billing?checkout=cancelled")
    )
    try:
        session = await stripe_provider.create_checkout_session(
            user_id=user.id,
            plan=plan,
            success_url=success_url,
            cancel_url=cancel_url,
            customer_email=user.email,
            customer_id=subscription.provider_customer_id if subscription else None,
        )
    except billing.BillingNotConfigured as exc:
        raise HTTPException(
            status_code=503,
            detail=str(exc),
            headers={"X-Error-Code": "provider_not_configured"},
        ) from exc
    except stripe_provider.StripeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return session


@router.post(
    "/portal",
    response_model=PortalResponse,
    dependencies=[Depends(require_billing_enabled)],
)
async def create_portal(
    body: PortalRequest | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    subscription = db.scalar(select(Subscription).where(Subscription.user_id == user.id))
    if subscription is None or not subscription.provider_customer_id:
        raise HTTPException(
            status_code=400, detail="There is no billing account to manage yet."
        )
    if not stripe_provider.is_configured():
        raise HTTPException(
            status_code=503,
            detail="The billing portal is not configured (STRIPE_SECRET_KEY is unset).",
            headers={"X-Error-Code": "provider_not_configured"},
        )
    return_url = (
        (body.return_url if body else None)
        or settings.billing_checkout_success_url
        or _frontend("/billing")
    )
    try:
        return await stripe_provider.create_portal_session(
            customer_id=subscription.provider_customer_id, return_url=return_url
        )
    except stripe_provider.StripeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post(
    "/cancel",
    response_model=SubscriptionResponse,
    dependencies=[Depends(require_billing_enabled)],
)
async def cancel_subscription(
    body: CancelRequest | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    resume = bool(body.resume) if body else False
    subscription = db.scalar(select(Subscription).where(Subscription.user_id == user.id))
    if subscription is None or not subscription.provider_subscription_id:
        raise HTTPException(status_code=400, detail="There is no active subscription.")
    if not stripe_provider.is_configured():
        raise HTTPException(
            status_code=503,
            detail="Subscription management is not configured (STRIPE_SECRET_KEY is unset).",
            headers={"X-Error-Code": "provider_not_configured"},
        )
    try:
        await stripe_provider.set_cancel_at_period_end(
            subscription.provider_subscription_id, not resume
        )
    except stripe_provider.StripeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    subscription.cancel_at_period_end = not resume
    if resume:
        subscription.status = "active"
    db.commit()
    return billing.subscription_payload(db, user.id)


@router.post(
    "/resume",
    response_model=SubscriptionResponse,
    dependencies=[Depends(require_billing_enabled)],
)
async def resume_subscription(
    db: Session = Depends(get_db), user: User = Depends(get_current_user)
):
    return await cancel_subscription(CancelRequest(resume=True), db=db, user=user)


@router.post("/webhook", response_model=WebhookResponse)
async def stripe_webhook(request: Request, db: Session = Depends(get_db)):
    """Verify Stripe's signature over the raw body, then apply the event.

    No authentication dependency: Stripe is the caller. The HMAC signature over
    the exact bytes is what proves the request came from Stripe.
    """
    if not settings.stripe_webhook_secret:
        raise HTTPException(
            status_code=503,
            detail="Webhooks are not configured (STRIPE_WEBHOOK_SECRET is unset).",
            headers={"X-Error-Code": "provider_not_configured"},
        )
    raw = await request.body()
    signature = request.headers.get("stripe-signature")
    try:
        event = stripe_provider.verify_webhook(raw, signature)
    except stripe_provider.WebhookVerificationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    row = billing.process_webhook_event(db, event)
    return {
        "received": True,
        "event_id": row.event_id,
        "status": row.status,
    }
