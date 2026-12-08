"""Plan catalog, usage ledger and subscription state.

Rules this module enforces:

* Prices and limits come from configuration. No plan, price or cost is invented.
* A call is reserved before it runs and charged only when it succeeds.
* A failed call is refunded (status `refunded`, cost 0).
* An idempotency key prevents a retried request or a replayed agent action from
  being charged twice.
* Limits are enforced on the server, against reserved + committed usage for the
  current period.
"""
from __future__ import annotations

import json
import logging
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Iterator

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.core.timeutils import utcnow
from app.models.billing import BillingEvent, BillingUsage, Subscription
from app.models.user import User

logger = logging.getLogger(__name__)

ZERO = Decimal("0")


class BillingError(Exception):
    """Base class for billing failures the API reports with a clear reason."""


class BillingNotConfigured(BillingError):
    """Billing provider or plan catalog is absent."""


class BillingLimitExceeded(BillingError):
    """The user's plan has no room left for this operation this period."""

    def __init__(self, message: str, *, operation: str, limit: int, used: int):
        super().__init__(message)
        self.operation = operation
        self.limit = limit
        self.used = used


@dataclass(frozen=True)
class Plan:
    id: str
    name: str
    price: float | None
    currency: str
    interval: str
    price_id: str | None
    limits: dict[str, int]
    raw: dict = field(default_factory=dict)

    def limit_for(self, operation: str) -> int | None:
        if operation in self.limits:
            return self.limits[operation]
        return self.limits.get("ai_operations")


@dataclass
class Reservation:
    usage_id: int | None
    operation: str
    quantity: int
    unit: str
    cost: Decimal
    currency: str
    priced: bool
    replayed: bool = False


@dataclass
class Catalog:
    plans: list[Plan]
    configured: bool
    error: str | None = None
    raw: list[dict] = field(default_factory=list)

    def by_id(self, plan_id: str | None) -> Plan | None:
        if not plan_id:
            return None
        for plan in self.plans:
            if plan.id == plan_id:
                return plan
        return None


def _json_setting(value: str | None, what: str) -> Any:
    if not value:
        return None
    try:
        return json.loads(value)
    except (TypeError, ValueError) as exc:
        logger.warning("Invalid %s JSON ignored: %s", what, exc)
        return None


def catalog() -> Catalog:
    raw = _json_setting(settings.billing_plans_json, "BILLING_PLANS_JSON")
    if raw is None:
        return Catalog(plans=[], configured=False)
    entries = raw.get("plans") if isinstance(raw, dict) else raw
    if not isinstance(entries, list):
        return Catalog(plans=[], configured=True, error="BILLING_PLANS_JSON must be a JSON array.")
    plans: list[Plan] = []
    raw_entries: list[dict] = []
    for entry in entries:
        if not isinstance(entry, dict) or not entry.get("id") or not entry.get("name"):
            logger.warning("Ignoring plan without id/name: %r", entry)
            continue
        limits: dict[str, int] = {}
        for key, value in (entry.get("limits") or {}).items():
            try:
                limits[str(key)] = int(value)
            except (TypeError, ValueError):
                logger.warning("Ignoring non-integer limit %s=%r in plan %s", key, value, entry.get("id"))
        price = entry.get("price")
        try:
            price = float(price) if price is not None else None
        except (TypeError, ValueError):
            price = None
        plans.append(
            Plan(
                id=str(entry["id"]),
                name=str(entry["name"]),
                price=price,
                currency=str(entry.get("currency") or settings.billing_currency),
                interval=str(entry.get("interval") or "month"),
                price_id=str(entry["price_id"]) if entry.get("price_id") else None,
                limits=limits,
                raw=entry,
            )
        )
        raw_entries.append(entry)
    return Catalog(plans=plans, configured=True, raw=raw_entries)


def operation_costs() -> dict[str, tuple[Decimal, str, bool]]:
    raw = _json_setting(settings.billing_operation_costs_json, "AI_OPERATION_COSTS_JSON")
    if not isinstance(raw, dict):
        return {}
    costs: dict[str, tuple[Decimal, str, bool]] = {}
    for operation, value in raw.items():
        unit = "request"
        amount: Any = value
        if isinstance(value, dict):
            amount = value.get("cost")
            unit = str(value.get("unit") or "request")
        try:
            cost = Decimal(str(amount))
        except (InvalidOperation, TypeError, ValueError):
            logger.warning("Ignoring invalid cost for %s: %r", operation, value)
            continue
        costs[str(operation)] = (cost.quantize(Decimal("0.0001")), unit, True)
    return costs


def _price_map() -> dict[str, str]:
    raw = _json_setting(settings.stripe_price_map_json, "STRIPE_PRICE_MAP_JSON")
    if not isinstance(raw, dict):
        return {}
    return {str(k): str(v) for k, v in raw.items() if v}


def plan_price_id(plan: Plan) -> str | None:
    if plan.price_id:
        return plan.price_id
    return _price_map().get(plan.id)


def period_now() -> str:
    return utcnow().strftime("%Y-%m")


def _period_for(value: datetime | None = None) -> str:
    return (value or utcnow()).strftime("%Y-%m")


def _expire_stale_reservations(db: Session, user_id: int) -> None:
    ttl = max(1, int(settings.billing_reservation_ttl_minutes))
    cutoff = utcnow() - timedelta(minutes=ttl)
    stale = db.scalars(
        select(BillingUsage).where(
            BillingUsage.user_id == user_id,
            BillingUsage.status == "reserved",
            BillingUsage.created_at < cutoff,
        )
    ).all()
    for row in stale:
        row.status = "refunded"
        row.cost = ZERO
        row.error = "Reservation expired before the operation completed."
    if stale:
        db.commit()


def resolve_plan(db: Session, user_id: int) -> tuple[Plan | None, Subscription | None]:
    cat = catalog()
    subscription = db.scalar(select(Subscription).where(Subscription.user_id == user_id))
    if subscription and subscription.plan_id and subscription.status in {
        "active",
        "trialing",
        "past_due",
    }:
        plan = cat.by_id(subscription.plan_id)
        if plan is not None:
            return plan, subscription
    plan = cat.by_id(settings.billing_default_plan)
    return plan, subscription


def _used(db: Session, user_id: int, operation: str, period: str) -> int:
    rows = db.scalars(
        select(BillingUsage).where(
            BillingUsage.user_id == user_id,
            BillingUsage.operation == operation,
            BillingUsage.period == period,
            BillingUsage.status.in_(("reserved", "committed")),
        )
    ).all()
    return sum(row.quantity for row in rows)


def reserve(
    db: Session,
    user: User,
    operation: str,
    *,
    quantity: int = 1,
    unit: str | None = None,
    idempotency_key: str | None = None,
    meta: dict | None = None,
) -> Reservation:
    """Reserve one operation, enforcing the plan's period limit."""
    _expire_stale_reservations(db, user.id)
    key = idempotency_key or f"{operation}:{uuid.uuid4().hex}"
    period = period_now()

    existing = db.scalar(
        select(BillingUsage).where(
            BillingUsage.user_id == user.id,
            BillingUsage.idempotency_key == key,
        )
    )
    if existing is not None:
        if existing.status == "refunded":
            existing.status = "reserved"
            existing.quantity = max(1, int(quantity))
            existing.cost = ZERO
            existing.error = None
            db.commit()
        return Reservation(
            usage_id=existing.id,
            operation=existing.operation,
            quantity=existing.quantity,
            unit=existing.unit,
            cost=existing.cost,
            currency=existing.currency,
            priced=existing.priced,
            replayed=True,
        )

    costs = operation_costs()
    cost, cost_unit, priced = costs.get(operation, (ZERO, unit or "request", False))
    if unit:
        cost_unit = unit

    plan, subscription = resolve_plan(db, user.id)
    enforce = plan is not None and (settings.billing_enabled or subscription is not None)
    if enforce:
        limit = plan.limit_for(operation)
        if limit is not None and limit >= 0:
            used = _used(db, user.id, operation, period)
            if used + quantity > limit:
                raise BillingLimitExceeded(
                    f"Your plan includes {limit} {operation.replace('_', ' ')} per month "
                    f"and {used} are already used. Upgrade to continue.",
                    operation=operation,
                    limit=limit,
                    used=used,
                )

    usage = BillingUsage(
        user_id=user.id,
        operation=operation,
        quantity=max(1, int(quantity)),
        unit=cost_unit,
        cost=ZERO,
        currency=settings.billing_currency,
        status="reserved",
        period=period,
        idempotency_key=key,
        priced=priced,
        meta=meta or {},
    )
    db.add(usage)
    db.commit()
    db.refresh(usage)
    return Reservation(
        usage_id=usage.id,
        operation=usage.operation,
        quantity=usage.quantity,
        unit=usage.unit,
        cost=cost * usage.quantity,
        currency=usage.currency,
        priced=priced,
    )


def commit(db: Session, reservation: Reservation | None) -> None:
    """Charge a successful operation. Idempotent."""
    if reservation is None or reservation.usage_id is None:
        return
    row = db.get(BillingUsage, reservation.usage_id)
    if row is None or row.status == "committed":
        return
    costs = operation_costs()
    unit_cost, _unit, priced = costs.get(reservation.operation, (ZERO, row.unit, False))
    row.status = "committed"
    row.cost = (unit_cost * row.quantity).quantize(Decimal("0.0001"))
    row.priced = priced
    row.committed_at = utcnow()
    row.error = None
    db.commit()


def refund(db: Session, reservation: Reservation | None, error: str | None = None) -> None:
    """Release a failed operation. It never counts toward usage or cost."""
    if reservation is None or reservation.usage_id is None:
        return
    row = db.get(BillingUsage, reservation.usage_id)
    if row is None:
        return
    row.status = "refunded"
    row.cost = ZERO
    row.error = (error or "Operation failed.")[:1000]
    db.commit()


@contextmanager
def metered(
    db: Session,
    user: User,
    operation: str,
    *,
    quantity: int = 1,
    unit: str | None = None,
    idempotency_key: str | None = None,
    meta: dict | None = None,
) -> Iterator[Reservation]:
    """Reserve -> run -> commit, refunding automatically when the block raises."""
    reservation = reserve(
        db,
        user,
        operation,
        quantity=quantity,
        unit=unit,
        idempotency_key=idempotency_key,
        meta=meta,
    )
    try:
        yield reservation
    except BaseException as exc:  # noqa: BLE001 - refund before re-raising
        refund(db, reservation, f"{type(exc).__name__}: {exc}")
        raise
    commit(db, reservation)


# ---------------------------------------------------------------------------
# Read models
# ---------------------------------------------------------------------------
def subscription_payload(db: Session, user_id: int) -> dict:
    subscription = db.scalar(select(Subscription).where(Subscription.user_id == user_id))
    plan, _ = resolve_plan(db, user_id)
    cat = catalog()
    return {
        "status": subscription.status if subscription else ("default" if plan else "none"),
        "plan": _plan_payload(plan) if plan else None,
        "provider": subscription.provider if subscription else None,
        "provider_customer_id": subscription.provider_customer_id if subscription else None,
        "current_period_start": subscription.current_period_start if subscription else None,
        "current_period_end": subscription.current_period_end if subscription else None,
        "cancel_at_period_end": subscription.cancel_at_period_end if subscription else False,
        "billing_enabled": settings.billing_enabled,
        "plans_configured": cat.configured,
    }


def _plan_payload(plan: Plan | None) -> dict | None:
    if plan is None:
        return None
    return {
        "id": plan.id,
        "name": plan.name,
        "price": plan.price,
        "currency": plan.currency,
        "interval": plan.interval,
        "limits": plan.limits,
        "checkout_available": bool(settings.stripe_secret_key and plan_price_id(plan)),
    }


def plans_payload() -> dict:
    cat = catalog()
    return {
        "configured": cat.configured,
        "error": cat.error,
        "billing_enabled": settings.billing_enabled,
        "currency": settings.billing_currency,
        "default_plan": settings.billing_default_plan,
        "checkout_available": bool(settings.stripe_secret_key),
        "plans": [_plan_payload(plan) for plan in cat.plans],
    }


def usage_summary(db: Session, user_id: int, period: str | None = None) -> dict:
    _expire_stale_reservations(db, user_id)
    period = period or period_now()
    rows = db.scalars(
        select(BillingUsage)
        .where(BillingUsage.user_id == user_id, BillingUsage.period == period)
        .order_by(BillingUsage.created_at.desc())
    ).all()
    plan, subscription = resolve_plan(db, user_id)
    items: dict[str, dict] = {}
    total_cost = ZERO
    total_committed = 0
    for row in rows:
        item = items.setdefault(
            row.operation,
            {
                "operation": row.operation,
                "unit": row.unit,
                "committed": 0,
                "reserved": 0,
                "refunded": 0,
                "cost": ZERO,
                "priced": row.priced,
            },
        )
        item[row.status] = item.get(row.status, 0) + row.quantity
        if row.status == "committed":
            item["cost"] += row.cost
            total_cost += row.cost
            total_committed += row.quantity
            item["priced"] = item["priced"] or row.priced
        if row.status == "reserved":
            item["priced"] = item["priced"] or row.priced

    configured_costs = operation_costs()
    configured_limits = plan.limits if plan else {}
    for operation in set(configured_costs) | set(configured_limits):
        if operation not in items:
            cost_config = configured_costs.get(operation)
            items[operation] = {
                "operation": operation,
                "unit": cost_config[1] if cost_config else "request",
                "committed": 0,
                "reserved": 0,
                "refunded": 0,
                "cost": ZERO,
                "priced": bool(cost_config and cost_config[2]),
            }

    result_items = []
    for operation, item in items.items():
        limit = plan.limit_for(operation) if plan else None
        used = item["committed"] + item["reserved"]
        result_items.append(
            {
                "operation": operation,
                "unit": item["unit"],
                "committed": item["committed"],
                "reserved": item["reserved"],
                "refunded": item["refunded"],
                "cost": float(item["cost"]),
                "priced": item["priced"],
                "limit": limit,
                "remaining": None if limit is None or limit < 0 else max(0, limit - used),
            }
        )
    result_items.sort(key=lambda i: i["operation"])
    return {
        "period": period,
        "currency": settings.billing_currency,
        "plan": _plan_payload(plan),
        "subscription_status": subscription.status if subscription else ("default" if plan else "none"),
        "items": result_items,
        "total_committed": total_committed,
        "total_cost": float(total_cost),
    }


def events_payload(db: Session, user_id: int, limit: int = 50) -> list[dict]:
    rows = db.scalars(
        select(BillingEvent)
        .where(BillingEvent.user_id == user_id)
        .order_by(BillingEvent.received_at.desc())
        .limit(max(1, min(limit, 200)))
    ).all()
    return [
        {
            "id": row.id,
            "provider": row.provider,
            "event_id": row.event_id,
            "event_type": row.event_type,
            "status": row.status,
            "error": row.error,
            "received_at": row.received_at,
        }
        for row in rows
    ]


# ---------------------------------------------------------------------------
# Webhook processing
# ---------------------------------------------------------------------------
def _from_unix(value: Any) -> datetime | None:
    if value is None:
        return None
    try:
        return datetime.utcfromtimestamp(int(value))
    except (TypeError, ValueError, OSError):
        return None


def _upsert_subscription(db: Session, user_id: int, **values) -> Subscription:
    subscription = db.scalar(select(Subscription).where(Subscription.user_id == user_id))
    if subscription is None:
        subscription = Subscription(user_id=user_id)
        db.add(subscription)
    for key, value in values.items():
        if value is not None:
            setattr(subscription, key, value)
    return subscription


def process_webhook_event(db: Session, event: dict) -> BillingEvent:
    """Record and apply a verified provider event. Replays are ignored."""
    provider = "stripe"
    event_id = str(event.get("id") or "")
    event_type = str(event.get("type") or "unknown")
    data = event.get("data") or {}
    obj = data.get("object") if isinstance(data, dict) else None
    obj = obj if isinstance(obj, dict) else {}

    if event_id:
        existing = db.scalar(
            select(BillingEvent).where(
                BillingEvent.provider == provider, BillingEvent.event_id == event_id
            )
        )
        if existing is not None:
            return existing

    row = BillingEvent(
        provider=provider,
        event_id=event_id or f"anonymous:{uuid.uuid4().hex}",
        event_type=event_type,
        payload=event,
        status="ignored",
    )
    db.add(row)

    metadata = obj.get("metadata") if isinstance(obj.get("metadata"), dict) else {}
    user_id = _int_or_none(metadata.get("user_id"))
    plan_id = metadata.get("plan_id")

    subscription_id = obj.get("subscription") or obj.get("id")
    customer_id = obj.get("customer")
    if user_id is None:
        subscription = _find_subscription(db, None, customer_id, subscription_id)
        user_id = subscription.user_id if subscription else None

    try:
        if event_type == "checkout.session.completed":
            if user_id is None:
                raise ValueError("checkout session has no user_id metadata")
            _upsert_subscription(
                db,
                user_id,
                plan_id=str(plan_id) if plan_id else None,
                status="active" if obj.get("status") in (None, "complete") else str(obj.get("status")),
                provider=provider,
                provider_customer_id=customer_id,
                provider_subscription_id=subscription_id,
            )
            row.status = "processed"
        elif event_type in {"customer.subscription.created", "customer.subscription.updated"}:
            sub = _find_subscription(db, user_id, customer_id, obj.get("id"))
            if sub is None and user_id is None:
                raise ValueError("subscription event cannot be matched to a user")
            target_user = user_id or (sub.user_id if sub else None)
            if target_user is None:
                raise ValueError("subscription event has no user")
            _upsert_subscription(
                db,
                target_user,
                plan_id=str(plan_id) if plan_id else (sub.plan_id if sub else None),
                status=str(obj.get("status") or "active"),
                provider=provider,
                provider_customer_id=customer_id,
                provider_subscription_id=obj.get("id"),
                current_period_start=_from_unix(obj.get("current_period_start")),
                current_period_end=_from_unix(obj.get("current_period_end")),
                cancel_at_period_end=bool(obj.get("cancel_at_period_end")),
            )
            row.status = "processed"
        elif event_type == "customer.subscription.deleted":
            sub = _find_subscription(db, user_id, customer_id, obj.get("id"))
            if sub is not None:
                sub.status = "canceled"
                sub.cancel_at_period_end = False
            row.status = "processed"
        elif event_type in {"invoice.paid", "invoice.payment_succeeded"}:
            sub = _find_subscription(db, user_id, customer_id, obj.get("subscription"))
            if sub is not None:
                sub.status = "active"
            row.status = "processed" if sub is not None else "ignored"
        elif event_type == "invoice.payment_failed":
            sub = _find_subscription(db, user_id, customer_id, obj.get("subscription"))
            if sub is not None:
                sub.status = "past_due"
            row.status = "processed" if sub is not None else "ignored"
        else:
            row.status = "ignored"
        if user_id is not None:
            row.user_id = user_id
    except Exception as exc:  # noqa: BLE001 - recorded, webhook still acknowledged
        row.status = "failed"
        row.error = f"{type(exc).__name__}: {exc}"
        logger.exception("billing webhook %s failed", event_id or event_type)

    db.commit()
    db.refresh(row)
    return row


def _find_subscription(
    db: Session,
    user_id: int | None,
    customer_id: Any,
    subscription_id: Any,
) -> Subscription | None:
    if user_id is not None:
        found = db.scalar(select(Subscription).where(Subscription.user_id == user_id))
        if found is not None:
            return found
    if subscription_id:
        found = db.scalar(
            select(Subscription).where(
                Subscription.provider_subscription_id == str(subscription_id)
            )
        )
        if found is not None:
            return found
    if customer_id:
        return db.scalar(
            select(Subscription).where(
                Subscription.provider_customer_id == str(customer_id)
            )
        )
    return None


def _int_or_none(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
