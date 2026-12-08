"""Agent foundation API routes."""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.deps import get_current_user
from app.database import get_db
from app.models.user import User
from app.schemas.agent import (
    AgentActionCancel,
    AgentActionConfirm,
    AgentActionList,
    AgentMessageCreate,
    AgentResponse,
    AgentSessionCreate,
    AgentSessionDetail,
    AgentSessionRead,
)
from app.services.agent import AgentService

router = APIRouter(prefix="/api/agent", tags=["agent"])


@router.post("/sessions", response_model=AgentSessionRead, status_code=201)
def create_session(
    body: AgentSessionCreate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    service = AgentService(db, user)
    return service.create_session(title=body.title, module=body.module, context=body.context)


@router.get("/sessions/{session_id}", response_model=AgentSessionDetail)
def get_session(
    session_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    service = AgentService(db, user)
    session, messages, actions = service.get_session_detail(session_id)
    return {"session": session, "messages": messages, "actions": actions}


@router.get("/sessions/{session_id}/actions", response_model=AgentActionList)
def list_actions(
    session_id: int,
    status: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    service = AgentService(db, user)
    return {"actions": service.list_actions(session_id, status=status)}


@router.post("/sessions/{session_id}/messages", response_model=AgentResponse)
def send_message(
    session_id: int,
    body: AgentMessageCreate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    service = AgentService(db, user)
    return service.send_message(
        session_id,
        content=body.content,
        module=body.module,
        context=body.context,
        idempotency_key=body.idempotency_key,
    )


@router.post("/sessions/{session_id}/confirm", response_model=AgentResponse)
def confirm_action(
    session_id: int,
    body: AgentActionConfirm,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    service = AgentService(db, user)
    return service.confirm_action(
        session_id,
        confirmation_token=body.confirmation_token,
        idempotency_key=body.idempotency_key,
    )


@router.post("/sessions/{session_id}/actions/{action_id}/cancel", response_model=AgentResponse)
def cancel_action(
    session_id: int,
    action_id: int,
    body: AgentActionCancel | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    service = AgentService(db, user)
    return service.cancel_action(session_id, action_id=action_id, reason=(body.reason if body else None))
