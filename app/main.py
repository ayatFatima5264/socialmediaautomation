"""FastAPI entrypoint for the Xelobot backend.

Run from the project root (social-saas/):
    venv/Scripts/uvicorn app.main:app --reload
Then open http://localhost:8000/docs
"""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.config import settings
from app.core.feature_gates import (
    FeatureDisabled,
    require_feature,
    require_feature_optional,
)
from app.database import init_db
from app.routes import (
    ads,
    agent,
    analytics,
    autopilot,
    auth,
    billing,
    business_profile,
    contact,
    dashboard,
    features,
    instagram,
    media,
    oauth,
    planner,
    posts,
    schedule,
    social,
    video,
    video_ai,
    video_editor,
    video_exports,
    video_media,
    video_music,
    video_repurpose,
    video_subtitles,
    video_thumbnails,
    video_voice,
)
from app.services.analytics.service import analytics_loop
from app.services.publisher.registry import _REAL_PLATFORMS
from app.services.scheduler import scheduler_loop

logging.basicConfig(level=logging.INFO)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Create tables on startup (dev convenience; use migrations in production).
    init_db()

    # Start the background auto-publish scheduler. Analytics sync only runs when
    # the deployment has Analytics enabled; its service functions also check the
    # per-user allowlist before writing anything.
    stop_event = asyncio.Event()
    task = asyncio.create_task(scheduler_loop(stop_event))
    analytics_task = (
        asyncio.create_task(analytics_loop(stop_event))
        if settings.analytics_enabled
        else None
    )
    try:
        yield
    finally:
        stop_event.set()
        await task
        if analytics_task is not None:
            await analytics_task


app = FastAPI(
    title="Xelobot API",
    description="AI-powered multi-platform social post generation.",
    version="0.2.0",
    lifespan=lifespan,
)


@app.exception_handler(FeatureDisabled)
async def feature_disabled_handler(request: Request, exc: FeatureDisabled) -> JSONResponse:
    """Stable 503 contract for every disabled or unauthorized feature."""
    return JSONResponse(
        status_code=503,
        content={"error": "feature_disabled", "feature": exc.feature},
    )


app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_origin_regex=settings.cors_origin_regex or None,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth.router)
app.include_router(features.router)
app.include_router(posts.router)
app.include_router(schedule.router)
app.include_router(social.router)
app.include_router(oauth.router)
app.include_router(instagram.router)
app.include_router(media.router)
app.include_router(business_profile.router)
app.include_router(planner.router, dependencies=[Depends(require_feature("planner"))])
app.include_router(ads.router, dependencies=[Depends(require_feature_optional("ads"))])
app.include_router(contact.router)
app.include_router(agent.router, dependencies=[Depends(require_feature("agent"))])
app.include_router(analytics.router, dependencies=[Depends(require_feature("analytics"))])
app.include_router(billing.router)
app.include_router(dashboard.router)
app.include_router(autopilot.router, dependencies=[Depends(require_feature("autopilot"))])
app.include_router(video.router)
# Registered separately from `video.router`: this one is public by design (a
# social platform fetches an asset with none of our credentials), and keeping
# it on its own router stops a future auth dependency being added to the whole
# Video Studio group and silently breaking publishing.
app.include_router(video.storage_router)
app.include_router(video_voice.router)
app.include_router(video_subtitles.router)
app.include_router(video_ai.router, dependencies=[Depends(require_feature("video_ai"))])
app.include_router(video_editor.router)
app.include_router(video_exports.router)
app.include_router(video_media.router)
app.include_router(video_music.router)
app.include_router(video_thumbnails.router)
app.include_router(video_repurpose.router)


@app.get("/")
def home() -> dict:
    return {"status": "ok", "service": "autosocial-ai", "docs": "/docs"}


@app.get("/health")
def health() -> dict:
    """Deployment probe: reports the running commit + key live config so a
    deploy can be verified from outside (Render injects RENDER_GIT_COMMIT)."""
    import os

    commit = (
        os.getenv("RENDER_GIT_COMMIT")
        or os.getenv("GIT_COMMIT")
        or "unknown"
    )
    return {
        "status": "ok",
        "version": app.version,
        "commit": commit[:12],
        "linkedin_api_version": settings.linkedin_api_version,
        "real_publishers": sorted(p.value for p in _REAL_PLATFORMS),
    }
