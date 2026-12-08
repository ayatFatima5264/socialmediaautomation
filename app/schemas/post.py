"""Pydantic models for the post-generation API.

These define the JSON contract between the FastAPI backend and the React
frontend, so the shapes here are what the UI should expect.
"""
from __future__ import annotations

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field


class Platform(str, Enum):
    instagram = "instagram"
    facebook = "facebook"
    twitter = "twitter"  # Twitter / X
    linkedin = "linkedin"
    threads = "threads"
    pinterest = "pinterest"


class Tone(str, Enum):
    professional = "professional"
    casual = "casual"
    funny = "funny"
    inspirational = "inspirational"
    bold = "bold"
    friendly = "friendly"
    informative = "informative"
    promotional = "promotional"


class GeneratePostRequest(BaseModel):
    # Accepts a short prompt OR longer source text extracted from an article,
    # web page or document (the "Create From" sources).
    topic: str = Field(..., min_length=2, max_length=8000,
                       description="What the post is about, or source text.")
    tone: Tone = Tone.professional
    # A specific platform, or omit / pass null to generate for ALL platforms.
    platform: Platform | None = Field(
        default=None,
        description="Target platform. If null, generates for every platform.",
    )
    audience: str | None = Field(
        default=None, max_length=200,
        description="Optional target audience, e.g. 'startup founders'.",
    )
    include_hashtags: bool = True
    # When true, also returns a short and a long variant of the post.
    variants: bool = False
    # Optional per-request override of the configured provider ("groq"/"mock").
    provider: str | None = None


class GeneratedPost(BaseModel):
    platform: Platform
    text: str
    short_version: str | None = None
    long_version: str | None = None
    hashtags: list[str] = Field(default_factory=list)
    character_count: int = 0
    char_limit: int | None = None
    within_limit: bool = True


class GeneratePostResponse(BaseModel):
    provider: str
    model: str
    results: list[GeneratedPost]


# ---------------------------------------------------------------------------
# Persistence / scheduling
# ---------------------------------------------------------------------------
class PostStatus(str, Enum):
    draft = "draft"            # saved, not scheduled
    scheduled = "scheduled"    # has a future publish time, awaiting the scheduler
    publishing = "publishing"  # being published right now (transient)
    published = "published"    # successfully published
    simulated = "simulated"    # adapter simulated success; not live publication
    failed = "failed"          # publish attempt failed


class PostCreate(BaseModel):
    platform: Platform
    content: str = Field(..., min_length=1, max_length=63206)
    hashtags: list[str] = Field(default_factory=list)
    # Optional attached visuals, each like {"type": "image", "url": <public URL>}.
    # Persisted to Post.media so publishers that support media (Instagram, X,
    # LinkedIn) receive the image(s) on publish. None/empty for text-only posts.
    media: list[dict] | None = None
    # Platform-specific publishing choices for this post, passed through to the
    # publisher. Pinterest uses {"board_id": "<id>", "link": "<destination>"};
    # platforms that need nothing extra leave it null.
    platform_options: dict | None = None
    # If set and in the future, the post is scheduled; otherwise it's a draft.
    scheduled_time: datetime | None = None


class PostUpdate(BaseModel):
    content: str | None = Field(default=None, min_length=1, max_length=63206)
    hashtags: list[str] | None = None
    # Replaces the stored platform options (e.g. changing the Pinterest board
    # before a scheduled Pin goes out). Omit to leave them untouched.
    platform_options: dict | None = None
    # Setting this (to a future time) (re)schedules the post.
    scheduled_time: datetime | None = None


class PostRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: int
    platform: Platform
    content: str
    hashtags: list[str]
    status: PostStatus
    scheduled_time: datetime | None
    published_time: datetime | None
    external_id: str | None
    error: str | None
    publish_attempts: int = 0
    publish_outcome_uncertain: bool = False
    # Echoed back so the UI can show what a post will publish with (e.g. the
    # Pinterest board a scheduled Pin targets).
    platform_options: dict | None = None
    created_at: datetime
