"""Real social analytics API."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import get_current_user
from app.database import get_db
from app.models.social_account import SocialAccount
from app.models.user import User
from app.schemas.analytics import (
    AnalyticsOverview,
    AnalyticsStatus,
    AnalyticsSyncResponse,
    TopPostMetric,
)
from app.services.analytics import service as analytics_service

router = APIRouter(prefix="/api/analytics", tags=["analytics"])


@router.get("/overview", response_model=AnalyticsOverview)
def get_overview(
    days: int = Query(default=30, ge=1, le=365),
    top: int = Query(default=5, ge=1, le=20),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Totals from stored platform data only.

    `source` is "unavailable" and `unavailable` explains why whenever a
    platform returned no usable metrics. A metric that is absent from `totals`
    was not reported by the platform - it is not zero.
    """
    return analytics_service.overview(db, user.id, days=days, top=top)


@router.get("/posts", response_model=list[TopPostMetric])
def get_post_metrics(
    limit: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    data = analytics_service.overview(db, user.id, days=90, top=limit)
    return data["top_posts"]


@router.get("/status", response_model=AnalyticsStatus)
def get_status(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return analytics_service.status(db, user.id)


@router.post("/sync", response_model=AnalyticsSyncResponse)
async def sync_analytics(
    days: int | None = Query(default=None, ge=1, le=365),
    force: bool = Query(default=False),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    results = await analytics_service.sync_user(
        db, user.id, days=days, trigger="manual", force=force
    )
    return {"synced": [r.__dict__ for r in results]}


@router.post("/accounts/{account_id}/sync", response_model=AnalyticsSyncResponse)
async def sync_account(
    account_id: int,
    days: int | None = Query(default=None, ge=1, le=365),
    force: bool = Query(default=True),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    account = db.scalar(
        select(SocialAccount).where(
            SocialAccount.id == account_id, SocialAccount.user_id == user.id
        )
    )
    if account is None:
        raise HTTPException(status_code=404, detail="Social account not found.")
    result = await analytics_service.sync_account(
        db, account, days=days, trigger="manual", force=force
    )
    return {"synced": [result.__dict__]}
