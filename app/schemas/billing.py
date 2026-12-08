"""Billing API schemas. Prices/limits are absent when not configured."""
from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field


class BillingPlan(BaseModel):
    id: str
    name: str
    price: float | None = None
    currency: str
    interval: str
    limits: dict[str, int] = Field(default_factory=dict)
    checkout_available: bool = False


class PlansResponse(BaseModel):
    configured: bool
    error: str | None = None
    billing_enabled: bool
    currency: str
    default_plan: str | None = None
    checkout_available: bool
    plans: list[BillingPlan] = Field(default_factory=list)
    note: str | None = None


class SubscriptionResponse(BaseModel):
    status: str
    plan: BillingPlan | None = None
    provider: str | None = None
    provider_customer_id: str | None = None
    current_period_start: datetime | None = None
    current_period_end: datetime | None = None
    cancel_at_period_end: bool = False
    billing_enabled: bool
    plans_configured: bool


class UsageItem(BaseModel):
    operation: str
    unit: str
    committed: int
    reserved: int
    refunded: int
    cost: float
    priced: bool
    limit: int | None = None
    remaining: int | None = None


class UsageResponse(BaseModel):
    period: str
    currency: str
    plan: BillingPlan | None = None
    subscription_status: str
    items: list[UsageItem] = Field(default_factory=list)
    total_committed: int
    total_cost: float


class BillingEventRead(BaseModel):
    id: int
    provider: str
    event_id: str
    event_type: str
    status: str
    error: str | None = None
    received_at: datetime


class CheckoutRequest(BaseModel):
    plan_id: str = Field(..., min_length=1, max_length=60)
    success_url: str | None = None
    cancel_url: str | None = None


class CheckoutResponse(BaseModel):
    url: str
    id: str | None = None


class PortalResponse(BaseModel):
    url: str


class PortalRequest(BaseModel):
    return_url: str | None = None


class CancelRequest(BaseModel):
    resume: bool = False


class WebhookResponse(BaseModel):
    received: bool
    event_id: str | None = None
    status: str | None = None
