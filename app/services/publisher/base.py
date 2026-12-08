"""Publisher abstraction.

Each platform implements the same contract: take post content + hashtags and
publish it, returning a PublishResult. Today these are simulated; swapping in
real platform APIs (Meta Graph API, X API, LinkedIn API, ...) means adding a
real BasePublisher subclass and registering it — nothing else changes.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

from app.schemas.post import Platform


@dataclass
class PublishResult:
    success: bool
    external_id: str | None = None  # the post id returned by the platform
    error: str | None = None
    simulated: bool = False  # true means no external platform accepted a post


class BasePublisher(ABC):
    platform: Platform

    @abstractmethod
    async def publish(
        self,
        *,
        content: str,
        hashtags: list[str],
        image_url: str | None = None,
        media_urls: list[str] | None = None,
        options: dict | None = None,
    ) -> PublishResult:
        """Publish a post to the platform.

        `image_url` is a single publicly reachable media URL (legacy single-image
        contract). `media_urls` is the ordered list of public media URLs from
        `Post.media`, for platforms that support several (e.g. X, up to 4 images).
        A publisher uses whichever it supports; text-only platforms ignore both.

        `options` carries per-post, platform-specific choices made in the UI and
        persisted on `Post.platform_options` — e.g. Pinterest's target
        `board_id` and destination `link`. Publishers that need none ignore it.
        Every argument defaults to None so existing callers are unaffected.
        """
        raise NotImplementedError
