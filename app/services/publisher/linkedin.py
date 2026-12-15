"""Real LinkedIn publisher - posts to a member profile or Company Page.

Personal destination: author/owner is `urn:li:person:{member_id}`.
Company destination: author/owner is `urn:li:organization:{organization_id}`.

The destination is explicit via post.platform_options.linkedin.destination:
  - "personal" (default)
  - "organization" (requires organization_id; never falls back to personal)
"""
from __future__ import annotations

import logging

from app.models.social_account import SocialAccount
from app.schemas.post import Platform
from app.services.publisher.base import BasePublisher, PublishResult
from app.services.social import linkedin_api

logger = logging.getLogger(__name__)

POST_MAX_CHARS = 3000


class LinkedInPublisher(BasePublisher):
    platform = Platform.linkedin

    def __init__(self, account: SocialAccount | None) -> None:
        self.account = account

    async def publish(
        self,
        *,
        content: str,
        hashtags: list[str],
        image_url: str | None = None,
        media_urls: list[str] | None = None,
        options: dict | None = None,
    ) -> PublishResult:
        text = _compose_post(content, hashtags)
        image = image_url or (media_urls[0] if media_urls else None)
        if self.account is None:
            return PublishResult(success=False, error="LinkedIn destination is not connected.")
        if not text.strip() and not image:
            return PublishResult(success=False, error="Nothing to publish - the post is empty.")
        if len(text) > POST_MAX_CHARS:
            return PublishResult(
                success=False,
                error=(
                    f"Post is {len(text)} characters; LinkedIn allows {POST_MAX_CHARS}. "
                    "Shorten the content or use fewer hashtags."
                ),
            )

        linkedin_opts = (options or {}).get("linkedin") if isinstance(options, dict) else None
        destination = str((linkedin_opts or {}).get("destination") or "personal").lower().strip()
        organization_id = (linkedin_opts or {}).get("organization_id")

        if destination == "organization":
            org_id = linkedin_api.organization_id_from_urn(str(organization_id) if organization_id else None)
            if not org_id:
                return PublishResult(
                    success=False,
                    error="LinkedIn Company Page destination is missing organization_id. Select a Company Page and try again.",
                )
            author_urn = linkedin_api.organization_urn(org_id)
            destination_label = f"company page {author_urn}"
        elif destination == "personal":
            author_urn = linkedin_api.person_urn(self.account.account_id)
            destination_label = "personal profile"
        else:
            return PublishResult(success=False, error=f"Unknown LinkedIn destination '{destination}'.")

        try:
            image_urn = None
            if image:
                image_urn = await linkedin_api.upload_image(
                    access_token=self.account.access_token,
                    owner_urn=author_urn,
                    image_url=image,
                )
            post_id = await linkedin_api.create_post(
                access_token=self.account.access_token,
                author_urn=author_urn,
                text=text,
                image_urn=image_urn,
            )
        except linkedin_api.LinkedInAPIError as exc:
            logger.warning("LinkedIn publish failed (%s): %s", destination_label, exc)
            return PublishResult(success=False, error=_user_message(exc, destination))

        logger.info("Published to LinkedIn %s as %s", destination_label, post_id)
        return PublishResult(success=True, external_id=post_id)


def _compose_post(content: str, hashtags: list[str]) -> str:
    tags = " ".join(f"#{t.lstrip('#')}" for t in (hashtags or []) if t and t.strip())
    content = (content or "").strip()
    return f"{content}\n\n{tags}".strip() if tags else content


def _user_message(exc: linkedin_api.LinkedInAPIError, destination: str) -> str:
    if exc.is_rate_limited:
        return "LinkedIn rate limit reached - the post was not published. Try again later."
    if exc.is_auth_error:
        if destination == "organization":
            return (
                "LinkedIn rejected the Company Page request (missing permission or admin access). "
                "Confirm w_organization_social is granted, the member is a Page admin, then reconnect LinkedIn and try again. "
                f"LinkedIn: {exc.message}"
            )
        return (
            "LinkedIn rejected the access token (expired or permission not granted). "
            "Reconnect your LinkedIn account and try again."
        )
    return f"LinkedIn API error: {exc.message}"
