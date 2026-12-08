"""User-scoped Autopilot controls and review actions."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import get_current_user
from app.database import get_db
from app.models.autopilot import AutopilotRun
from app.models.user import User
from app.services import autopilot as service

router = APIRouter(prefix="/api/autopilot", tags=["autopilot"])


class AutomationUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=200)
    instructions: str | None = Field(default=None, max_length=2000)
    platforms: list[str] | None = None
    goals: list[str] | None = None
    content_mix: list[str] | None = None
    posts_per_week: int | None = Field(default=None, ge=1, le=7)
    duration_days: int | None = Field(default=None, ge=7, le=31)
    timezone: str | None = Field(default=None, max_length=64)
    auto_publish: bool | None = None


class ActivationRequest(BaseModel):
    auto_publish: bool | None = None


class ReviewRequest(BaseModel):
    approve: bool


@router.get("/automations")
def list_automations(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    return {"automations": service.list_automations(db, user)}


@router.get("/automations/{automation_id}")
def get_automation(automation_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    row = service.owned_automation(db, automation_id, user)
    return service.read_automation(db, row)


@router.patch("/automations/{automation_id}")
def update_automation(automation_id: int, body: AutomationUpdate, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    row = service.owned_automation(db, automation_id, user)
    row = service.update_automation(db, row, body.model_dump(exclude_unset=True))
    return service.read_automation(db, row)


@router.post("/automations/{automation_id}/activate")
def activate_automation(automation_id: int, body: ActivationRequest | None = None, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    row = service.owned_automation(db, automation_id, user)
    row = service.activate(db, row, auto_publish=body.auto_publish if body else None)
    return service.read_automation(db, row)


@router.post("/automations/{automation_id}/pause")
def pause_automation(automation_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    row = service.pause(db, service.owned_automation(db, automation_id, user))
    return service.read_automation(db, row)


@router.post("/automations/{automation_id}/resume")
def resume_automation(automation_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    row = service.resume(db, service.owned_automation(db, automation_id, user))
    return service.read_automation(db, row)


@router.post("/automations/{automation_id}/stop")
def stop_automation(automation_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    row = service.stop(db, service.owned_automation(db, automation_id, user))
    return service.read_automation(db, row)


@router.post("/automations/{automation_id}/runs/{run_id}/review")
def review_run(automation_id: int, run_id: int, body: ReviewRequest, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    row = service.owned_automation(db, automation_id, user)
    run = db.scalars(select(AutopilotRun).where(AutopilotRun.id == run_id, AutopilotRun.automation_id == row.id)).first()
    if run is None:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="Autopilot run not found")
    result = service.approve_run(db, row, run, approve=body.approve)
    return {**result, "automation": service.read_automation(db, row)}
