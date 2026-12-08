"""Pydantic schemas for agent sessions, messages, actions, and responses."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


AgentResponseKind = Literal["ask", "propose", "preview", "execute", "confirm", "error"]
AgentActionStatus = Literal[
    "proposed", "pending_confirmation", "confirmed", "executing", "completed", "failed", "cancelled", "expired", "blocked"
]


class AgentSessionCreate(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    module: str | None = Field(default=None, max_length=60)
    context: dict[str, Any] = Field(default_factory=dict)


class AgentSessionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: int
    title: str
    module: str | None
    status: str
    context_summary: dict[str, Any]
    last_message_at: datetime | None
    created_at: datetime
    updated_at: datetime


class AgentMessageRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    session_id: int
    user_id: int
    role: str
    kind: str
    content: str
    payload: dict[str, Any]
    created_at: datetime


class AgentActionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    session_id: int
    message_id: int | None
    user_id: int
    tool_name: str
    status: str
    requires_confirmation: bool
    confirmation_token: str | None
    idempotency_key: str | None
    input: dict[str, Any]
    preview: dict[str, Any]
    result: dict[str, Any]
    error: str | None
    expires_at: datetime | None = None
    confirmed_at: datetime | None
    executed_at: datetime | None
    completed_at: datetime | None
    cancelled_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class AgentMessageCreate(BaseModel):
    content: str = Field(..., min_length=1, max_length=8000)
    module: str | None = Field(default=None, max_length=60)
    context: dict[str, Any] = Field(default_factory=dict)
    idempotency_key: str | None = Field(default=None, max_length=160)


class AgentActionConfirm(BaseModel):
    confirmation_token: str = Field(..., min_length=8, max_length=120)
    idempotency_key: str | None = Field(default=None, max_length=160)


class AgentActionCancel(BaseModel):
    reason: str | None = Field(default=None, max_length=500)


class AgentActionList(BaseModel):
    actions: list[AgentActionRead]


class AgentResponse(BaseModel):
    kind: AgentResponseKind
    session: AgentSessionRead
    message: AgentMessageRead
    action: AgentActionRead | None = None
    messages: list[AgentMessageRead] = Field(default_factory=list)
    suggested_prompts: list[str] = Field(default_factory=list)
    context: dict[str, Any] = Field(default_factory=dict)


class AgentSessionDetail(BaseModel):
    session: AgentSessionRead
    messages: list[AgentMessageRead]
    actions: list[AgentActionRead]
