"""Server-side feature gates.

The implemented product modules — Agent, Analytics, Autopilot, Planner,
Generator (Image AI) and Video AI — are open to every authenticated user. Their
deployment flags and ``FEATURE_ALLOWED_USER_IDS`` are retained only for the
modules that remain opt-in: AI Ads Studio and Billing.

Anonymous requests are denied for every gated route in production. The
test-only sentinel ``*`` keeps the optional-auth endpoints usable in
``tests/conftest.py``; it is never set in a real deployment.
"""
from __future__ import annotations

from collections.abc import Callable

from fastapi import Depends, HTTPException

from app.config import settings
from app.core.deps import get_current_user, get_current_user_optional
from app.models.user import User

FEATURES = (
    "agent",
    "analytics",
    "autopilot",
    "planner",
    "video_ai",
    "generator",
    "ads",
    "billing",
)

FEATURE_SET = frozenset(FEATURES)

# Product modules that are implemented end-to-end and open to every
# authenticated user. Ads and Billing stay behind deployment flags because they
# still depend on external integrations or an explicit monetization decision.
OPEN_FEATURES = frozenset(
    {
        "agent",
        "analytics",
        "autopilot",
        "planner",
        "video_ai",
        "generator",
    }
)


class FeatureDisabled(Exception):
    """Raised when a disabled or unauthorized feature is requested.

    This is deliberately not an ``HTTPException``: FastAPI would wrap the detail
    under ``{"detail": ...}``. The app-level handler in ``app.main`` returns the
    exact contract ``{"error": "feature_disabled", "feature": ...}`` with 503.
    """

    def __init__(self, feature: str) -> None:
        self.feature = feature
        super().__init__(feature)


def _enabled(feature: str) -> bool:
    """Whether a feature is enabled for this deployment.

    Implemented product modules are always enabled. Only Ads and Billing still
    honour a deployment flag.
    """
    if feature in OPEN_FEATURES:
        return True
    if feature == "billing":
        return bool(settings.billing_enabled)
    return bool(getattr(settings, f"{feature}_enabled", False))


def _allowlist() -> list[str]:
    return settings.allowed_user_ids()


def allowed(feature: str, user_id: int | str | None) -> bool:
    """Whether ``user_id`` may use ``feature`` right now."""
    if feature not in FEATURE_SET or not _enabled(feature):
        return False
    if feature in OPEN_FEATURES:
        if user_id is not None:
            return True
        # Test-only sentinel for optional-auth endpoints. Production leaves
        # FEATURE_ALLOWED_USER_IDS empty, so anonymous callers stay denied.
        return "*" in _allowlist()
    allowlist = _allowlist()
    if not allowlist:
        return False
    if "*" in allowlist:
        return True
    if user_id is None:
        return False
    return str(user_id) in allowlist


def _require(feature: str, user: User | None) -> User | None:
    if feature in OPEN_FEATURES:
        if user is not None:
            return user
        if "*" in _allowlist():
            return None
        raise FeatureDisabled(feature)
    if not _enabled(feature):
        raise FeatureDisabled(feature)
    allowlist = _allowlist()
    if not allowlist:
        raise FeatureDisabled(feature)
    if "*" in allowlist:
        return user
    if user is None or str(user.id) not in allowlist:
        raise FeatureDisabled(feature)
    return user


def require_feature(feature: str) -> Callable[..., User]:
    """Dependency for authenticated, gated routers."""
    if feature not in FEATURE_SET:  # pragma: no cover - programming error
        raise ValueError(f"Unknown feature: {feature}")

    def dependency(user: User = Depends(get_current_user)) -> User:
        return _require(feature, user)  # type: ignore[return-value]

    return dependency


def require_feature_optional(feature: str) -> Callable[..., User | None]:
    """Dependency for gated endpoints that also accept anonymous callers.

    Signed-in users are always allowed. Anonymous callers are allowed only by
    the test-only ``*`` sentinel, so production stays authenticated.
    """
    if feature not in FEATURE_SET:  # pragma: no cover - programming error
        raise ValueError(f"Unknown feature: {feature}")

    def dependency(user: User | None = Depends(get_current_user_optional)) -> User | None:
        return _require(feature, user)

    return dependency


def require_billing_enabled(user: User = Depends(get_current_user)) -> User:
    """Gate risky billing actions.

    Read-only billing information and the Stripe webhook stay available so a
    deployment can still receive events; checkout, portal and cancellation are
    closed while BILLING_ENABLED is false.
    """
    return _require("billing", user)  # type: ignore[return-value]


def feature_payload(user_id: int) -> dict[str, bool]:
    """The authenticated user's navigable feature flags."""
    return {feature: allowed(feature, user_id) for feature in FEATURES}


# ---------------------------------------------------------------------------
# Agent tools
# ---------------------------------------------------------------------------
# Which product feature each Agent tool belongs to. Tools not listed here are
# ordinary Agent/Post tools and only need the Agent feature itself.
TOOL_FEATURES: dict[str, str] = {
    "create_content_plan": "planner",
    "generate_content_plan": "planner",
    "approve_content_plan": "planner",
    "update_plan_post": "planner",
    "regenerate_plan_post": "planner",
    "delete_plan_post": "planner",
    "add_plan_post": "planner",
    "create_autopilot_rule": "autopilot",
    "update_autopilot_rule": "autopilot",
    "activate_autopilot": "autopilot",
    "pause_autopilot": "autopilot",
    "resume_autopilot": "autopilot",
    "stop_autopilot": "autopilot",
    "generate_social_posts": "generator",
    "revise_social_posts": "generator",
    "edit_image_layers": "generator",
    "create_ai_video_project": "video_ai",
    "rewrite_video_script": "video_ai",
    "update_video_scene": "video_ai",
    "generate_video_scene_visual": "video_ai",
    "generate_video_scene_voice": "video_ai",
    "build_video_timeline": "video_ai",
    "launch_ad_campaign": "ads",
    "spend_ad_budget": "ads",
}

MODULE_FEATURES: dict[str, str] = {
    "planner": "planner",
    "autopilot": "autopilot",
    "generator": "generator",
    "image": "generator",
    "video": "video_ai",
    "ads": "ads",
}


def tool_allowed(tool_name: str) -> bool:
    """Implemented Agent tools are always available.

    ``AGENT_ALLOWED_TOOLS`` is no longer consulted. Tools that depend on an
    unimplemented integration (Ads) are still blocked by the owning feature
    check below and by the tool's own handler.
    """
    return True


def require_agent_tool(tool_name: str, user_id: int | str | None) -> None:
    """Enforce the product feature that owns a tool.

    Implemented features pass for any authenticated user. A tool whose feature
    is still opt-in (Ads) raises ``FeatureDisabled``.
    """
    if not tool_allowed(tool_name):
        raise HTTPException(
            status_code=403,
            detail=f"Agent tool '{tool_name}' is not enabled on this deployment.",
        )
    feature = TOOL_FEATURES.get(tool_name)
    if feature and not allowed(feature, user_id):
        raise FeatureDisabled(feature)


def require_agent_module(module: str | None, user_id: int | str | None) -> None:
    """Enforce the product feature behind an Agent session module."""
    feature = MODULE_FEATURES.get(module or "")
    if feature and not allowed(feature, user_id):
        raise FeatureDisabled(feature)
