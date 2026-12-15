"""Agent foundation: context assembly, tool registry, orchestration, audit."""
from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

from app.core.feature_gates import (
    FeatureDisabled,
    require_agent_module,
    require_agent_tool,
)
from app.core.timeutils import to_naive_utc, utcnow
from app.models.agent import AgentAction, AgentAuditLog, AgentMessage, AgentSession
from app.models.autopilot import AutopilotAutomation
from app.models.content_plan import ContentPlan, PlannerSettings
from app.models.post import Post
from app.models.social_account import SocialAccount
from app.models.user import User
from app.schemas.agent import AgentResponse
from app.schemas.content_plan import PlannerSetup
from app.schemas.post import GeneratePostRequest, Platform, PostStatus, Tone
from app.services.agent.context import build_agent_context
from app.services.planner import scheduling, signals, strategy
from app.services.planner.runner import regenerate_post, run_generation
from app.services.scheduler import publish_post
from app.services import autopilot as autopilot_service
from app.services.social_accounts import service as social_service
from app.services.social_accounts.service import effective_status
from app.schemas.social_account import AccountStatus
from app.services import business_profile_service
from app.services.providers import ProviderError, get_provider
from app.services.ai_service import _parse_json as _parse_ai_json, assist_text, generate_posts, interpret_image_edit
from app.services.billing import service as billing_service
from app.services.billing.service import BillingLimitExceeded
from app.config import settings

SENSITIVE_TOOLS = {
    "publish_post", "schedule_post", "delete_post", "disconnect_account", "launch_ad_campaign", "spend_ad_budget",
    "generate_content_plan", "approve_content_plan", "activate_autopilot", "delete_plan_post",
}

#: Which billable operation each tool consumes. Tools that only read data or
#: move existing posts are absent and therefore free. The same tool key is used
#: as the usage idempotency scope (`agent:<action id>`), so re-running an action
#: charges once.
# Tools billed by the agent itself because their implementation is a direct
# service call with no route-level metering. Video tools are deliberately absent:
# their routes/services already own the single reservation (script text, voice,
# project creation) or bill conditionally in `attach_ai_image` only when an AI
# image is actually generated. Reserving again here double-charged one request.
TOOL_OPERATIONS: dict[str, str] = {
    "generate_social_posts": "text_generation",
    "revise_social_posts": "text_generation",
    "regenerate_plan_post": "text_generation",
    "generate_content_plan": "text_generation",
    "create_content_plan": "text_generation",
    "edit_image_layers": "image_edit",
}
CONFIRMATION_TTL = timedelta(minutes=15)


@dataclass(frozen=True)
class ToolDef:
    name: str
    description: str
    requires_confirmation: bool
    handler: Callable[[AgentSession, dict[str, Any]], dict[str, Any]]
    preview_builder: Callable[[AgentSession, dict[str, Any]], dict[str, Any]] | None = None


def _summary(value: Any, limit: int = 8000) -> dict[str, Any]:
    try:
        text = json.dumps(value, default=str)
    except Exception:
        text = str(value)
    if len(text) > limit:
        return {"truncated": True, "preview": text[:limit], "type": type(value).__name__}
    if isinstance(value, dict):
        return value
    try:
        return {"value": json.loads(json.dumps(value, default=str))}
    except Exception:
        return {"value": str(value)}


def _token() -> str:
    return secrets.token_urlsafe(24)


def _run_async(coro):
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with ThreadPoolExecutor(max_workers=1) as ex:
        return ex.submit(lambda: asyncio.run(coro)).result()


def log_audit(db: Session, *, user_id: int, session_id: int | None, action_id: int | None, event_type: str, tool_name: str | None, status: str, input_summary: dict[str, Any] | None = None, output_summary: dict[str, Any] | None = None, error: str | None = None) -> AgentAuditLog:
    row = AgentAuditLog(session_id=session_id, action_id=action_id, user_id=user_id, event_type=event_type, tool_name=tool_name, status=status, input_summary=_summary(input_summary or {}), output_summary=_summary(output_summary or {}), error=error[:4000] if error else None)
    db.add(row); db.commit(); db.refresh(row)
    return row


class AgentService:
    def __init__(self, db: Session, user: User):
        self.db = db
        self.user = user
        self.tools = self._build_tools()

    def _build_tools(self) -> dict[str, ToolDef]:
        return {
            "get_context": ToolDef("get_context", "Return safe user-scoped context.", False, self._tool_get_context),
            "get_analytics_overview": ToolDef("get_analytics_overview", "Get real analytics overview for the user.", False, self._tool_get_analytics_overview),
            "generate_social_posts": ToolDef("generate_social_posts", "Generate real social captions and hashtags using the existing post generation service.", False, self._tool_generate_social_posts),
            "revise_social_posts": ToolDef("revise_social_posts", "Revise the latest generated caption using the existing AI copy editing service.", False, self._tool_revise_social_posts),
            "remove_generated_images": ToolDef("remove_generated_images", "Remove generated images from the current post previews without changing captions, hashtags, or settings.", False, self._tool_remove_generated_images),
            "edit_image_layers": ToolDef("edit_image_layers", "Interpret an image edit and apply the supported layer operations to the active image preview.", False, self._tool_edit_image_layers),
            "create_ai_video_project": ToolDef("create_ai_video_project", "Create an AI video project with a real generated script and storyboard.", False, self._tool_create_ai_video_project),
            "rewrite_video_script": ToolDef("rewrite_video_script", "Rewrite a section of the current project's script and save the revised script through the video API.", False, self._tool_rewrite_video_script),
            "update_video_scene": ToolDef("update_video_scene", "Update an existing storyboard scene through the video API.", False, self._tool_update_video_scene),
            "generate_video_scene_visual": ToolDef("generate_video_scene_visual", "Generate or select a visual for one storyboard scene through the existing video API.", False, self._tool_generate_video_scene_visual),
            "generate_video_scene_voice": ToolDef("generate_video_scene_voice", "Generate narration for one storyboard scene through the existing metered voice API.", False, self._tool_generate_video_scene_voice),
            "build_video_timeline": ToolDef("build_video_timeline", "Create subtitles and assemble the storyboard into the existing editable video timeline.", False, self._tool_build_video_timeline),
            "create_content_plan": ToolDef("create_content_plan", "Create a content plan strategy from explicit inputs.", False, self._tool_create_content_plan),
            "create_autopilot_rule": ToolDef("create_autopilot_rule", "Prepare a persistent Autopilot rule and strategy from the user's goals; leave it as a draft until the user approves activation.", False, self._tool_create_autopilot_rule),
            "update_autopilot_rule": ToolDef("update_autopilot_rule", "Update an owned draft or paused Autopilot rule from requested changes.", False, self._tool_update_autopilot_rule),
            "activate_autopilot": ToolDef("activate_autopilot", "Activate the reviewed Autopilot configuration. Auto-publishing remains off unless explicitly requested.", True, self._tool_activate_autopilot, self._preview_activate_autopilot),
            "pause_autopilot": ToolDef("pause_autopilot", "Pause an active Autopilot rule so it will not run.", False, self._tool_pause_autopilot),
            "resume_autopilot": ToolDef("resume_autopilot", "Resume a paused Autopilot rule.", False, self._tool_resume_autopilot),
            "stop_autopilot": ToolDef("stop_autopilot", "Stop an Autopilot rule permanently.", False, self._tool_stop_autopilot),
            "generate_content_plan": ToolDef("generate_content_plan", "Generate posts for an existing content plan.", True, self._tool_generate_content_plan, self._preview_generate_content_plan),
            "approve_content_plan": ToolDef("approve_content_plan", "Approve pending planner posts and schedule them for publication.", True, self._tool_approve_content_plan, self._preview_approve_content_plan),
            "update_plan_post": ToolDef("update_plan_post", "Update a planner post content/caption/hashtags/topic/schedule/platform fields where supported.", False, self._tool_update_plan_post),
            "regenerate_plan_post": ToolDef("regenerate_plan_post", "Regenerate a single planner post in place.", False, self._tool_regenerate_plan_post),
            "delete_plan_post": ToolDef("delete_plan_post", "Delete a single planner post from a plan.", True, self._tool_delete_plan_post, self._preview_delete_plan_post),
            "add_plan_post": ToolDef("add_plan_post", "Add a new draft post to an existing plan.", False, self._tool_add_plan_post),
            "publish_post": ToolDef("publish_post", "Publish an existing user-owned post immediately.", True, self._tool_publish_post, self._preview_publish_post),
            "schedule_post": ToolDef("schedule_post", "Schedule an existing user-owned post.", True, self._tool_schedule_post, self._preview_schedule_post),
            "delete_post": ToolDef("delete_post", "Delete an existing user-owned post.", True, self._tool_delete_post, self._preview_delete_post),
            "disconnect_account": ToolDef("disconnect_account", "Disconnect a connected social account.", True, self._tool_disconnect_account, self._preview_disconnect_account),
            "launch_ad_campaign": ToolDef("launch_ad_campaign", "Launch an ad campaign/spend money. Not executable without real ad integration.", True, self._tool_unavailable_sensitive, self._preview_unavailable_sensitive),
            "spend_ad_budget": ToolDef("spend_ad_budget", "Spend ad budget. Not executable without real ad integration.", True, self._tool_unavailable_sensitive, self._preview_unavailable_sensitive),
        }

    def _session(self, session_id: int) -> AgentSession:
        session = self.db.get(AgentSession, session_id)
        if session is None or session.user_id != self.user.id:
            raise HTTPException(status_code=404, detail="Agent session not found")
        return session

    def _owned_post(self, post_id: int) -> Post:
        post = self.db.get(Post, post_id)
        if post is None or post.user_id != self.user.id:
            raise HTTPException(status_code=404, detail="Post not found")
        return post

    def _owned_account(self, platform: str) -> SocialAccount:
        try:
            p = Platform(platform)
        except Exception as exc:
            raise HTTPException(status_code=422, detail="Invalid platform") from exc
        account = self.db.scalars(select(SocialAccount).where(SocialAccount.user_id == self.user.id, SocialAccount.platform == p.value)).first()
        if account is None:
            raise HTTPException(status_code=404, detail="Account not found")
        return account

    def _parse_datetime(self, value: Any, *, require_timezone: bool = False) -> datetime:
        if isinstance(value, datetime):
            dt = value
        elif isinstance(value, str) and value.strip():
            raw = value.strip()
            # Support common ISO 8601 forms: Z suffix, explicit offsets, space separator.
            if raw.endswith("Z") or raw.endswith("z"):
                raw = raw[:-1] + "+00:00"
            raw = raw.replace(" ", "T", 1) if " " in raw and "T" not in raw else raw
            # Normalize +0500 / -0530 to +05:00 / -05:30 for fromisoformat compatibility.
            m = re.search(r"([+-])(\d{2})(\d{2})$", raw)
            if m:
                raw = raw[:-5] + f"{m.group(1)}{m.group(2)}:{m.group(3)}"
            try:
                dt = datetime.fromisoformat(raw)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail="Invalid datetime format. Use ISO 8601, for example 2026-12-10T09:00:00Z or 2026-12-10T09:00:00+05:00.") from exc
        else:
            raise HTTPException(status_code=422, detail="scheduled_time is required")
        if dt.tzinfo is None:
            if require_timezone:
                raise HTTPException(status_code=422, detail="Please include a timezone in the scheduled time (for example Z for UTC or an offset like +05:00) so I don't schedule it at the wrong time.")
            # Preserve existing behavior for internal callers: treat naive as UTC.
            dt = dt.replace(tzinfo=timezone.utc)
        return dt

    def _tool_get_context(self, session: AgentSession, input: dict[str, Any]) -> dict[str, Any]:
        return {"context": build_agent_context(self.db, self.user, module=session.module)}

    def _tool_get_analytics_overview(self, session: AgentSession, input: dict[str, Any]) -> dict[str, Any]:
        days = int(input.get("days") or 30)
        days = max(1, min(days, 90))
        from app.services.analytics import service as analytics_service
        overview = analytics_service.overview(self.db, self.user.id, days=days, top=5)
        return {
            "analytics": {
                "days": overview.get("days"),
                "totals": overview.get("totals", {}),
                "changes": overview.get("changes", {}),
                "top_posts": overview.get("top_posts", [])[:5],
                "low_posts": overview.get("low_posts", [])[:3],
                "audiences": overview.get("audiences", {}),
                "unavailable": overview.get("unavailable", []),
                "last_synced_at": overview.get("last_synced_at").isoformat() if overview.get("last_synced_at") else None,
            }
        }

    def _general_prompt_context(self, session: AgentSession) -> dict[str, Any]:
        ctx = build_agent_context(self.db, self.user, module=session.module)
        ctx["analytics_7d"] = self._analytics_summary()
        posts = ctx.get("recent_posts") or []
        pending = [p for p in posts if p.get("status") in {"draft", "pending", "scheduled", "failed"}]
        ctx["attention"] = {
            "pending_or_problem_posts": pending[:5],
            "disconnected_accounts": [a for a in (ctx.get("connected_accounts") or []) if a.get("status") != "connected"],
            "connected_account_count": len([a for a in (ctx.get("connected_accounts") or []) if a.get("status") == "connected"]),
        }
        return ctx

    def _llm_general_response(self, session: AgentSession, text: str) -> dict[str, Any]:
        provider = get_provider()
        history = self._history_for_llm(session)
        context = self._general_prompt_context(session)
        system = (
            "You are Xelobot, an AI social media employee inside a real product. "
            "Help with social media questions, account/context analysis, content ideas, post drafting, planning, image/video guidance, scheduling guidance, analytics, and account status. "
            "Use ONLY provided context/history. Never invent connected accounts, posts, plans, analytics, publishing results, or external actions. "
            "Be specific and useful. If asked what needs attention, inspect context and give concrete items (failed/scheduled/draft posts, disconnected accounts, missing profile/accounts, plan status, analytics signals). "
            "If asked to create a post, ask ONE clarifying question only when essential (topic/offer/audience/platform); otherwise draft/propose next action using context. "
            "If asked for a content plan, call create_content_plan when enough info exists; use sensible defaults from context (connected platforms or linkedin, 7 days) and avoid unnecessary questions. "
            "If asked to generate/approve/publish/schedule/delete/disconnect, use the matching tool. Sensitive actions require confirmation and must be routed through tool_call so the system enforces confirmation. "
            "Never claim an action succeeded unless a tool result confirms it. "
            "For image requests: say image generation/editing is available in Image Studio and offer to draft a prompt/caption; do not claim an image was created. "
            "For video requests: say video creation is available in Video Studio and offer to draft a script/brief; do not claim a video was created. "
            "When data is needed call get_context. When performance/analytics is asked call get_analytics_overview. "
            "Supported tools: get_context, get_analytics_overview, create_content_plan, generate_content_plan, approve_content_plan, generate_social_posts, revise_social_posts, publish_post, schedule_post, delete_post, disconnect_account. "
            "Return ONLY JSON with keys: assistant_message (string), tool_call (object|null), clarifying_question (boolean), suggested_prompts (array of strings). "
            "tool_call shape: {\"name\": string, \"input\": object, \"reason\": string}. If no tool is needed, tool_call must be null."
        )
        user = json.dumps({"user_message": text, "module": session.module, "context": context, "conversation_history": history}, ensure_ascii=False)
        raw = _run_async(provider.complete(system=system, user=user, max_tokens=min(getattr(settings, "ai_max_tokens", 1024), 1400), temperature=0.2, json_mode=True, context={"feature": "agent_general_chat"}))
        parsed = _parse_ai_json(raw)
        if not isinstance(parsed, dict):
            raise ValueError("Agent LLM returned invalid JSON")
        return parsed

    def _planned_response_general_llm(self, session: AgentSession, text: str, user_message_id: int, idempotency_key: str | None) -> AgentResponse:
        parsed = self._llm_general_response(session, text)
        msg_text = str(parsed.get("assistant_message") or "").strip()
        suggestions = parsed.get("suggested_prompts") if isinstance(parsed.get("suggested_prompts"), list) else []
        suggestions = [str(s) for s in suggestions[:4] if str(s).strip()]
        call = parsed.get("tool_call")
        allowed = {"get_context", "get_analytics_overview", "create_content_plan", "generate_content_plan", "approve_content_plan", "generate_social_posts", "revise_social_posts", "publish_post", "schedule_post", "delete_post", "disconnect_account"}
        if isinstance(call, dict) and call.get("name") in allowed:
            name = str(call["name"])
            tool_input = call.get("input") if isinstance(call.get("input"), dict) else {}
            response = self._execute_safe_tool(session, name, tool_input, user_message_id, idempotency_key)
            if suggestions:
                response.suggested_prompts = suggestions
            elif not response.suggested_prompts:
                response.suggested_prompts = self._general_suggestions(self._general_prompt_context(session))
            return response
        if not msg_text:
            msg_text = "What do you want help with for your social media right now?"
        msg = self._add_message(session, role="assistant", kind="ask", content=msg_text, payload={"general_llm": True})
        return AgentResponse(kind="ask", session=session, message=msg, messages=[msg], suggested_prompts=suggestions or self._general_suggestions(self._general_prompt_context(session)), context={"module": session.module})

    def _planned_response_general_fallback(self, session: AgentSession, text: str, user_message_id: int, idempotency_key: str | None) -> AgentResponse:
        ctx = self._general_prompt_context(session)
        lower = text.lower()
        accounts = ctx.get("connected_accounts") or []
        plans = ctx.get("recent_plans") or []
        posts = ctx.get("recent_posts") or []
        attention = ctx.get("attention") or {}
        if any(k in lower for k in ["attention", "what needs", "this week", "priority", "priorities"]):
            lines = []
            disconnected = attention.get("disconnected_accounts") or []
            problem_posts = attention.get("pending_or_problem_posts") or []
            if disconnected:
                lines.append("Disconnected accounts: " + ", ".join([a.get("platform", "?") for a in disconnected]))
            failed = [p for p in problem_posts if p.get("status") == "failed"]
            scheduled = [p for p in problem_posts if p.get("status") == "scheduled"]
            drafts = [p for p in problem_posts if p.get("status") in {"draft", "pending"}]
            if failed:
                lines.append(f"Failed posts needing review: {len(failed)}")
            if scheduled:
                lines.append(f"Scheduled posts queued: {len(scheduled)}")
            if drafts:
                lines.append(f"Draft/pending posts: {len(drafts)}")
            if not accounts:
                lines.append("No connected social accounts yet.")
            if plans:
                latest = plans[0]
                lines.append(f"Latest plan #{latest.get('id')} is {latest.get('status')} ({latest.get('generated_posts',0)}/{latest.get('total_posts',0)} posts).")
            if not lines:
                lines.append("No urgent issues detected from your current account context.")
            msg = self._add_message(session, role="assistant", kind="ask", content="This week needs attention:\n- " + "\n- ".join(lines), payload={"fallback": "attention"})
            return AgentResponse(kind="ask", session=session, message=msg, messages=[msg], suggested_prompts=self._general_suggestions(ctx), context={"module": session.module})
        if any(k in lower for k in ["connected account", "accounts", "platforms connected", "account status"]):
            content = "No connected social accounts found." if not accounts else "Connected accounts:\n" + "\n".join([f"- {a['platform']}: {a['status']}" + (f" (@{a['username']})" if a.get('username') else "") for a in accounts])
            msg = self._add_message(session, role="assistant", kind="execute", content=content, payload={"accounts": accounts})
            return AgentResponse(kind="execute", session=session, message=msg, messages=[msg], suggested_prompts=self._general_suggestions(ctx), context={"module": session.module})
        if any(k in lower for k in ["analytics", "performance", "how are my posts", "engagement"]):
            return self._execute_safe_tool(session, "get_analytics_overview", {"days": 30}, user_message_id, idempotency_key)
        if "plan" in lower or "calendar" in lower:
            if any(k in lower for k in ["create", "make", "build", "plan "]):
                platforms = [a.get("platform") for a in accounts if a.get("status") == "connected"] or ["linkedin"]
                name = "LinkedIn 7-day plan" if "linkedin" in lower else "7-day content plan"
                days = 7
                m = re.search(r"(\\d+)\\s*-?\\s*day", lower)
                if m:
                    days = max(1, min(int(m.group(1)), 30))
                selected = [p for p in ["linkedin","instagram","facebook","x","twitter","pinterest","threads","youtube"] if p in lower]
                if not selected:
                    selected = platforms[:1]
                selected = ["twitter" if p == "x" else p for p in selected]
                return self._execute_safe_tool(session, "create_content_plan", {"platforms": selected[:3], "duration_days": days, "name": name}, user_message_id, idempotency_key)
        if any(k in lower for k in ["create post", "write post", "draft post", "i want to create post", "post for"]):
            platforms = [a.get("platform") for a in accounts if a.get("status") == "connected"] or ["linkedin"]
            plat = next((p for p in ["linkedin","instagram","facebook","twitter","x","pinterest","threads","youtube"] if p in lower), platforms[0])
            plat = "twitter" if plat == "x" else plat
            msg = self._add_message(session, role="assistant", kind="ask", content=f"I can draft that post for {plat}. What topic, offer, or announcement should it focus on? If you want, include the audience and tone.", payload={"fallback": "create_post_clarify", "platform": plat})
            return AgentResponse(kind="ask", session=session, message=msg, messages=[msg], suggested_prompts=[f"Draft a {plat} post about a new product launch", f"Write a {plat} post about AI automation for small businesses"], context={"module": session.module})
        if any(k in lower for k in ["image", "thumbnail", "design", "visual"]):
            msg = self._add_message(session, role="assistant", kind="ask", content="Image generation/editing is available in Image Studio. Tell me the goal, platform, and text/style you want, and I can draft a strong image prompt or caption.", payload={"fallback": "image_guidance"})
            return AgentResponse(kind="ask", session=session, message=msg, messages=[msg], suggested_prompts=["Draft an image prompt for a LinkedIn product launch", "Write a caption for an Instagram promo image"], context={"module": session.module})
        if any(k in lower for k in ["video", "reel", "short"]):
            msg = self._add_message(session, role="assistant", kind="ask", content="Video creation is available in Video Studio. Tell me the topic, platform, and length, and I can draft a script/brief you can use there.", payload={"fallback": "video_guidance"})
            return AgentResponse(kind="ask", session=session, message=msg, messages=[msg], suggested_prompts=["Draft a 30-second Instagram Reel script about our service", "Create a YouTube Shorts brief for a product tip"], context={"module": session.module})
        msg = self._add_message(session, role="assistant", kind="error", content="The AI provider is not configured, so I can't fully understand this request right now. Configure an AI provider for contextual replies. I can still help with connected accounts, analytics, or creating a plan from your connected platforms.", payload={"fallback": "no_llm"})
        return AgentResponse(kind="error", session=session, message=msg, messages=[msg], suggested_prompts=self._general_suggestions(ctx), context={"module": session.module, "provider_configured": False})

    def _tool_generate_social_posts(self, session: AgentSession, input: dict[str, Any]) -> dict[str, Any]:
        topic = str(input.get("topic") or "").strip()
        if len(topic) < 2:
            raise HTTPException(status_code=422, detail="Tell me what the post should be about.")
        raw_platforms = input.get("platforms") or []
        if isinstance(raw_platforms, str):
            raw_platforms = [p.strip() for p in raw_platforms.split(",") if p.strip()]
        if not isinstance(raw_platforms, list) or not raw_platforms:
            raise HTTPException(status_code=422, detail="Choose at least one platform before generating.")
        try:
            platforms = list(dict.fromkeys(Platform(str(p).lower()) for p in raw_platforms))
            tone = Tone(str(input.get("tone") or Tone.professional.value).lower())
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="The requested platform or tone is not supported.") from exc
        if len(platforms) > 6:
            raise HTTPException(status_code=422, detail="Generate for up to six platforms at a time.")

        business_context = business_profile_service.context_for_user(self.db, self.user.id)
        audience = str(input.get("audience") or "").strip() or None
        requests = [
            GeneratePostRequest(
                topic=topic,
                tone=tone,
                platform=platform,
                audience=audience,
                include_hashtags=bool(input.get("include_hashtags", True)),
                variants=bool(input.get("variants", False)),
            )
            for platform in platforms
        ]
        async def generate_all():
            return await asyncio.gather(*[
                generate_posts(req, business_context=business_context)
                for req in requests
            ])

        try:
            responses = _run_async(generate_all())
        except ProviderError as exc:
            raise HTTPException(status_code=502, detail=f"The content provider failed: {exc}") from exc
        results = [item.model_dump(mode="json") for response in responses for item in response.results]
        return {
            "topic": topic,
            "platforms": [p.value for p in platforms],
            "include_images": bool(input.get("include_images", False)),
            "provider": responses[0].provider if responses else None,
            "model": responses[0].model if responses else None,
            "results": results,
        }

    def _tool_revise_social_posts(self, session: AgentSession, input: dict[str, Any]) -> dict[str, Any]:
        previous = self.db.scalars(
            select(AgentAction)
            .where(
                AgentAction.session_id == session.id,
                AgentAction.user_id == self.user.id,
                AgentAction.tool_name.in_(["generate_social_posts", "revise_social_posts"]),
                AgentAction.status == "completed",
            )
            .order_by(AgentAction.id.desc())
        ).first()
        if previous is None or not isinstance(previous.result, dict) or not previous.result.get("results"):
            raise HTTPException(status_code=422, detail="Generate a post first, then I can revise it.")
        instruction = str(input.get("instruction") or "").strip()
        if len(instruction) < 2:
            raise HTTPException(status_code=422, detail="Tell me how you want the caption changed.")
        operation = str(input.get("operation") or "improve").lower()
        if operation not in {"improve", "rewrite", "shorten", "expand", "tone"}:
            operation = "improve"
        tone = str(input.get("tone") or "professional")
        target_platforms = input.get("platforms") or []
        if isinstance(target_platforms, str):
            target_platforms = [p.strip().lower() for p in target_platforms.split(",") if p.strip()]
        old_results = previous.result["results"]
        selected = [
            row for row in old_results
            if not target_platforms or str(row.get("platform", "")).lower() in target_platforms
        ]
        if not selected:
            raise HTTPException(status_code=422, detail="That platform is not in the current generated preview.")
        revised = []
        for row in selected:
            try:
                revised_content = _run_async(assist_text(
                    str(row.get("text") or ""), operation, tone=tone
                ))
            except ProviderError as exc:
                raise HTTPException(status_code=502, detail=f"The content provider failed: {exc}") from exc
            revised.append({**row, "text": revised_content})
        return {
            "topic": previous.result.get("topic"),
            "platforms": [r.get("platform") for r in revised],
            "include_images": bool(previous.result.get("include_images", False)),
            "provider": previous.result.get("provider"),
            "model": previous.result.get("model"),
            "results": revised,
            "revised": True,
            "instruction": instruction,
        }

    @staticmethod
    def _normalize_generator_platform(value: Any) -> str | None:
        text = str(value or "").strip().lower()
        aliases = {
            "ig": "instagram", "fb": "facebook", "x": "twitter", "twitter/x": "twitter",
            "li": "linkedin", "thread": "threads", "pin": "pinterest",
        }
        text = aliases.get(text, text)
        return text if text in {"instagram", "facebook", "twitter", "linkedin", "threads", "pinterest"} else None

    def _latest_message_context(self, session: AgentSession) -> dict[str, Any]:
        message = self.db.scalars(
            select(AgentMessage)
            .where(AgentMessage.session_id == session.id, AgentMessage.user_id == self.user.id, AgentMessage.role == "user")
            .order_by(AgentMessage.id.desc())
        ).first()
        payload = message.payload if message and isinstance(message.payload, dict) else {}
        context = payload.get("context") if isinstance(payload.get("context"), dict) else {}
        return context

    def _generator_ui_posts(self, session: AgentSession) -> list[dict[str, Any]]:
        context = self._latest_message_context(session)
        generator = context.get("generator") if isinstance(context.get("generator"), dict) else {}
        raw_posts = generator.get("posts")
        if not isinstance(raw_posts, list):
            raw_posts = context.get("generatedPosts") or []
        posts: list[dict[str, Any]] = []
        for position, raw in enumerate(raw_posts[:20]):
            if not isinstance(raw, dict):
                continue
            platform = self._normalize_generator_platform(raw.get("platform"))
            if not platform:
                continue
            try:
                index = int(raw.get("index") or position + 1)
            except (TypeError, ValueError):
                index = position + 1
            try:
                image_count = int(raw.get("imageCount") or 0)
            except (TypeError, ValueError):
                image_count = 0
            posts.append({"index": max(1, index), "platform": platform, "hasImage": bool(raw.get("hasImage")), "imageCount": image_count})
        return posts

    def _latest_generated_post_rows(self, session: AgentSession) -> list[dict[str, Any]]:
        action = self.db.scalars(
            select(AgentAction)
            .where(
                AgentAction.session_id == session.id,
                AgentAction.user_id == self.user.id,
                AgentAction.tool_name.in_(["generate_social_posts", "revise_social_posts"]),
                AgentAction.status == "completed",
            )
            .order_by(AgentAction.id.desc())
        ).first()
        if action is None or not isinstance(action.result, dict):
            return []
        rows = action.result.get("results")
        return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []

    @staticmethod
    def _generator_post_indices(raw_indices: Any, *, zero_based: bool = False) -> list[int]:
        if raw_indices is None or raw_indices == "":
            return []
        if isinstance(raw_indices, (str, int, float)) or not isinstance(raw_indices, list):
            raw_indices = [raw_indices]
        indices: list[int] = []
        for raw in raw_indices:
            try:
                value = int(raw)
            except (TypeError, ValueError):
                continue
            index = value + 1 if zero_based else value
            if index > 0 and index not in indices:
                indices.append(index)
        return indices[:20]

    def _generator_remove_images_intent(self, session: AgentSession, text: str) -> dict[str, Any] | None:
        lower = str(text or "").lower()
        removal_words = ("remove", "delete", "clear", "drop", "strip", "take off", "get rid of")
        image_words = ("image", "images", "picture", "pictures", "photo", "photos", "media", "visual", "visuals", "artwork", "graphic")
        if not any(word in lower for word in removal_words) or not any(word in lower for word in image_words):
            return None

        platforms: list[str] = []
        for candidate in ("instagram", "facebook", "linkedin", "threads", "pinterest", "twitter"):
            if re.search(rf"\b{re.escape(candidate)}\b", lower):
                platforms.append(candidate)
        if re.search(r"(?<![\w/])x(?![\w/])", lower):
            platforms.append("twitter")
        platforms = list(dict.fromkeys(platforms))

        indices = self._generator_post_indices([
            match.group(1) for match in re.finditer(r"\bpost\s*#?(\d+)\b", lower)
        ])
        indices += self._generator_post_indices([
            match.group(1) for match in re.finditer(r"\b(\d+)(?:st|nd|rd|th)?\s+post\b", lower)
        ])
        indices = list(dict.fromkeys(indices))

        ui_posts = self._generator_ui_posts(session)
        context = self._latest_message_context(session)
        generator = context.get("generator") if isinstance(context.get("generator"), dict) else context
        if any(phrase in lower for phrase in ("this post", "current post", "this image", "the image on this post")) and not indices:
            focused = self._generator_post_indices([generator.get("focusedIndex")], zero_based=True)
            indices = focused or ([ui_posts[0]["index"]] if ui_posts else [1])

        remove_all = not platforms and not indices
        return {
            "remove_all": remove_all,
            "platforms": platforms,
            "post_indices": indices,
            "preserve_content": True,
        }

    def _tool_remove_generated_images(self, session: AgentSession, input: dict[str, Any]) -> dict[str, Any]:
        rows = self._latest_generated_post_rows(session)
        if not rows:
            raise HTTPException(status_code=422, detail="Generate a post first, then I can remove its images.")

        raw_platforms = input.get("platforms") or []
        if isinstance(raw_platforms, str):
            raw_platforms = [p.strip() for p in raw_platforms.split(",") if p.strip()]
        platforms = [self._normalize_generator_platform(p) for p in raw_platforms]
        platforms = list(dict.fromkeys(p for p in platforms if p))

        indices = self._generator_post_indices(input.get("post_indices") or input.get("post_index"))
        if not indices:
            indices = self._generator_post_indices(input.get("draft_indices") or input.get("draft_index"), zero_based=True)

        selected: list[tuple[int, dict[str, Any]]] = []
        for index, row in enumerate(rows, start=1):
            platform = self._normalize_generator_platform(row.get("platform"))
            if indices and index not in indices:
                continue
            if platforms and platform not in platforms:
                continue
            selected.append((index, row))
        if (indices or platforms) and not selected:
            raise HTTPException(status_code=422, detail="That post is not in the current generated preview.")

        removed_posts = [{
            "index": index,
            "platform": self._normalize_generator_platform(row.get("platform")),
            "text": row.get("text"),
            "hashtags": row.get("hashtags", []),
        } for index, row in selected]
        return {
            "images_removed": True,
            "image_removal": True,
            "remove_images": True,
            "preserve_content": True,
            "remove_all": not platforms and not indices,
            "platforms": list(dict.fromkeys(post["platform"] for post in removed_posts if post["platform"])),
            "post_indices": [post["index"] for post in removed_posts],
            "removed_count": len(selected),
            "include_images": False,
            "results": [{**row, "images": [], "images_removed": True} for _, row in selected],
            "removed_posts": removed_posts,
        }

    def _tool_edit_image_layers(self, session: AgentSession, input: dict[str, Any]) -> dict[str, Any]:
        instruction = str(input.get("instruction") or "").strip()
        if len(instruction) < 2 or len(instruction) > 400:
            raise HTTPException(status_code=422, detail="Describe the image change in 2 to 400 characters.")
        message = self.db.scalars(
            select(AgentMessage)
            .where(AgentMessage.session_id == session.id, AgentMessage.user_id == self.user.id, AgentMessage.role == "user")
            .order_by(AgentMessage.id.desc())
        ).first()
        payload = message.payload if message and isinstance(message.payload, dict) else {}
        context = payload.get("context") if isinstance(payload.get("context"), dict) else {}
        image_context = context.get("image") if isinstance(context.get("image"), dict) else {}
        raw_layers = image_context.get("layers")
        if not isinstance(raw_layers, list) or not raw_layers:
            raise HTTPException(status_code=422, detail="Open or generate an image before asking me to edit it.")
        layers = []
        for layer in raw_layers[:80]:
            if not isinstance(layer, dict) or not layer.get("id") or not layer.get("type"):
                continue
            layers.append({"id": str(layer["id"]), "type": str(layer["type"]), "text": str(layer.get("text") or "")[:500] or None})
        if not layers:
            raise HTTPException(status_code=422, detail="The active image has no editable layers.")
        business_context = business_profile_service.context_for_user(self.db, self.user.id)
        try:
            result = _run_async(interpret_image_edit(
                instruction,
                layers=layers,
                style=str(image_context.get("style") or "") or None,
                business_context=business_context,
            ))
        except ProviderError as exc:
            raise HTTPException(status_code=502, detail=f"The image edit provider failed: {exc}") from exc
        return {
            "instruction": instruction,
            "operations": result.get("operations", []),
            "explanation": result.get("explanation", ""),
            "needs_regeneration": bool(result.get("needs_regeneration", False)),
        }

    def _video_context_for_session(self, session: AgentSession) -> dict[str, Any]:
        message = self.db.scalars(
            select(AgentMessage)
            .where(AgentMessage.session_id == session.id, AgentMessage.user_id == self.user.id, AgentMessage.role == "user")
            .order_by(AgentMessage.id.desc())
        ).first()
        payload = message.payload if message and isinstance(message.payload, dict) else {}
        context = payload.get("context") if isinstance(payload.get("context"), dict) else {}
        video = context.get("video") if isinstance(context.get("video"), dict) else {}
        return video

    def _video_project_id(self, session: AgentSession, input: dict[str, Any]) -> int:
        value = input.get("project_id") or self._video_context_for_session(session).get("project_id")
        try:
            return int(value)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail="Create or open a video project first.") from exc

    def _tool_create_ai_video_project(self, session: AgentSession, input: dict[str, Any]) -> dict[str, Any]:
        from app.routes.video_ai import create_ai_project
        from app.schemas.video_ai import CreateAIProject

        try:
            body = CreateAIProject(**input)
        except Exception as exc:
            raise HTTPException(status_code=422, detail=f"The video brief is incomplete or unsupported: {exc}") from exc
        created = _run_async(create_ai_project(body, self.db, self.user))
        return {
            "project_id": created.project_id,
            "project": created.project,
            "scene_count": len(created.scenes),
            "summary": created.summary,
            "next_steps": created.next_steps,
        }

    def _tool_rewrite_video_script(self, session: AgentSession, input: dict[str, Any]) -> dict[str, Any]:
        from app.routes.video_ai import rewrite_script_section, save_script
        from app.schemas.video_ai import ScriptSave, ScriptSectionRewrite
        from app.services.video import projects as video_projects

        project_id = self._video_project_id(session, input)
        project = video_projects.get_project(self.db, user_id=self.user.id, project_id=project_id)
        video_context = self._video_context_for_session(session)
        script = input.get("script") or video_context.get("script") or project.script or {}
        section = str(input.get("section") or "").lower()
        allowed = {"title", "hook", "introduction", "ending", "cta", "point"}
        if section not in allowed:
            raise HTTPException(status_code=422, detail="Choose a script section to rewrite.")
        body = ScriptSectionRewrite(script=script, section=section, point_id=str(input.get("point_id") or ""))
        revised = _run_async(rewrite_script_section(body, self.db, self.user))
        saved = save_script(
            project_id,
            ScriptSave(script=revised.model_dump(mode="json"), expected_revision=project.revision),
            self.db,
            self.user,
        )
        return {"project_id": project_id, "section": section, "script": saved.model_dump(mode="json"), "revision": project.revision}

    def _tool_update_video_scene(self, session: AgentSession, input: dict[str, Any]) -> dict[str, Any]:
        from app.routes.video_ai import update_scene
        from app.schemas.video_ai import SceneUpdate

        project_id = self._video_project_id(session, input)
        try:
            scene_id = int(input.get("scene_id"))
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail="Choose a scene to update.") from exc
        allowed = {"title", "text", "visual_prompt", "duration_seconds", "transition", "overlay_text"}
        patch = {key: value for key, value in input.items() if key in allowed}
        if not patch:
            raise HTTPException(status_code=422, detail="Tell me what to change in the scene.")
        scene = update_scene(project_id, scene_id, SceneUpdate(**patch), self.db, self.user)
        return {"project_id": project_id, "scene": scene.model_dump(mode="json")}

    def _tool_generate_video_scene_visual(self, session: AgentSession, input: dict[str, Any]) -> dict[str, Any]:
        from app.routes.video_ai import generate_visual
        from app.schemas.video_ai import VisualRequest

        project_id = self._video_project_id(session, input)
        try:
            scene_id = int(input.get("scene_id"))
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail="Choose a scene for the visual.") from exc
        scene = _run_async(generate_visual(project_id, scene_id, VisualRequest(strategy=input.get("strategy"), prompt=input.get("prompt")), self.db, self.user))
        return {"project_id": project_id, "scene": scene.model_dump(mode="json")}

    def _tool_generate_video_scene_voice(self, session: AgentSession, input: dict[str, Any]) -> dict[str, Any]:
        from app.routes.video_ai import generate_scene_voice
        from app.schemas.video_ai import VoiceRequest

        project_id = self._video_project_id(session, input)
        try:
            scene_id = int(input.get("scene_id"))
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail="Choose a scene for narration.") from exc
        body = VoiceRequest(voice_id=input.get("voice_id"), style=input.get("style"))
        scene = _run_async(generate_scene_voice(project_id, scene_id, body, self.db, self.user))
        return {"project_id": project_id, "scene": scene.model_dump(mode="json"), "metered": True}

    def _tool_build_video_timeline(self, session: AgentSession, input: dict[str, Any]) -> dict[str, Any]:
        from app.routes.video_ai import build_project_timeline, build_subtitles
        from app.schemas.video_ai import BuildRequest, SubtitleRequest

        project_id = self._video_project_id(session, input)
        subtitles = build_subtitles(project_id, SubtitleRequest(), self.db, self.user)
        result = build_project_timeline(project_id, BuildRequest(), self.db, self.user)
        return {**result, "subtitles": subtitles}

    def _owned_plan(self, plan_id: int) -> ContentPlan:
        plan = self.db.get(ContentPlan, plan_id)
        if plan is None or plan.user_id != self.user.id:
            raise HTTPException(status_code=404, detail="Plan not found")
        return plan

    def _plan_posts(self, plan_id: int) -> list[Post]:
        return list(self.db.scalars(select(Post).where(Post.user_id == self.user.id, Post.plan_id == plan_id).order_by(Post.scheduled_time.asc(), Post.id.asc())).all())

    def _resolve_plan_post(self, input: dict[str, Any]) -> tuple[ContentPlan, Post]:
        post_id = input.get("post_id")
        plan_id = input.get("plan_id")
        if post_id is not None:
            post = self.db.get(Post, int(post_id))
            if post is None or post.user_id != self.user.id or post.plan_id is None:
                raise HTTPException(status_code=404, detail="Plan post not found")
            return self._owned_plan(int(post.plan_id)), post
        if plan_id is None:
            raise HTTPException(status_code=422, detail="plan_id or post_id is required")
        plan = self._owned_plan(int(plan_id))
        posts = self._plan_posts(plan.id)
        if not posts:
            raise HTTPException(status_code=404, detail="No posts found for this plan")
        idx = input.get("post_index")
        if idx is not None:
            i = int(idx)
            if i < 0 or i >= len(posts):
                raise HTTPException(status_code=404, detail="Post index out of range")
            return plan, posts[i]
        day = str(input.get("day") or input.get("date") or "").lower()
        if day:
            for p in posts:
                if p.scheduled_time and p.scheduled_time.strftime("%A").lower() == day:
                    return plan, p
                if p.scheduled_time and p.scheduled_time.date().isoformat() == day:
                    return plan, p
        topic_hint = str(input.get("topic") or input.get("topic_hint") or "").lower().strip()
        if topic_hint:
            for p in posts:
                if topic_hint in str(p.topic or "").lower() or topic_hint in str(p.content or "").lower()[:120]:
                    return plan, p
        raise HTTPException(status_code=422, detail="Could not identify the target post. Provide post_id or a clear day/topic.")

    def _post_snapshot(self, post: Post) -> dict[str, Any]:
        return {
            "id": post.id,
            "plan_id": post.plan_id,
            "platform": post.platform,
            "status": post.status,
            "approval_status": post.approval_status,
            "scheduled_time": post.scheduled_time.isoformat() if post.scheduled_time else None,
            "topic": post.topic,
            "content_type": post.content_type,
            "content": post.content,
            "hashtags": post.hashtags or [],
        }

    def _planner_setup(self, input: dict[str, Any]) -> PlannerSetup:
        settings = self.db.scalars(select(PlannerSettings).where(PlannerSettings.user_id == self.user.id)).first()
        platforms = input.get("platforms") or (settings.default_platforms if settings else []) or []
        if isinstance(platforms, str):
            platforms = [p.strip() for p in platforms.split(',') if p.strip()]
        if not platforms:
            raise HTTPException(status_code=422, detail="Select at least one platform or save planner defaults.")
        goals = input.get("goals") or (settings.default_goals if settings else []) or []
        content_mix = input.get("content_mix") or (settings.default_content_mix if settings else []) or []
        return PlannerSetup(
            name=input.get("name"),
            duration_days=int(input.get("duration_days") or (settings.default_duration_days if settings else 7)),
            frequency=str(input.get("frequency") or (settings.default_frequency if settings else "daily")),
            posts_per_week=int(input.get("posts_per_week") or (settings.default_posts_per_week if settings else 7)),
            platforms=[Platform(p) for p in platforms],
            goals=list(goals),
            content_mix=list(content_mix),
            user_prompt=input.get("user_prompt"),
            auto_mode=False,
        )

    def _build_plan_strategy(self, setup: PlannerSetup, source: str) -> ContentPlan:
        slots_dates = scheduling.plan_dates(duration_days=setup.duration_days, frequency=setup.frequency, posts_per_week=setup.posts_per_week, tzname=self.user.timezone)
        slots = [{"date": d.isoformat(), "weekday": d.strftime("%A")} for d in slots_dates]
        planner_ctx = signals.PlannerContext(db=self.db, user_id=self.user.id, platforms=[p.value for p in setup.platforms], goals=setup.goals, content_mix=setup.content_mix, duration_days=setup.duration_days, user_prompt=setup.user_prompt)
        gathered = _run_async(signals.gather_signals(planner_ctx))
        context, guidance = signals.assemble_context(gathered)
        result = _run_async(strategy.generate_strategy(slots=slots, goals=setup.goals, content_mix=setup.content_mix, platforms=[p.value for p in setup.platforms], user_prompt=setup.user_prompt, business_context=context, extra_guidance=guidance))
        plan = ContentPlan(user_id=self.user.id, name=setup.name or f"{setup.duration_days}-Day Content Plan", source=source, duration_days=setup.duration_days, frequency=setup.frequency, posts_per_week=setup.posts_per_week, platforms=[p.value for p in setup.platforms], goals=setup.goals, content_mix=setup.content_mix, user_prompt=setup.user_prompt, timezone=getattr(self.user, "timezone", "UTC") or "UTC", auto_mode=False, theme=result.get("theme"), summary=result.get("summary"), topics=result.get("topics", []), status="strategy")
        self.db.add(plan); self.db.commit(); self.db.refresh(plan)
        return plan

    def _tool_create_content_plan(self, session: AgentSession, input: dict[str, Any]) -> dict[str, Any]:
        setup = self._planner_setup(input)
        plan = self._build_plan_strategy(setup, source=str(input.get("source") or "agent"))
        return {"plan_id": plan.id, "status": plan.status, "name": plan.name, "total_topics": len(plan.topics or []), "platforms": plan.platforms, "duration_days": plan.duration_days, "theme": plan.theme, "summary": plan.summary}

    def _owned_autopilot(self, automation_id: int) -> AutopilotAutomation:
        return autopilot_service.owned_automation(self.db, automation_id, self.user)

    def _tool_create_autopilot_rule(self, session: AgentSession, input: dict[str, Any]) -> dict[str, Any]:
        setup = self._planner_setup(input)
        plan = self._build_plan_strategy(setup, source="autopilot")
        automation = autopilot_service.create_draft_from_plan(self.db, self.user, plan, str(input.get("user_prompt") or input.get("instructions") or ""))
        return {"automation_id": automation.id, "plan_id": plan.id, "status": automation.status, "name": automation.name, "platforms": automation.platforms, "posts_per_week": automation.posts_per_week, "duration_days": automation.duration_days, "timezone": automation.timezone, "theme": plan.theme, "summary": plan.summary, "content_mix": automation.content_mix, "auto_publish": False}

    def _tool_update_autopilot_rule(self, session: AgentSession, input: dict[str, Any]) -> dict[str, Any]:
        automation = self._owned_autopilot(int(input.get("automation_id")))
        changes = input.get("changes") if isinstance(input.get("changes"), dict) else {k: v for k, v in input.items() if k != "automation_id"}
        if changes.get("auto_publish") is True:
            raise HTTPException(status_code=422, detail="Enabling auto-publishing requires the explicit activation confirmation.")
        row = autopilot_service.update_automation(self.db, automation, changes)
        return {"automation_id": row.id, "status": row.status, "platforms": row.platforms, "posts_per_week": row.posts_per_week, "duration_days": row.duration_days, "auto_publish": row.auto_publish, "strategy_refresh_required": bool({"instructions", "platforms", "goals", "content_mix", "posts_per_week", "duration_days"}.intersection(changes))}

    def _preview_activate_autopilot(self, session: AgentSession, input: dict[str, Any]) -> dict[str, Any]:
        automation = self._owned_autopilot(int(input.get("automation_id")))
        auto_publish = bool(input.get("auto_publish", automation.auto_publish))
        plan = self.db.get(ContentPlan, automation.preview_plan_id) if automation.preview_plan_id else None
        config = {"platforms": automation.platforms, "posts_per_week": automation.posts_per_week, "duration_days": automation.duration_days, "goals": automation.goals, "content_mix": automation.content_mix, "timezone": automation.timezone, "auto_publish": auto_publish}
        warnings = (["Auto-publishing is enabled. Generated content will be scheduled and published using connected account permissions."] if auto_publish else ["Generated posts will wait for your review and approval before scheduling."])
        if plan:
            warnings.append(f"Strategy: {plan.theme or 'Content plan'} — {plan.summary or 'Topics prepared from your business context.'}")
        else:
            warnings.append("Xelobot will build the strategy from these latest rules during the first execution.")
        warnings.append(f"Goals: {', '.join(automation.goals) or 'Use the saved business goals'}; content themes: {', '.join(automation.content_mix) or 'Recommended from your business profile'}; timezone: {automation.timezone}.")
        return {"action": "activate_autopilot", "summary": f"Activate Autopilot #{automation.id}: {', '.join(automation.platforms)}, {automation.posts_per_week} posts per week, {automation.duration_days}-day cycles. Auto-publishing {'ON' if auto_publish else 'OFF'}.", "target": {"automation_id": automation.id, "status": automation.status}, "warnings": warnings, "configuration": config, "requires_confirmation": True}

    def _tool_activate_autopilot(self, session: AgentSession, input: dict[str, Any]) -> dict[str, Any]:
        automation = autopilot_service.activate(self.db, self._owned_autopilot(int(input.get("automation_id"))), auto_publish=input.get("auto_publish"))
        return {"automation_id": automation.id, "status": automation.status, "auto_publish": automation.auto_publish, "next_run_at": automation.next_run_at.isoformat() if automation.next_run_at else None}

    def _tool_pause_autopilot(self, session: AgentSession, input: dict[str, Any]) -> dict[str, Any]:
        automation = autopilot_service.pause(self.db, self._owned_autopilot(int(input.get("automation_id"))))
        return {"automation_id": automation.id, "status": automation.status}

    def _tool_resume_autopilot(self, session: AgentSession, input: dict[str, Any]) -> dict[str, Any]:
        automation = autopilot_service.resume(self.db, self._owned_autopilot(int(input.get("automation_id"))))
        return {"automation_id": automation.id, "status": automation.status, "next_run_at": automation.next_run_at.isoformat() if automation.next_run_at else None}

    def _tool_stop_autopilot(self, session: AgentSession, input: dict[str, Any]) -> dict[str, Any]:
        automation = autopilot_service.stop(self.db, self._owned_autopilot(int(input.get("automation_id"))))
        return {"automation_id": automation.id, "status": automation.status}

    def _preview_generate_content_plan(self, session: AgentSession, input: dict[str, Any]) -> dict[str, Any]:
        plan = self._owned_plan(int(input.get("plan_id")))
        with_images = bool(input.get("with_images", False))
        return {"action": "generate_content_plan", "summary": f"Generate posts for plan #{plan.id} ({plan.name})", "target": {"type": "content_plan", "id": plan.id, "status": plan.status, "topics": len(plan.topics or []), "platforms": plan.platforms}, "warnings": ["Generation uses real AI/content services and creates plan posts. This may take time."], "requires_confirmation": True, "with_images": with_images}

    def _tool_generate_content_plan(self, session: AgentSession, input: dict[str, Any]) -> dict[str, Any]:
        plan = self._owned_plan(int(input.get("plan_id")))
        if not plan.topics:
            raise HTTPException(status_code=422, detail="Plan has no topics to generate")
        if plan.status == "generating":
            return {"plan_id": plan.id, "status": plan.status, "idempotent": True, "message": "Plan generation already in progress."}
        plan.status = "generating"; plan.generated_posts = 0; plan.error = None; self.db.commit(); self.db.refresh(plan)
        _run_async(run_generation(plan.id, with_images=bool(input.get("with_images", False))))
        self.db.refresh(plan)
        return {"plan_id": plan.id, "status": plan.status, "generated_posts": plan.generated_posts, "total_posts": plan.total_posts, "error": plan.error}

    def _preview_approve_content_plan(self, session: AgentSession, input: dict[str, Any]) -> dict[str, Any]:
        plan = self._owned_plan(int(input.get("plan_id")))
        post_ids = input.get("post_ids") or []
        pending = self.db.scalars(select(Post).where(Post.plan_id == plan.id, Post.approval_status == "pending")).all()
        selected = [p for p in pending if not post_ids or p.id in set(post_ids)]
        return {"action": "approve_content_plan", "summary": f"Approve and schedule {len(selected)} pending post(s) for plan #{plan.id}", "target": {"type": "content_plan", "id": plan.id, "status": plan.status}, "warnings": ["Approving schedules real posts for publication at their scheduled times."], "requires_confirmation": True, "post_ids": [p.id for p in selected]}

    def _tool_approve_content_plan(self, session: AgentSession, input: dict[str, Any]) -> dict[str, Any]:
        plan = self._owned_plan(int(input.get("plan_id")))
        post_ids = input.get("post_ids") or []
        query = select(Post).where(Post.plan_id == plan.id, Post.approval_status == "pending")
        if post_ids:
            query = query.where(Post.id.in_(list(post_ids)))
        pending = self.db.scalars(query.order_by(Post.scheduled_time.asc(), Post.id.asc())).all()
        now = utcnow()
        approved_ids: list[int] = []
        failed: list[dict[str, Any]] = []
        for post in pending:
            try:
                sched = post.scheduled_time
                if sched is None or sched <= now:
                    sched = now + timedelta(hours=1)
                sched = to_naive_utc(sched)
                if sched <= utcnow():
                    sched = utcnow() + timedelta(minutes=5)
                post.scheduled_time = sched
                post.status = PostStatus.scheduled.value
                post.approval_status = "approved"
                post.error = None
                self.db.flush()
                approved_ids.append(post.id)
            except Exception as exc:
                self.db.rollback()
                plan = self._owned_plan(int(input.get("plan_id")))
                failed.append({"post_id": post.id, "error": str(exc)})
                post = self.db.get(Post, post.id)
                if post and post.user_id == self.user.id:
                    post.error = str(exc)
                    self.db.commit()
        plan = self._owned_plan(int(input.get("plan_id")))
        remaining_pending = self.db.scalars(select(Post.id).where(Post.plan_id == plan.id, Post.approval_status == "pending")).first()
        has_scheduled = self.db.scalars(select(Post.id).where(Post.plan_id == plan.id, Post.status == PostStatus.scheduled.value)).first() is not None
        if remaining_pending is None and has_scheduled and not failed and plan.status in {"ready", "scheduled"}:
            plan.status = "scheduled"
        elif remaining_pending is not None and plan.status == "scheduled":
            plan.status = "ready"
        self.db.commit(); self.db.refresh(plan)
        return {"plan_id": plan.id, "status": plan.status, "approved_count": len(approved_ids), "approved_post_ids": approved_ids, "failed": failed, "remaining_pending": remaining_pending is not None}

    def _tool_update_plan_post(self, session: AgentSession, input: dict[str, Any]) -> dict[str, Any]:
        plan, post = self._resolve_plan_post(input)
        if post.status == PostStatus.published.value:
            raise HTTPException(status_code=409, detail="Published posts cannot be edited")
        before = self._post_snapshot(post)
        changed: list[str] = []
        if "content" in input and input["content"] is not None:
            post.content = str(input["content"]).strip()
            changed.append("content")
        if "hashtags" in input and input["hashtags"] is not None:
            hs = input["hashtags"]
            if isinstance(hs, str):
                hs = [h.strip().lstrip('#') for h in re.split(r"[\s,]+", hs) if h.strip()]
            post.hashtags = [str(h).lstrip('#') for h in hs][:30]
            changed.append("hashtags")
        if "topic" in input and input["topic"] is not None:
            post.topic = str(input["topic"]).strip()[:300]
            changed.append("topic")
        if "content_type" in input and input["content_type"] is not None:
            post.content_type = str(input["content_type"]).strip()[:40]
            changed.append("content_type")
        if "scheduled_time" in input and input["scheduled_time"] is not None:
            sched = to_naive_utc(input["scheduled_time"])
            if sched <= utcnow():
                raise HTTPException(status_code=422, detail="scheduled_time must be in the future")
            post.scheduled_time = sched
            if post.approval_status == "approved" or post.status == PostStatus.scheduled.value:
                post.status = PostStatus.scheduled.value
                post.approval_status = "approved"
            changed.append("scheduled_time")
        if "platform" in input and input["platform"] is not None:
            requested = str(input["platform"]).lower().strip()
            requested = "twitter" if requested in {"x","twitter"} else requested
            allowed = {str(p).lower() for p in (plan.platforms or [])}
            if allowed and requested not in allowed:
                raise HTTPException(status_code=422, detail=f"Platform {requested} is not in this plan's platforms")
            post.platform = Platform(requested).value
            changed.append("platform")
        if not changed:
            raise HTTPException(status_code=422, detail="No supported post changes requested")
        self.db.commit(); self.db.refresh(post); self.db.refresh(plan)
        return {"plan_id": plan.id, "post_id": post.id, "changed": changed, "before": before, "after": self._post_snapshot(post)}

    def _tool_regenerate_plan_post(self, session: AgentSession, input: dict[str, Any]) -> dict[str, Any]:
        plan, post = self._resolve_plan_post(input)
        if post.status == PostStatus.published.value:
            raise HTTPException(status_code=409, detail="Published posts cannot be regenerated")
        before = self._post_snapshot(post)
        updated = _run_async(regenerate_post(self.db, post))
        self.db.refresh(updated); self.db.refresh(plan)
        return {"plan_id": plan.id, "post_id": updated.id, "before": before, "after": self._post_snapshot(updated), "changed": ["content", "hashtags"]}

    def _preview_delete_plan_post(self, session: AgentSession, input: dict[str, Any]) -> dict[str, Any]:
        plan, post = self._resolve_plan_post(input)
        return {"action": "delete_plan_post", "summary": f"Delete post #{post.id} from plan #{plan.id}", "target": {"type": "plan_post", "plan_id": plan.id, "post_id": post.id, "platform": post.platform, "status": post.status}, "content_preview": (post.content or "")[:280], "warnings": ["This permanently removes the plan post. Published posts should not be deleted through planner edits."], "requires_confirmation": True}

    def _tool_delete_plan_post(self, session: AgentSession, input: dict[str, Any]) -> dict[str, Any]:
        plan, post = self._resolve_plan_post(input)
        if post.status == PostStatus.published.value:
            raise HTTPException(status_code=409, detail="Published posts cannot be deleted by agent")
        snap = self._post_snapshot(post)
        self.db.delete(post)
        plan.total_posts = max(0, int(plan.total_posts or 0) - 1)
        plan.generated_posts = max(0, int(plan.generated_posts or 0) - 1)
        remaining_pending = self.db.scalars(select(Post.id).where(Post.plan_id == plan.id, Post.approval_status == "pending")).first()
        has_scheduled = self.db.scalars(select(Post.id).where(Post.plan_id == plan.id, Post.status == PostStatus.scheduled.value)).first() is not None
        if remaining_pending is None and has_scheduled and plan.status in {"ready"}:
            plan.status = "scheduled"
        self.db.commit(); self.db.refresh(plan)
        return {"plan_id": plan.id, "deleted_post_id": snap["id"], "deleted": True, "before": snap, "plan_status": plan.status}

    def _tool_add_plan_post(self, session: AgentSession, input: dict[str, Any]) -> dict[str, Any]:
        plan = self._owned_plan(int(input.get("plan_id")))
        platform = str(input.get("platform") or (plan.platforms[0] if plan.platforms else "linkedin")).lower().strip()
        platform = "twitter" if platform in {"x","twitter"} else platform
        allowed = {str(p).lower() for p in (plan.platforms or [])}
        if allowed and platform not in allowed:
            raise HTTPException(status_code=422, detail=f"Platform {platform} is not in this plan's platforms")
        topic = str(input.get("topic") or input.get("content") or "New planned post").strip()[:300]
        content = str(input.get("content") or topic).strip()
        content_type = str(input.get("content_type") or "Educational").strip()[:40]
        sched_raw = input.get("scheduled_time")
        if sched_raw:
            scheduled_time = to_naive_utc(sched_raw)
        else:
            existing = self._plan_posts(plan.id)
            base = existing[-1].scheduled_time if existing and existing[-1].scheduled_time else utcnow() + timedelta(days=1)
            scheduled_time = base + timedelta(days=1)
        if scheduled_time <= utcnow():
            scheduled_time = utcnow() + timedelta(hours=1)
        post = Post(user_id=self.user.id, plan_id=plan.id, platform=Platform(platform).value, content=content, hashtags=input.get("hashtags") or [], status=PostStatus.draft.value, approval_status="pending", content_type=content_type, topic=topic, scheduled_time=scheduled_time)
        self.db.add(post)
        plan.total_posts = int(plan.total_posts or 0) + 1
        plan.generated_posts = int(plan.generated_posts or 0) + 1
        if plan.status == "scheduled":
            plan.status = "ready"
        self.db.commit(); self.db.refresh(post); self.db.refresh(plan)
        return {"plan_id": plan.id, "post": self._post_snapshot(post), "created": True}

    def _preview_publish_post(self, session: AgentSession, input: dict[str, Any]) -> dict[str, Any]:
        post = self._owned_post(int(input.get("post_id")))
        return {"action": "publish_post", "summary": f"Publish post #{post.id} to {post.platform}", "target": {"type": "post", "id": post.id, "platform": post.platform, "status": post.status}, "content_preview": (post.content or "")[:280], "scheduled_time": post.scheduled_time.isoformat() if post.scheduled_time else None, "warnings": ["Publishing is irreversible from the agent flow and will call the real publisher integration."], "requires_confirmation": True}

    def _tool_publish_post(self, session: AgentSession, input: dict[str, Any]) -> dict[str, Any]:
        post = self._owned_post(int(input.get("post_id")))
        if post.status == PostStatus.published.value:
            return {"post_id": post.id, "status": post.status, "idempotent": True, "message": "Post already published."}
        result = _run_async(publish_post(self.db, post))
        return {"post_id": result.id, "status": result.status, "external_id": result.external_id, "error": result.error}

    def _preview_schedule_post(self, session: AgentSession, input: dict[str, Any]) -> dict[str, Any]:
        post = self._owned_post(int(input.get("post_id")))
        dt = self._parse_datetime(input.get("scheduled_time"), require_timezone=True)
        return {"action": "schedule_post", "summary": f"Schedule post #{post.id} on {post.platform}", "target": {"type": "post", "id": post.id, "platform": post.platform, "status": post.status}, "content_preview": (post.content or "")[:280], "requested_scheduled_time": dt.isoformat(), "warnings": ["Scheduling updates the real post schedule and may result in publication at the scheduled time."], "requires_confirmation": True}

    def _tool_schedule_post(self, session: AgentSession, input: dict[str, Any]) -> dict[str, Any]:
        post = self._owned_post(int(input.get("post_id")))
        requested = self._parse_datetime(input.get("scheduled_time"), require_timezone=True)
        dt = to_naive_utc(requested)
        if dt <= utcnow():
            raise HTTPException(status_code=422, detail="scheduled_time must be in the future")
        post.scheduled_time = dt
        post.status = PostStatus.scheduled.value
        self.db.commit(); self.db.refresh(post)
        return {"post_id": post.id, "status": post.status, "scheduled_time": post.scheduled_time.isoformat() if post.scheduled_time else None, "requested_scheduled_time": requested.isoformat()}

    def _preview_delete_post(self, session: AgentSession, input: dict[str, Any]) -> dict[str, Any]:
        post = self._owned_post(int(input.get("post_id")))
        return {"action": "delete_post", "summary": f"Delete post #{post.id} ({post.platform})", "target": {"type": "post", "id": post.id, "platform": post.platform, "status": post.status}, "content_preview": (post.content or "")[:280], "warnings": ["Delete is irreversible."], "requires_confirmation": True}

    def _tool_delete_post(self, session: AgentSession, input: dict[str, Any]) -> dict[str, Any]:
        post = self._owned_post(int(input.get("post_id")))
        pid = post.id
        self.db.delete(post); self.db.commit()
        return {"post_id": pid, "deleted": True}

    def _preview_disconnect_account(self, session: AgentSession, input: dict[str, Any]) -> dict[str, Any]:
        account = self._owned_account(str(input.get("platform")))
        return {"action": "disconnect_account", "summary": f"Disconnect {account.platform} account", "target": {"type": "social_account", "id": account.id, "platform": account.platform, "username": account.username, "status": account.status}, "warnings": ["Disconnecting removes stored account access for this user."], "requires_confirmation": True}

    def _tool_disconnect_account(self, session: AgentSession, input: dict[str, Any]) -> dict[str, Any]:
        account = self._owned_account(str(input.get("platform")))
        platform = Platform(account.platform)
        social_service.disconnect(self.db, self.user, platform)
        return {"platform": platform.value, "disconnected": True}

    def _preview_unavailable_sensitive(self, session: AgentSession, input: dict[str, Any]) -> dict[str, Any]:
        return {"action": input.get("action") or "sensitive_action", "summary": "Blocked sensitive advertising action", "target": {"type": "ads"}, "input": _summary(input), "warnings": ["No real ad spend/launch integration is configured. Execution is blocked to prevent fake or unsafe behavior."], "executable": False, "requires_confirmation": True}

    def _tool_unavailable_sensitive(self, session: AgentSession, input: dict[str, Any]) -> dict[str, Any]:
        raise HTTPException(status_code=409, detail="This sensitive action is not executable: no real integration is configured.")

    def create_session(self, *, title: str | None, module: str | None, context: dict[str, Any]) -> AgentSession:
        require_agent_module(module, self.user.id)
        ctx = build_agent_context(self.db, self.user, module=module)
        session = AgentSession(user_id=self.user.id, title=(title or "New agent session").strip()[:200], module=module, status="active", context_summary={"module": module, "connected_accounts": len(ctx.get("connected_accounts", [])), "recent_posts": len(ctx.get("recent_posts", [])), "recent_plans": len(ctx.get("recent_plans", [])), "request_context": _summary(context)})
        self.db.add(session); self.db.commit(); self.db.refresh(session)
        log_audit(self.db, user_id=self.user.id, session_id=session.id, action_id=None, event_type="session.created", tool_name=None, status="ok", input_summary={"module": module, "title": session.title}, output_summary={"session_id": session.id})
        return session

    def get_session_detail(self, session_id: int) -> tuple[AgentSession, list[AgentMessage], list[AgentAction]]:
        session = self._session(session_id)
        messages = self.db.scalars(select(AgentMessage).where(AgentMessage.session_id == session.id, AgentMessage.user_id == self.user.id).order_by(AgentMessage.created_at.asc(), AgentMessage.id.asc())).all()
        actions = self.list_actions(session_id)
        return session, list(messages), actions

    def list_actions(self, session_id: int, status: str | None = None) -> list[AgentAction]:
        session = self._session(session_id)
        stmt = select(AgentAction).where(AgentAction.session_id == session.id, AgentAction.user_id == self.user.id)
        if status:
            stmt = stmt.where(AgentAction.status == status)
        actions = list(self.db.scalars(stmt.order_by(AgentAction.created_at.asc(), AgentAction.id.asc())).all())
        changed = False
        now = utcnow()
        for a in actions:
            if a.status == "pending_confirmation" and a.expires_at and a.expires_at <= now:
                a.status = "expired"; a.completed_at = now; a.error = a.error or "Confirmation expired"; changed = True
                log_audit(self.db, user_id=self.user.id, session_id=session.id, action_id=a.id, event_type="action.expired", tool_name=a.tool_name, status="ok", output_summary={"status": "expired"})
        if changed:
            self.db.commit()
            for a in actions:
                self.db.refresh(a)
        return actions

    def _add_message(self, session: AgentSession, *, role: str, kind: str, content: str, payload: dict[str, Any] | None = None) -> AgentMessage:
        msg = AgentMessage(session_id=session.id, user_id=self.user.id, role=role, kind=kind, content=content, payload=_summary(payload or {}))
        session.last_message_at = utcnow()
        self.db.add(msg); self.db.commit(); self.db.refresh(msg); self.db.refresh(session)
        return msg

    def _find_idempotent(self, session: AgentSession, idempotency_key: str | None) -> AgentAction | None:
        if not idempotency_key:
            return None
        return self.db.scalars(select(AgentAction).where(AgentAction.session_id == session.id, AgentAction.user_id == self.user.id, AgentAction.idempotency_key == idempotency_key).order_by(AgentAction.created_at.desc())).first()

    def _create_action(self, session: AgentSession, *, message_id: int | None, tool_name: str, status: str, requires_confirmation: bool, input: dict[str, Any], preview: dict[str, Any] | None = None, confirmation_token: str | None = None, idempotency_key: str | None = None, error: str | None = None, expires_at: datetime | None = None) -> AgentAction:
        if idempotency_key:
            existing = self._find_idempotent(session, idempotency_key)
            if existing:
                return existing
        action = AgentAction(session_id=session.id, message_id=message_id, user_id=self.user.id, tool_name=tool_name, status=status, requires_confirmation=requires_confirmation, confirmation_token=confirmation_token, idempotency_key=idempotency_key, input=_summary(input), preview=_summary(preview or {}), result={}, error=error[:4000] if error else None, expires_at=expires_at)
        self.db.add(action)
        try:
            self.db.commit()
        except IntegrityError:
            self.db.rollback()
            if idempotency_key:
                existing = self._find_idempotent(session, idempotency_key)
                if existing:
                    return existing
            raise
        self.db.refresh(action)
        log_audit(self.db, user_id=self.user.id, session_id=session.id, action_id=action.id, event_type="action.created", tool_name=tool_name, status=status, input_summary=action.input, output_summary={"requires_confirmation": requires_confirmation})
        return action

    def _transition(self, action: AgentAction, *, status: str, error: str | None = None, result: dict[str, Any] | None = None, event_type: str) -> AgentAction:
        action.status = status
        now = utcnow()
        if status == "executing":
            action.executed_at = now
        if status in {"completed", "failed", "cancelled", "expired", "blocked"}:
            action.completed_at = now
        if status == "cancelled":
            action.cancelled_at = now
        if error is not None:
            action.error = error[:4000]
        if result is not None:
            action.result = _summary(result)
        self.db.commit(); self.db.refresh(action)
        log_audit(self.db, user_id=self.user.id, session_id=action.session_id, action_id=action.id, event_type=event_type, tool_name=action.tool_name, status="error" if status in {"failed", "blocked"} else "ok", input_summary=action.input, output_summary=action.result, error=action.error)
        return action

    def _ensure_not_expired(self, action: AgentAction) -> AgentAction:
        if action.status == "pending_confirmation" and action.expires_at and action.expires_at <= utcnow():
            return self._transition(action, status="expired", error="Confirmation expired", event_type="action.expired")
        return action

    def _execute_action(self, session: AgentSession, action: AgentAction) -> AgentAction:
        action = self._ensure_not_expired(action)
        if action.status == "completed":
            return action
        if action.status in {"expired", "cancelled"}:
            return action
        if action.requires_confirmation and action.status not in {"confirmed", "executing"}:
            return self._transition(action, status="failed", error="Confirmation required before execution", event_type="action.blocked")
        tool = self.tools.get(action.tool_name)
        if tool is None:
            return self._transition(action, status="failed", error=f"Unknown tool: {action.tool_name}", event_type="action.failed")
        try:
            require_agent_tool(action.tool_name, self.user.id)
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, str) else str(exc.detail)
            return self._transition(action, status="failed", error=detail, event_type="action.failed")
        except FeatureDisabled as exc:
            return self._transition(
                action,
                status="blocked",
                error=f"The {exc.feature} feature is not enabled for this account.",
                event_type="action.blocked",
            )
        if action.status != "executing":
            self._transition(action, status="executing", event_type="action.executing")
        operation = TOOL_OPERATIONS.get(action.tool_name)
        reservation = None
        try:
            if operation:
                reservation = billing_service.reserve(
                    self.db,
                    self.user,
                    operation,
                    idempotency_key=f"agent:{action.id}",
                    meta={"tool": action.tool_name, "action_id": action.id},
                )
            result = tool.handler(session, action.input)
            if reservation:
                billing_service.commit(self.db, reservation)
            return self._transition(action, status="completed", result=result, error=None, event_type="action.completed")
        except BillingLimitExceeded as exc:
            if reservation:
                billing_service.refund(self.db, reservation, str(exc))
            return self._transition(action, status="blocked", error=str(exc), event_type="action.blocked")
        except HTTPException as exc:
            if reservation:
                billing_service.refund(self.db, reservation, str(exc.detail))
            detail = exc.detail if isinstance(exc.detail, str) else json.dumps(exc.detail, default=str)
            return self._transition(action, status="failed", error=detail, event_type="action.failed")
        except Exception as exc:  # noqa: BLE001
            if reservation:
                billing_service.refund(self.db, reservation, f"{type(exc).__name__}: {exc}")
            return self._transition(action, status="failed", error=str(exc), event_type="action.failed")

    def _propose_sensitive(self, session: AgentSession, tool_name: str, tool_input: dict[str, Any], user_message_id: int, idempotency_key: str | None) -> AgentResponse:
        require_agent_tool(tool_name, self.user.id)
        existing = self._find_idempotent(session, idempotency_key)
        if existing:
            existing = self._ensure_not_expired(existing)
            msg = self.db.get(AgentMessage, existing.message_id) if existing.message_id else self._add_message(session, role="assistant", kind="preview", content="Replayed pending action.", payload={"replay": True})
            kind = "preview" if existing.status == "pending_confirmation" else ("error" if existing.status in {"failed", "expired", "blocked", "cancelled"} else "execute")
            return AgentResponse(kind=kind, session=session, message=msg, action=existing, messages=[msg], suggested_prompts=[], context={"replay": True})
        tool = self.tools[tool_name]
        try:
            preview = tool.preview_builder(session, tool_input) if tool.preview_builder else {"input": _summary(tool_input)}
            action = self._create_action(session, message_id=user_message_id, tool_name=tool_name, status="pending_confirmation", requires_confirmation=True, input=tool_input, preview=preview, confirmation_token=_token(), idempotency_key=idempotency_key, expires_at=utcnow() + CONFIRMATION_TTL)
            content = "I prepared this action. Review the preview and confirm explicitly before I execute it."
            kind = "preview"
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, str) else str(exc.detail)
            action = self._create_action(session, message_id=user_message_id, tool_name=tool_name, status="failed", requires_confirmation=True, input=tool_input, preview={"error": detail}, idempotency_key=idempotency_key, error=detail)
            content = f"I cannot prepare that action yet: {detail}"
            kind = "error"
        msg = self._add_message(session, role="assistant", kind=kind, content=content, payload={"action_id": action.id, "preview": action.preview, "status": action.status})
        if action.message_id != msg.id:
            action.message_id = msg.id
            self.db.commit(); self.db.refresh(action)
        return AgentResponse(kind=kind, session=session, message=msg, action=action, messages=[msg], suggested_prompts=["Confirm action", "Cancel action"], context={"requires_confirmation": action.requires_confirmation})

    def _planned_response(self, session: AgentSession, text: str, user_message_id: int, idempotency_key: str | None) -> AgentResponse:
        lower = text.lower().strip()
        suggested = ["Create a 7-day content plan for LinkedIn", "Generate my latest content plan", "Approve plan posts", "Show my connected accounts"]
        if any(k in lower for k in ["connected account", "accounts", "platforms connected"]):
            return self._execute_safe_tool(session, "get_context", {"intent": "list_accounts"}, user_message_id, idempotency_key)

        post_id_match = re.search(r"\bpost\s*#?(\d+)\b", lower)
        post_id = int(post_id_match.group(1)) if post_id_match else None
        if "disconnect" in lower:
            m = re.search(r"\b(instagram|facebook|x|twitter|linkedin|pinterest|threads|youtube)\b", lower)
            if m:
                platform = "x" if m.group(1) == "twitter" else m.group(1)
                return self._propose_sensitive(session, "disconnect_account", {"platform": platform, "action": "disconnect_account"}, user_message_id, idempotency_key)
            msg = self._add_message(session, role="assistant", kind="ask", content="Which connected account/platform should I disconnect? I'll prepare a confirmation preview before taking action.", payload={"requires_confirmation": True})
            return AgentResponse(kind="ask", session=session, message=msg, messages=[msg], suggested_prompts=["Disconnect instagram"], context={"requires_confirmation": True})
        if "delete" in lower and post_id:
            return self._propose_sensitive(session, "delete_post", {"post_id": post_id, "action": "delete_post"}, user_message_id, idempotency_key)
        if "publish" in lower and post_id:
            return self._propose_sensitive(session, "publish_post", {"post_id": post_id, "action": "publish_post"}, user_message_id, idempotency_key)
        if "schedule" in lower and post_id:
            dt_match = re.search(r"\b(\d{4}-\d{2}-\d{2}[ t]\d{2}:\d{2}(?::\d{2})?(?:z|[+-]\d{2}:?\d{2})?)\b", lower)
            if dt_match:
                return self._propose_sensitive(session, "schedule_post", {"post_id": post_id, "scheduled_time": dt_match.group(1), "action": "schedule_post"}, user_message_id, idempotency_key)
            msg = self._add_message(session, role="assistant", kind="ask", content=f"Please provide the exact date/time to schedule post #{post_id} (ISO format preferred). I'll show a preview and require confirmation before scheduling.", payload={"requires_confirmation": True, "post_id": post_id})
            return AgentResponse(kind="ask", session=session, message=msg, messages=[msg], suggested_prompts=[f"Schedule post {post_id} at 2026-12-10T09:00:00Z"], context={"requires_confirmation": True})
        if session.module == "generator":
            removal = self._generator_remove_images_intent(session, text)
            if removal is not None:
                return self._execute_safe_tool(session, "remove_generated_images", removal, user_message_id, idempotency_key)
            if self._llm_available():
                return self._planned_response_generator(session, text, user_message_id, idempotency_key)
            msg = self._add_message(session, role="assistant", kind="error", content="The AI provider is not configured, so I can't generate or edit a post right now. Configure an AI provider, then try again.", payload={"module": "generator", "provider_available": False})
            return AgentResponse(kind="error", session=session, message=msg, messages=[msg], context={"module": "generator"})
        if session.module == "image":
            if self._llm_available():
                return self._planned_response_image(session, text, user_message_id, idempotency_key)
            msg = self._add_message(session, role="assistant", kind="error", content="The AI provider is not configured, so I can't edit this image right now. Configure an AI provider, then try again.", payload={"module": "image", "provider_available": False})
            return AgentResponse(kind="error", session=session, message=msg, messages=[msg], context={"module": "image"})
        if session.module == "video":
            if self._llm_available():
                return self._planned_response_video(session, text, user_message_id, idempotency_key)
            msg = self._add_message(session, role="assistant", kind="error", content="The AI provider is not configured, so I can't create or edit a video right now. Configure an AI provider, then try again.", payload={"module": "video", "provider_available": False})
            return AgentResponse(kind="error", session=session, message=msg, messages=[msg], context={"module": "video"})
        # Keep clear commands deterministic, then let the planner agent handle
        # every other message in a planner session. Requiring words such as
        # "plan" or "calendar" here made natural follow-ups like "move the
        # second post to Monday" fall through to the generic agent response.
        if session.module in {"planner", "autopilot"}:
            rule_resp = self._planned_response_rules(session, text, user_message_id, idempotency_key, lower, suggested)
            if rule_resp is not None:
                if session.module in {"planner", "autopilot"} and rule_resp.kind == "ask" and self._llm_available():
                    try:
                        return self._planned_response_llm(session, text, user_message_id, idempotency_key)
                    except Exception as exc:
                        logger.warning("Planner LLM fallback to rules: %s", exc)
                return rule_resp
            if session.module in {"planner", "autopilot"} and self._llm_available():
                try:
                    return self._planned_response_llm(session, text, user_message_id, idempotency_key)
                except Exception as exc:
                    logger.warning("Planner LLM fallback to rules: %s", exc)

        if any(k in lower for k in ["launch ad", "ad campaign", "spend", "budget"]):
            return self._propose_sensitive(session, "launch_ad_campaign", {"action": "launch_ad_campaign", "request": text[:500]}, user_message_id, idempotency_key)
        if session.module != "autopilot" and any(k in lower for k in ["publish", "schedule", "delete", "disconnect"]):
            msg = self._add_message(session, role="assistant", kind="ask", content="I can prepare that sensitive action, but I need the exact target (post ID/platform/date-time). I will not execute without explicit confirmation.", payload={"requires_confirmation": True})
            return AgentResponse(kind="ask", session=session, message=msg, messages=[msg], suggested_prompts=suggested, context={"requires_confirmation": True})

        if self._llm_available():
            try:
                return self._planned_response_general_llm(session, text, user_message_id, idempotency_key)
            except Exception as exc:
                logger.warning("General agent LLM fallback: %s", exc)

        return self._planned_response_general_fallback(session, text, user_message_id, idempotency_key)

    def _planned_response_rules(self, session: AgentSession, text: str, user_message_id: int, idempotency_key: str | None, lower: str, suggested: list[str]) -> AgentResponse | None:
        if session.module == "autopilot":
            automation_match = re.search(r"\bautomation\s*#?(\d+)\b", lower)
            automation_id = int(automation_match.group(1)) if automation_match else None
            if automation_id is None:
                latest_automation = self.db.scalars(select(AutopilotAutomation).where(AutopilotAutomation.user_id == self.user.id).order_by(AutopilotAutomation.created_at.desc())).first()
                automation_id = latest_automation.id if latest_automation else None
            if automation_id and any(word in lower for word in ["activate", "start automation"]):
                auto_publish = ("auto-publish" in lower or "auto publish" in lower) and ("without approval" in lower or "without review" in lower)
                return self._propose_sensitive(session, "activate_autopilot", {"automation_id": automation_id, "auto_publish": auto_publish}, user_message_id, idempotency_key)
            if automation_id and "pause" in lower:
                return self._execute_safe_tool(session, "pause_autopilot", {"automation_id": automation_id}, user_message_id, idempotency_key)
            if automation_id and "resume" in lower:
                return self._execute_safe_tool(session, "resume_autopilot", {"automation_id": automation_id}, user_message_id, idempotency_key)
            if automation_id and ("stop automation" in lower or "deactivate automation" in lower):
                return self._execute_safe_tool(session, "stop_autopilot", {"automation_id": automation_id}, user_message_id, idempotency_key)
            week_match = re.search(r"\b(\d+|one|two|three|four|five|six|seven)\s*(?:posts?|times?)\s*(?:per|a)\s*week\b", lower)
            if automation_id and week_match and any(word in lower for word in ["change", "update", "set", "make it"]):
                number_words = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7}
                value = number_words.get(week_match.group(1), int(week_match.group(1)) if week_match.group(1).isdigit() else None)
                return self._execute_safe_tool(session, "update_autopilot_rule", {"automation_id": automation_id, "changes": {"posts_per_week": value}}, user_message_id, idempotency_key)

        plan_id_match = re.search(r"\bplan\s*#?(\d+)\b", lower)
        plan_id = int(plan_id_match.group(1)) if plan_id_match else None
        if plan_id is None:
            latest = self.db.scalars(select(ContentPlan).where(ContentPlan.user_id == self.user.id).order_by(ContentPlan.created_at.desc())).first()
            plan_id = latest.id if latest else None

        # Deterministic sensitive plan actions
        if any(k in lower for k in ["approve", "schedule plan", "schedule posts"]):
            if not plan_id:
                msg = self._add_message(session, role="assistant", kind="ask", content="Which content plan should I approve? Please provide the plan ID.", payload={"requires_confirmation": True})
                return AgentResponse(kind="ask", session=session, message=msg, messages=[msg], suggested_prompts=["Approve plan 1"], context={"requires_confirmation": True})
            ids = [int(n) for n in re.findall(r"\bpost\s*#?(\d+)\b", lower)]
            payload = {"plan_id": plan_id, "action": "approve_content_plan"}
            if ids:
                payload["post_ids"] = ids
            return self._propose_sensitive(session, "approve_content_plan", payload, user_message_id, idempotency_key)

        planner_module = session.module in {"planner", "autopilot"}
        if "generate" in lower and ("plan" in lower or planner_module):
            if plan_id:
                return self._propose_sensitive(session, "generate_content_plan", {"plan_id": plan_id, "with_images": "with image" in lower or "with images" in lower, "action": "generate_content_plan"}, user_message_id, idempotency_key)
            # no plan to generate
            msg = self._add_message(session, role="assistant", kind="ask", content="Which plan should I generate? Please provide the plan ID.", payload={"module":"planner"})
            return AgentResponse(kind="ask", session=session, message=msg, messages=[msg], suggested_prompts=["Generate plan 1"], context={"module":"planner"})

        # Deterministic create strategy
        if any(k in lower for k in ["create", "build", "make", "draft", "manage my"]) and ("plan" in lower or planner_module):
            m_days = re.search(r"\b(\d{1,2})\s*-?\s*day", lower)
            duration = int(m_days.group(1)) if m_days else (30 if session.module == "autopilot" or "next month" in lower or "coming month" in lower else 7)
            platform_map = {"instagram":"instagram","facebook":"facebook","linkedin":"linkedin","twitter":"twitter","threads":"threads","pinterest":"pinterest","youtube":"youtube"}
            platforms = []
            for token, canon in platform_map.items():
                if re.search(rf"\b{re.escape(token)}\b", lower):
                    platforms.append(canon)
            if re.search(r"\bx\b", lower):
                platforms.append("twitter")
            platforms = list(dict.fromkeys(platforms))
            if not platforms:
                psettings = self.db.scalars(select(PlannerSettings).where(PlannerSettings.user_id == self.user.id)).first()
                platforms = (psettings.default_platforms if psettings and psettings.default_platforms else [])
            if not platforms:
                accounts = self.db.scalars(select(SocialAccount).where(SocialAccount.user_id == self.user.id)).all()
                platforms = [a.platform for a in accounts if effective_status(a) == AccountStatus.connected]
            if not platforms:
                msg = self._add_message(session, role="assistant", kind="ask", content="Which platform(s) should I plan for? Example: 'Create a 7-day content plan for LinkedIn and Instagram'.", payload={"module": "planner"})
                return AgentResponse(kind="ask", session=session, message=msg, messages=[msg], suggested_prompts=["Create a 7-day content plan for LinkedIn"], context={"module": "planner"})
            try:
                week_match = re.search(r"\b(\d+|one|two|three|four|five|six|seven)\s*(?:posts?|times?)\s*(?:per|a)\s*week\b", lower)
                number_words = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7}
                per_week = (number_words.get(week_match.group(1), int(week_match.group(1)) if week_match.group(1).isdigit() else None) if week_match else None)
                goals = [goal for marker, goal in [("engagement", "Engagement"), ("sales", "Sales"), ("awareness", "Brand Awareness"), ("leads", "Lead Generation"), ("traffic", "Website Traffic")] if marker in lower]
                content_mix = [kind for marker, kind in [("promot", "Promotional"), ("product", "Product Update"), ("educat", "Educational"), ("behind the scenes", "Behind the Scenes"), ("testimonial", "Testimonial")] if marker in lower]
                result = self._tool_create_content_plan(session, {
                    "name": None,
                    "duration_days": duration,
                    "posts_per_week": per_week,
                    "frequency": "custom" if per_week else None,
                    "platforms": platforms,
                    "goals": goals,
                    "content_mix": content_mix,
                    "user_prompt": text,
                    "source": "autopilot" if session.module == "autopilot" else "agent",
                })
                tool_name = "create_content_plan"
                if session.module == "autopilot":
                    plan = self.db.get(ContentPlan, result["plan_id"])
                    automation = autopilot_service.create_draft_from_plan(self.db, self.user, plan, text)
                    result.update({"automation_id": automation.id, "status": automation.status, "posts_per_week": automation.posts_per_week, "content_mix": automation.content_mix, "timezone": automation.timezone, "auto_publish": False})
                    tool_name = "create_autopilot_rule"
                action = self._create_action(session, message_id=user_message_id, tool_name=tool_name, status="completed", requires_confirmation=False, input={"duration_days": duration, "platforms": platforms, "user_prompt": text}, preview={"action": tool_name, "result": result}, idempotency_key=idempotency_key)
                action = self._transition(action, status="completed", result=result, event_type="action.completed")
                if session.module == "autopilot":
                    content = f"Prepared Autopilot draft #{automation.id} for {', '.join(result['platforms'])}, {result['posts_per_week']} posts per week over {duration} days. Strategy: {result.get('theme') or 'content mix prepared'}. Review this configuration, then ask me to activate it. Auto-publishing is off; activation requires explicit confirmation."
                else:
                    content = f"Prepared plan #{result['plan_id']} ({result['name']}) with {result['total_topics']} topics for {', '.join(result['platforms'])}. Review the strategy, then ask me to generate the posts. Generation requires your confirmation, and posts will remain drafts until you approve scheduling."
                msg = self._add_message(session, role="assistant", kind="execute", content=content, payload={"action_id": action.id, "plan": result})
                action.message_id = msg.id; self.db.commit(); self.db.refresh(action)
                next_suggested = ([f"Activate automation {result['automation_id']} with approvals required", f"Change automation {result['automation_id']} to two posts per week", "Show my Autopilot activity"] if session.module == "autopilot" else [f"Generate plan {result['plan_id']}", f"Approve plan {result['plan_id']}", "Show my content plans"])
                return AgentResponse(kind="execute", session=session, message=msg, action=action, messages=[msg], suggested_prompts=next_suggested, context={"module": session.module, "plan_id": result["plan_id"], "automation_id": result.get("automation_id")})
            except HTTPException as exc:
                detail = exc.detail if isinstance(exc.detail, str) else str(exc.detail)
                msg = self._add_message(session, role="assistant", kind="error", content=f"I could not create the content plan: {detail}", payload={"error": detail})
                return AgentResponse(kind="error", session=session, message=msg, messages=[msg], suggested_prompts=suggested, context={"module": "planner"})

        # Simple direct post edits if explicit
        post_match = re.search(r"\bpost\s*#?(\d+)\b", lower)
        if post_match and any(k in lower for k in ["delete post", "remove post"]):
            return self._propose_sensitive(session, "delete_plan_post", {"post_id": int(post_match.group(1)), "action": "delete_plan_post"}, user_message_id, idempotency_key)
        if post_match and any(k in lower for k in ["regenerate post", "rewrite post"]):
            return self._execute_safe_tool(session, "regenerate_plan_post", {"post_id": int(post_match.group(1))}, user_message_id, idempotency_key)

        return None

    def _llm_available(self) -> bool:
        try:
            get_provider()
            return True
        except Exception:
            return False

    def _history_for_llm(self, session: AgentSession, limit: int = 12) -> list[dict[str, str]]:
        rows = self.db.scalars(
            select(AgentMessage)
            .where(AgentMessage.session_id == session.id, AgentMessage.user_id == self.user.id)
            .order_by(AgentMessage.created_at.desc(), AgentMessage.id.desc())
            .limit(limit)
        ).all()
        msgs: list[dict[str, str]] = []
        for m in reversed(rows):
            role = "assistant" if m.role == "assistant" else "user"
            content = (m.content or "").strip()
            if not content:
                continue
            if m.kind and m.kind != "message":
                content = f"[{m.kind}] {content}"
            msgs.append({"role": role, "content": content[:2000]})
        return msgs

    def _planner_prompt_context(self, session: AgentSession) -> dict[str, Any]:
        ctx = build_agent_context(self.db, self.user, module=session.module)
        plans = self.db.scalars(select(ContentPlan).where(ContentPlan.user_id == self.user.id).order_by(ContentPlan.created_at.desc()).limit(5)).all()
        plan_details = []
        for p in plans:
            posts = self._plan_posts(p.id)
            plan_details.append({
                "id": p.id, "name": p.name, "status": p.status, "platforms": p.platforms, "duration_days": p.duration_days,
                "theme": p.theme, "total_posts": p.total_posts, "generated_posts": p.generated_posts,
                "posts": [{
                    "id": post.id, "platform": post.platform, "status": post.status, "approval_status": post.approval_status,
                    "scheduled_time": post.scheduled_time.isoformat() if post.scheduled_time else None,
                    "topic": post.topic, "content_type": post.content_type, "content_preview": (post.content or "")[:180],
                } for post in posts[:30]],
            })
        ctx["planner_plans"] = plan_details
        if session.module == "autopilot":
            automations = self.db.scalars(select(AutopilotAutomation).where(AutopilotAutomation.user_id == self.user.id).order_by(AutopilotAutomation.created_at.desc()).limit(10)).all()
            ctx["autopilot_automations"] = [{"id": a.id, "name": a.name, "status": a.status, "platforms": a.platforms, "posts_per_week": a.posts_per_week, "duration_days": a.duration_days, "goals": a.goals, "content_mix": a.content_mix, "auto_publish": a.auto_publish, "next_run_at": a.next_run_at.isoformat() if a.next_run_at else None} for a in automations]
        return ctx

    def _generator_prompt_context(self, session: AgentSession) -> dict[str, Any]:
        context = build_agent_context(self.db, self.user, module=session.module)
        previous = self.db.scalars(
            select(AgentAction)
            .where(
                AgentAction.session_id == session.id,
                AgentAction.user_id == self.user.id,
                AgentAction.tool_name.in_(["generate_social_posts", "revise_social_posts"]),
                AgentAction.status == "completed",
            )
            .order_by(AgentAction.id.desc())
        ).first()
        if previous and isinstance(previous.result, dict):
            result = previous.result
            context["current_generated_preview"] = {
                "topic": result.get("topic"),
                "platforms": result.get("platforms", []),
                "results": [
                    {"platform": row.get("platform"), "text": str(row.get("text") or "")[:1800], "hashtags": row.get("hashtags", [])}
                    for row in result.get("results", [])[:6]
                ],
            }
        else:
            context["current_generated_preview"] = None
        context["current_preview_posts"] = self._generator_ui_posts(session)
        return context

    def _llm_generator_response(self, session: AgentSession, text: str) -> dict[str, Any]:
        provider = get_provider()
        context = self._generator_prompt_context(session)
        system = (
            "You are Xelobot's social post creation agent. Understand requests in plain language, "
            "use the user's business profile and connected-account context, and ask only one concise "
            "question when an essential detail is missing. Do not ask for details already present. "
            "Use generate_social_posts for new captions and hashtags. Use revise_social_posts to "
            "change an existing generated caption; never claim a change happened without the tool. "
            "Use remove_generated_images when the user asks to remove, clear, drop, or delete generated "
            "images/media from the current posts; it preserves captions, hashtags, and settings, and must "
            "never generate new posts or images. Its input accepts remove_all, platforms, and post_indices "
            "(1-based); use only the requested targets. "
            "Set include_images=true only when the user asks to add an image or visual; the app will then "
            "call its existing image generation pipeline and show the result for review. Do not claim "
            "images were created before that pipeline succeeds. This module cannot publish or schedule. "
            "Platforms must be selected from: instagram, facebook, twitter, linkedin, threads, pinterest. "
            "Tone must be one of: professional, casual, funny, inspirational, bold, friendly, informative, promotional. "
            "Supported tools: generate_social_posts, revise_social_posts, remove_generated_images, get_context. "
            "Return ONLY JSON with assistant_message (string), tool_call (object|null), "
            "clarifying_question (boolean), suggested_prompts (array of strings). "
            "Tool call shape: {\"name\": string, \"input\": object, \"reason\": string}."
        )
        user = json.dumps({
            "user_message": text,
            "conversation_history": self._history_for_llm(session),
            "context": context,
        }, ensure_ascii=False)
        raw = _run_async(provider.complete(
            system=system,
            user=user,
            max_tokens=min(getattr(settings, "ai_max_tokens", 1024), 1400),
            temperature=0.2,
            json_mode=True,
            context={"feature": "agent_generator_chat"},
        ))
        parsed = _parse_ai_json(raw)
        if not isinstance(parsed, dict):
            raise ValueError("Generator LLM returned invalid JSON")
        return parsed

    def _image_context_for_session(self, session: AgentSession) -> dict[str, Any]:
        message = self.db.scalars(
            select(AgentMessage)
            .where(AgentMessage.session_id == session.id, AgentMessage.user_id == self.user.id, AgentMessage.role == "user")
            .order_by(AgentMessage.id.desc())
        ).first()
        payload = message.payload if message and isinstance(message.payload, dict) else {}
        context = payload.get("context") if isinstance(payload.get("context"), dict) else {}
        image_context = context.get("image") if isinstance(context.get("image"), dict) else {}
        return {
            "style": str(image_context.get("style") or "") or None,
            "layers": image_context.get("layers") if isinstance(image_context.get("layers"), list) else [],
        }

    def _llm_image_response(self, session: AgentSession, text: str) -> dict[str, Any]:
        provider = get_provider()
        context = {
            "business_profile": build_agent_context(self.db, self.user, module=session.module).get("business_profile"),
            "active_image": self._image_context_for_session(session),
            "conversation_history": self._history_for_llm(session),
            "user_message": text,
        }
        system = (
            "You are Xelobot's image editing agent. Understand image change requests in plain language. "
            "Use the active image layer context. For supported changes, call edit_image_layers with the "
            "user's instruction; the app applies the returned operations to the live image canvas and "
            "uses its image generation service when new artwork is required. Never claim an edit succeeded "
            "without the tool. If a requested change cannot be done with the supported layer operations "
            "or image regeneration, explain that briefly and offer a supported option. Ask at most one "
            "clarifying question when the target is ambiguous. Supported tool: edit_image_layers with "
            "input {instruction}. Return ONLY JSON with assistant_message, tool_call (object|null), "
            "clarifying_question (boolean), suggested_prompts (array of strings)."
        )
        raw = _run_async(provider.complete(
            system=system,
            user=json.dumps(context, ensure_ascii=False),
            max_tokens=min(getattr(settings, "ai_max_tokens", 1024), 1200),
            temperature=0.2,
            json_mode=True,
            context={"feature": "agent_image_chat"},
        ))
        parsed = _parse_ai_json(raw)
        if not isinstance(parsed, dict):
            raise ValueError("Image agent returned invalid JSON")
        return parsed

    def _planned_response_image(self, session: AgentSession, text: str, user_message_id: int, idempotency_key: str | None) -> AgentResponse:
        image_context = self._image_context_for_session(session)
        if not image_context.get("layers"):
            msg = self._add_message(session, role="assistant", kind="ask", content="Open an image in the editor first. Then tell me what you want changed.", payload={"module": "image", "needs_image": True})
            return AgentResponse(kind="ask", session=session, message=msg, messages=[msg], suggested_prompts=["Change the background", "Make the headline shorter"], context={"module": "image"})
        try:
            parsed = self._llm_image_response(session, text)
        except Exception as exc:
            logger.warning("Image agent request failed: %s", exc)
            msg = self._add_message(session, role="assistant", kind="error", content=f"I couldn't prepare that image edit: {exc}", payload={"error": str(exc)[:1000]})
            return AgentResponse(kind="error", session=session, message=msg, messages=[msg], context={"module": "image"})
        suggestions = parsed.get("suggested_prompts") if isinstance(parsed.get("suggested_prompts"), list) else []
        suggestions = [str(s) for s in suggestions[:4] if str(s).strip()]
        call = parsed.get("tool_call")
        if isinstance(call, dict) and call.get("name") == "edit_image_layers":
            tool_input = call.get("input") if isinstance(call.get("input"), dict) else {}
            tool_input.setdefault("instruction", text)
            response = self._execute_safe_tool(session, "edit_image_layers", tool_input, user_message_id, idempotency_key)
            response.suggested_prompts = suggestions or ["Make another change", "Try a different visual style"]
            return response
        msg_text = str(parsed.get("assistant_message") or "What would you like changed in this image?").strip()
        msg = self._add_message(session, role="assistant", kind="ask", content=msg_text, payload={"image_llm": True})
        return AgentResponse(kind="ask", session=session, message=msg, messages=[msg], suggested_prompts=suggestions, context={"module": "image"})

    def _llm_video_response(self, session: AgentSession, text: str) -> dict[str, Any]:
        provider = get_provider()
        context = {
            "business_profile": build_agent_context(self.db, self.user, module=session.module).get("business_profile"),
            "video": self._video_context_for_session(session),
            "conversation_history": self._history_for_llm(session),
            "user_message": text,
        }
        system = (
            "You are Xelobot's Video Studio agent. Help the user create and revise real AI video projects. "
            "Ask at most one concise question when the topic or target scene/section is genuinely missing; "
            "use sensible defaults for duration (30 seconds), platform (youtube_shorts), voice and visual style. "
            "Use create_ai_video_project to write a real script and storyboard. Use rewrite_video_script for a "
            "requested script section, update_video_scene for storyboard edits, generate_video_scene_visual or "
            "generate_video_scene_voice for one scene, and build_video_timeline to create subtitles and assemble "
            "the editable timeline. Never claim an operation succeeded without its tool. Do not generate voice "
            "unless requested; voice generation uses the existing metered provider. You cannot render or export "
            "videos through conversation: rendering and exporting happen in Video Studio, so point the user to "
            "those controls instead of claiming you did it. Never publish without the user asking. Supported script sections: title, hook, introduction, ending, cta, point. Scene ids "
            "and script point ids come from the provided project context. Tool inputs: create_ai_video_project "
            "takes the brief fields topic, language, tone, audience, duration_seconds, platform, content_type, "
            "instructions, visual_mode, name; rewrite_video_script takes project_id, section, point_id; "
            "update_video_scene takes project_id, scene_id and changed scene fields; visual/voice tools take "
            "project_id and scene_id; build_video_timeline takes project_id. Return ONLY JSON with keys "
            "assistant_message, tool_call (object|null), clarifying_question (boolean), suggested_prompts (array)."
        )
        raw = _run_async(provider.complete(
            system=system,
            user=json.dumps(context, ensure_ascii=False),
            max_tokens=min(getattr(settings, "ai_max_tokens", 1024), 1400),
            temperature=0.2,
            json_mode=True,
            context={"feature": "agent_video_chat"},
        ))
        parsed = _parse_ai_json(raw)
        if not isinstance(parsed, dict):
            raise ValueError("Video agent returned invalid JSON")
        return parsed

    def _planned_response_video(self, session: AgentSession, text: str, user_message_id: int, idempotency_key: str | None) -> AgentResponse:
        try:
            parsed = self._llm_video_response(session, text)
        except Exception as exc:
            logger.warning("Video agent request failed: %s", exc)
            msg = self._add_message(session, role="assistant", kind="error", content=f"I couldn't complete that video task: {exc}", payload={"error": str(exc)[:1000]})
            return AgentResponse(kind="error", session=session, message=msg, messages=[msg], context={"module": "video"})
        suggestions = parsed.get("suggested_prompts") if isinstance(parsed.get("suggested_prompts"), list) else []
        suggestions = [str(s) for s in suggestions[:4] if str(s).strip()]
        call = parsed.get("tool_call")
        allowed = {
            "create_ai_video_project", "rewrite_video_script", "update_video_scene",
            "generate_video_scene_visual", "generate_video_scene_voice", "build_video_timeline",
        }
        if isinstance(call, dict) and call.get("name") in allowed:
            name = str(call["name"])
            tool_input = call.get("input") if isinstance(call.get("input"), dict) else {}
            response = self._execute_safe_tool(session, name, tool_input, user_message_id, idempotency_key)
            response.suggested_prompts = suggestions or ["Update a scene", "Generate a scene visual", "Prepare the timeline"]
            return response
        msg_text = str(parsed.get("assistant_message") or "What kind of video would you like to make?").strip()
        msg = self._add_message(session, role="assistant", kind="ask", content=msg_text, payload={"video_llm": True})
        return AgentResponse(kind="ask", session=session, message=msg, messages=[msg], suggested_prompts=suggestions, context={"module": "video"})

    def _planned_response_generator(self, session: AgentSession, text: str, user_message_id: int, idempotency_key: str | None) -> AgentResponse:
        try:
            parsed = self._llm_generator_response(session, text)
        except Exception as exc:
            logger.warning("Generator agent request failed: %s", exc)
            msg = self._add_message(session, role="assistant", kind="error", content=f"I couldn't complete that generation request: {exc}", payload={"error": str(exc)[:1000]})
            return AgentResponse(kind="error", session=session, message=msg, messages=[msg], context={"module": "generator"})

        msg_text = str(parsed.get("assistant_message") or "").strip()
        suggestions = parsed.get("suggested_prompts") if isinstance(parsed.get("suggested_prompts"), list) else []
        suggestions = [str(s) for s in suggestions[:4] if str(s).strip()]
        tool_call = parsed.get("tool_call")
        if isinstance(tool_call, dict) and tool_call.get("name"):
            name = str(tool_call["name"])
            tool = self.tools.get(name)
            tool_input = tool_call.get("input") if isinstance(tool_call.get("input"), dict) else {}
            if tool is None or name not in {"generate_social_posts", "revise_social_posts", "remove_generated_images", "get_context"}:
                msg = self._add_message(session, role="assistant", kind="ask", content=msg_text or "I can't perform that action here. What kind of social post would you like me to create?", payload={"invalid_tool": name})
                return AgentResponse(kind="ask", session=session, message=msg, messages=[msg], suggested_prompts=suggestions, context={"module": "generator"})
            return self._execute_safe_tool(session, name, tool_input, user_message_id, idempotency_key)

        if not msg_text:
            msg_text = "What would you like the post to say, and where should I prepare it?"
        msg = self._add_message(session, role="assistant", kind="ask", content=msg_text, payload={"generator_llm": True})
        return AgentResponse(kind="ask", session=session, message=msg, messages=[msg], suggested_prompts=suggestions, context={"module": "generator"})

    def _llm_plan_response(self, session: AgentSession, text: str) -> dict[str, Any]:
        provider = get_provider()
        history = self._history_for_llm(session)
        context = self._planner_prompt_context(session)
        system = (
            ("You are Xelobot's Autopilot agent. Prepare persistent automation drafts from user goals, use actual connected account/business/planner context, ask one useful question at a time, and never claim an automation is active until confirmed. Support creating a draft with create_autopilot_rule, changing it with update_autopilot_rule, and pause/resume/stop. Activation must use activate_autopilot, which always requires explicit confirmation. Auto-publishing must stay false unless the user explicitly says auto-publish without approval/review; include the exact configuration in the confirmation. " if session.module == "autopilot" else "You are Xelobot, an AI content planning assistant inside an existing product. ") +
            "You must be truthful, user-scoped, and action-oriented. "
            "Use only provided context and conversation history; never invent plans/posts/results. "
            "If essential info is missing, ask exactly ONE relevant clarifying question. "
            "Do not ask for info already present in context or history. "
            "Sensitive actions requiring explicit confirmation before execution: generate_content_plan, approve_content_plan, delete_plan_post, publish_post, schedule_post, delete_post, disconnect_account, launch_ad_campaign, spend_ad_budget. "
            "Never schedule/publish without explicit approval/confirmation. "
            "For natural plan edits, prefer tool calls that change saved data. " +
            ("For Autopilot, tools are create_autopilot_rule, update_autopilot_rule, activate_autopilot, pause_autopilot, resume_autopilot, stop_autopilot, and get_context. Never call the planner-only tools to activate recurring automation. " if session.module == "autopilot" else "Supported tools: create_content_plan, generate_content_plan, approve_content_plan, update_plan_post, regenerate_plan_post, delete_plan_post, add_plan_post, get_context. ") +
            "update_plan_post can change content, hashtags, topic, content_type, scheduled_time (ISO), platform if allowed by plan. "
            "add_plan_post creates a new draft/pending post in an existing plan. "
            "When user says approve selected posts, include post_ids. When approve all pending in plan, omit post_ids. "
            "Return ONLY JSON with keys: assistant_message (string), tool_call (object|null), clarifying_question (boolean), suggested_prompts (array of strings). "
            "tool_call shape: {\"name\": string, \"input\": object, \"reason\": string}. "
            "If no tool is needed, tool_call must be null."
        )
        user = json.dumps({
            "user_message": text,
            "module": session.module,
            "context": context,
            "conversation_history": history,
        }, ensure_ascii=False)
        raw = _run_async(provider.complete(system=system, user=user, max_tokens=min(getattr(settings, "ai_max_tokens", 1024), 1400), temperature=0.2, json_mode=True, context={"feature": "agent_planner_chat"}))
        parsed = _parse_ai_json(raw)
        if not isinstance(parsed, dict):
            raise ValueError("Planner LLM returned invalid JSON")
        return parsed

    def _execute_safe_tool(self, session: AgentSession, tool_name: str, tool_input: dict[str, Any], user_message_id: int, idempotency_key: str | None) -> AgentResponse:
        require_agent_tool(tool_name, self.user.id)
        tool = self.tools.get(tool_name)
        if not tool:
            raise HTTPException(status_code=400, detail=f"Unknown tool: {tool_name}")
        if tool.requires_confirmation:
            return self._propose_sensitive(session, tool_name, tool_input, user_message_id, idempotency_key)
        action = self._create_action(session, message_id=user_message_id, tool_name=tool_name, status="executing", requires_confirmation=False, input=tool_input, preview={"action": tool_name, "input": tool_input}, idempotency_key=idempotency_key)
        operation = TOOL_OPERATIONS.get(tool_name)
        reservation = None
        try:
            if operation:
                reservation = billing_service.reserve(
                    self.db,
                    self.user,
                    operation,
                    idempotency_key=f"agent:{action.id}",
                    meta={"tool": tool_name, "action_id": action.id},
                )
            result = tool.handler(session, tool_input)
            if reservation:
                billing_service.commit(self.db, reservation)
            action = self._transition(action, status="completed", result=result, event_type="action.completed")
            msg = self._add_message(session, role="assistant", kind="execute", content=self._summarize_tool_result(tool_name, result), payload={"action_id": action.id, "tool_name": tool_name, "result": result})
            action.message_id = msg.id; self.db.commit(); self.db.refresh(action)
            suggested = self._autopilot_suggestions(result, tool_input) if session.module == "autopilot" else self._planner_suggestions(result)
            return AgentResponse(kind="execute", session=session, message=msg, action=action, messages=[msg], suggested_prompts=suggested, context={"module": session.module, "plan_id": result.get("plan_id") if isinstance(result, dict) else None, "automation_id": result.get("automation_id") if isinstance(result, dict) else tool_input.get("automation_id")})
        except BillingLimitExceeded as exc:
            if reservation:
                billing_service.refund(self.db, reservation, str(exc))
            detail = str(exc)
            action = self._transition(action, status="blocked", error=detail, event_type="action.blocked")
            msg = self._add_message(session, role="assistant", kind="error", content=f"I could not start that because of your plan limit: {detail}", payload={"action_id": action.id, "tool_name": tool_name, "error": detail, "billing": True})
            action.message_id = msg.id; self.db.commit(); self.db.refresh(action)
            return AgentResponse(kind="error", session=session, message=msg, action=action, messages=[msg], suggested_prompts=["Show my usage", "Upgrade my plan"], context={"module": session.module, "billing_limit": True})
        except HTTPException as exc:
            if reservation:
                billing_service.refund(self.db, reservation, str(exc.detail))
            detail = exc.detail if isinstance(exc.detail, str) else str(exc.detail)
            action = self._transition(action, status="failed", error=detail, event_type="action.failed")
            msg = self._add_message(session, role="assistant", kind="error", content=f"I could not complete that: {detail}", payload={"action_id": action.id, "tool_name": tool_name, "error": detail})
            action.message_id = msg.id; self.db.commit(); self.db.refresh(action)
            return AgentResponse(kind="error", session=session, message=msg, action=action, messages=[msg], suggested_prompts=self._planner_suggestions({}), context={"module": session.module})
        except Exception:
            if reservation:
                billing_service.refund(self.db, reservation, "Unhandled tool failure")
            raise

    def _planner_suggestions(self, result: dict[str, Any] | None = None) -> list[str]:
        plan_id = (result or {}).get("plan_id")
        if plan_id:
            return [f"Generate plan {plan_id}", f"Approve plan {plan_id}", f"Add a post to plan {plan_id}", "Show my content plans"]
        return ["Create a 7-day content plan for LinkedIn", "Generate my latest content plan", "Approve plan posts", "Show my connected accounts"]

    def _general_suggestions(self, context: dict[str, Any] | None = None) -> list[str]:
        context = context or {}
        suggestions = ["What needs my attention this week?", "Create a 7-day content plan", "Draft a LinkedIn post for my business"]
        accounts = context.get("connected_accounts") or []
        plans = context.get("recent_plans") or []
        posts = context.get("recent_posts") or []
        if accounts:
            suggestions.append("How are my connected accounts doing?")
        if plans:
            suggestions.append(f"Show progress for plan {plans[0].get('id')}")
        if posts:
            suggestions.append("Which posts are scheduled or need review?")
        # keep unique, short list
        out: list[str] = []
        for s in suggestions:
            if s not in out:
                out.append(s)
        return out[:4]

    def _analytics_summary(self) -> dict[str, Any]:
        try:
            from app.services.analytics import service as analytics_service
            overview = analytics_service.overview(self.db, self.user.id, days=7, top=3)
            # keep compact/safe
            return {
                "days": overview.get("days"),
                "totals": overview.get("totals", {}),
                "changes": overview.get("changes", {}),
                "top_posts": [
                    {"post_id": p.get("post_id"), "platform": p.get("platform"), "metrics": p.get("metrics", {})}
                    for p in (overview.get("top_posts") or [])[:3]
                ],
                "accounts_with_data": len([a for a in (overview.get("accounts") or []) if a.get("source") != "unavailable"]),
                "unavailable": (overview.get("unavailable") or [])[:3],
            }
        except Exception as exc:
            logger.warning("Agent analytics summary unavailable: %s", exc)
            return {"unavailable": [{"metric": "analytics", "reason": "Analytics data could not be loaded right now."}]}

    def _general_prompt_context(self, session: AgentSession) -> dict[str, Any]:
        ctx = build_agent_context(self.db, self.user, module=session.module)
        ctx["analytics_7d"] = self._analytics_summary()
        # include actionable issues
        posts = ctx.get("recent_posts") or []
        pending = [p for p in posts if p.get("status") in {"draft", "pending", "scheduled", "failed"}]
        ctx["attention"] = {
            "pending_or_problem_posts": pending[:5],
            "disconnected_accounts": [a for a in (ctx.get("connected_accounts") or []) if a.get("status") != "connected"],
            "connected_account_count": len([a for a in (ctx.get("connected_accounts") or []) if a.get("status") == "connected"]),
        }
        return ctx

    def _llm_general_response(self, session: AgentSession, text: str) -> dict[str, Any]:
        provider = get_provider()
        history = self._history_for_llm(session)
        context = self._general_prompt_context(session)
        system = (
            "You are Xelobot, an AI social media employee inside a real product. "
            "You help with social media questions, account/context analysis, content ideas, post drafting, planning, image/video guidance, scheduling guidance, analytics, and account status. "
            "Use ONLY the provided context and conversation history. Never invent connected accounts, posts, plans, analytics, publishing results, or external actions. "
            "Be specific and useful. If the user asks what needs attention, inspect the context and give concrete items (failed/scheduled/draft posts, disconnected accounts, missing profile/accounts, plan status, analytics signals). "
            "If the user asks to create a post, ask ONE clarifying question only when essential (topic/offer/audience/platform) and otherwise draft the post or propose the next action. "
            "If the user asks for a content plan, call create_content_plan when enough info exists; use sensible defaults from context (connected platforms or linkedin, 7 days) and do not ask unnecessary questions. "
            "If the user asks to generate/approve/publish/schedule/delete/disconnect, use the matching tool. Sensitive actions (generate_content_plan execution, approve_content_plan, publish_post, schedule_post, delete_post, disconnect_account, launch/spend ads, delete_plan_post, activate_autopilot) require confirmation and must be routed through tool_call so the system can enforce confirmation. "
            "Never claim an action succeeded unless a tool result confirms it. "
            "For image requests, explain that image generation/editing is available in the Image Studio and offer to draft the prompt/caption; do not claim an image was created. "
            "For video requests, explain that video creation is available in Video Studio and offer to draft a script/brief; do not claim a video was created. "
            "When you need data, call get_context. When the user wants analytics/performance, call get_analytics_overview. "
            "Supported tools: get_context, get_analytics_overview, create_content_plan, generate_content_plan, approve_content_plan, generate_social_posts, revise_social_posts, publish_post, schedule_post, delete_post, disconnect_account. "
            "Return ONLY JSON with keys: assistant_message (string), tool_call (object|null), clarifying_question (boolean), suggested_prompts (array of strings). "
            "tool_call shape: {\"name\": string, \"input\": object, \"reason\": string}. "
            "If no tool is needed, tool_call must be null. Keep assistant_message concise but concrete."
        )
        user = json.dumps({
            "user_message": text,
            "module": session.module,
            "context": context,
            "conversation_history": history,
        }, ensure_ascii=False)
        raw = _run_async(provider.complete(
            system=system,
            user=user,
            max_tokens=min(getattr(settings, "ai_max_tokens", 1024), 1400),
            temperature=0.2,
            json_mode=True,
            context={"feature": "agent_general_chat"},
        ))
        parsed = _parse_ai_json(raw)
        if not isinstance(parsed, dict):
            raise ValueError("Agent LLM returned invalid JSON")
        return parsed

    def _tool_get_analytics_overview(self, session: AgentSession, input: dict[str, Any]) -> dict[str, Any]:
        days = int(input.get("days") or 30)
        days = max(1, min(days, 90))
        from app.services.analytics import service as analytics_service
        overview = analytics_service.overview(self.db, self.user.id, days=days, top=5)
        return {
            "analytics": {
                "days": overview.get("days"),
                "totals": overview.get("totals", {}),
                "changes": overview.get("changes", {}),
                "top_posts": overview.get("top_posts", [])[:5],
                "low_posts": overview.get("low_posts", [])[:3],
                "audiences": overview.get("audiences", {}),
                "unavailable": overview.get("unavailable", []),
                "last_synced_at": overview.get("last_synced_at").isoformat() if overview.get("last_synced_at") else None,
            }
        }

    def _general_prompt_context(self, session: AgentSession) -> dict[str, Any]:
        ctx = build_agent_context(self.db, self.user, module=session.module)
        ctx["analytics_7d"] = self._analytics_summary()
        posts = ctx.get("recent_posts") or []
        pending = [p for p in posts if p.get("status") in {"draft", "pending", "scheduled", "failed"}]
        ctx["attention"] = {
            "pending_or_problem_posts": pending[:5],
            "disconnected_accounts": [a for a in (ctx.get("connected_accounts") or []) if a.get("status") != "connected"],
            "connected_account_count": len([a for a in (ctx.get("connected_accounts") or []) if a.get("status") == "connected"]),
        }
        return ctx

    def _llm_general_response(self, session: AgentSession, text: str) -> dict[str, Any]:
        provider = get_provider()
        history = self._history_for_llm(session)
        context = self._general_prompt_context(session)
        system = (
            "You are Xelobot, an AI social media employee inside a real product. "
            "Help with social media questions, account/context analysis, content ideas, post drafting, planning, image/video guidance, scheduling guidance, analytics, and account status. "
            "Use ONLY provided context/history. Never invent connected accounts, posts, plans, analytics, publishing results, or external actions. "
            "Be specific and useful. If asked what needs attention, inspect context and give concrete items (failed/scheduled/draft posts, disconnected accounts, missing profile/accounts, plan status, analytics signals). "
            "If asked to create a post, ask ONE clarifying question only when essential (topic/offer/audience/platform); otherwise draft/propose next action using context. "
            "If asked for a content plan, call create_content_plan when enough info exists; use sensible defaults from context (connected platforms or linkedin, 7 days) and avoid unnecessary questions. "
            "If asked to generate/approve/publish/schedule/delete/disconnect, use the matching tool. Sensitive actions require confirmation and must be routed through tool_call so the system enforces confirmation. "
            "Never claim an action succeeded unless a tool result confirms it. "
            "For image requests: say image generation/editing is available in Image Studio and offer to draft a prompt/caption; do not claim an image was created. "
            "For video requests: say video creation is available in Video Studio and offer to draft a script/brief; do not claim a video was created. "
            "When data is needed call get_context. When performance/analytics is asked call get_analytics_overview. "
            "Supported tools: get_context, get_analytics_overview, create_content_plan, generate_content_plan, approve_content_plan, generate_social_posts, revise_social_posts, publish_post, schedule_post, delete_post, disconnect_account. "
            "Return ONLY JSON with keys: assistant_message (string), tool_call (object|null), clarifying_question (boolean), suggested_prompts (array of strings). "
            "tool_call shape: {\"name\": string, \"input\": object, \"reason\": string}. If no tool is needed, tool_call must be null."
        )
        user = json.dumps({"user_message": text, "module": session.module, "context": context, "conversation_history": history}, ensure_ascii=False)
        raw = _run_async(provider.complete(system=system, user=user, max_tokens=min(getattr(settings, "ai_max_tokens", 1024), 1400), temperature=0.2, json_mode=True, context={"feature": "agent_general_chat"}))
        parsed = _parse_ai_json(raw)
        if not isinstance(parsed, dict):
            raise ValueError("Agent LLM returned invalid JSON")
        return parsed

    def _planned_response_general_llm(self, session: AgentSession, text: str, user_message_id: int, idempotency_key: str | None) -> AgentResponse:
        parsed = self._llm_general_response(session, text)
        msg_text = str(parsed.get("assistant_message") or "").strip()
        suggestions = parsed.get("suggested_prompts") if isinstance(parsed.get("suggested_prompts"), list) else []
        suggestions = [str(s) for s in suggestions[:4] if str(s).strip()]
        call = parsed.get("tool_call")
        allowed = {"get_context", "get_analytics_overview", "create_content_plan", "generate_content_plan", "approve_content_plan", "generate_social_posts", "revise_social_posts", "publish_post", "schedule_post", "delete_post", "disconnect_account"}
        if isinstance(call, dict) and call.get("name") in allowed:
            name = str(call["name"])
            tool_input = call.get("input") if isinstance(call.get("input"), dict) else {}
            response = self._execute_safe_tool(session, name, tool_input, user_message_id, idempotency_key)
            if suggestions:
                response.suggested_prompts = suggestions
            elif not response.suggested_prompts:
                response.suggested_prompts = self._general_suggestions(self._general_prompt_context(session))
            return response
        if not msg_text:
            msg_text = "What do you want help with for your social media right now?"
        msg = self._add_message(session, role="assistant", kind="ask", content=msg_text, payload={"general_llm": True})
        return AgentResponse(kind="ask", session=session, message=msg, messages=[msg], suggested_prompts=suggestions or self._general_suggestions(self._general_prompt_context(session)), context={"module": session.module})

    def _planned_response_general_fallback(self, session: AgentSession, text: str, user_message_id: int, idempotency_key: str | None) -> AgentResponse:
        ctx = self._general_prompt_context(session)
        lower = text.lower()
        accounts = ctx.get("connected_accounts") or []
        plans = ctx.get("recent_plans") or []
        posts = ctx.get("recent_posts") or []
        attention = ctx.get("attention") or {}
        if any(k in lower for k in ["attention", "what needs", "this week", "priority", "priorities"]):
            lines = []
            disconnected = attention.get("disconnected_accounts") or []
            problem_posts = attention.get("pending_or_problem_posts") or []
            if disconnected:
                lines.append("Disconnected accounts: " + ", ".join([a.get("platform", "?") for a in disconnected]))
            failed = [p for p in problem_posts if p.get("status") == "failed"]
            scheduled = [p for p in problem_posts if p.get("status") == "scheduled"]
            drafts = [p for p in problem_posts if p.get("status") in {"draft", "pending"}]
            if failed:
                lines.append(f"Failed posts needing review: {len(failed)}")
            if scheduled:
                lines.append(f"Scheduled posts queued: {len(scheduled)}")
            if drafts:
                lines.append(f"Draft/pending posts: {len(drafts)}")
            if not accounts:
                lines.append("No connected social accounts yet.")
            if plans:
                latest = plans[0]
                lines.append(f"Latest plan #{latest.get('id')} is {latest.get('status')} ({latest.get('generated_posts',0)}/{latest.get('total_posts',0)} posts).")
            if not lines:
                lines.append("No urgent issues detected from your current account context.")
            msg = self._add_message(session, role="assistant", kind="ask", content="This week needs attention:\n- " + "\n- ".join(lines), payload={"fallback": "attention"})
            return AgentResponse(kind="ask", session=session, message=msg, messages=[msg], suggested_prompts=self._general_suggestions(ctx), context={"module": session.module})
        if any(k in lower for k in ["connected account", "accounts", "platforms connected", "account status"]):
            content = "No connected social accounts found." if not accounts else "Connected accounts:\n" + "\n".join([f"- {a['platform']}: {a['status']}" + (f" (@{a['username']})" if a.get('username') else "") for a in accounts])
            msg = self._add_message(session, role="assistant", kind="execute", content=content, payload={"accounts": accounts})
            return AgentResponse(kind="execute", session=session, message=msg, messages=[msg], suggested_prompts=self._general_suggestions(ctx), context={"module": session.module})
        if any(k in lower for k in ["analytics", "performance", "how are my posts", "engagement"]):
            return self._execute_safe_tool(session, "get_analytics_overview", {"days": 30}, user_message_id, idempotency_key)
        if "plan" in lower or "calendar" in lower:
            if any(k in lower for k in ["create", "make", "build", "plan "]):
                platforms = [a.get("platform") for a in accounts if a.get("status") == "connected"] or ["linkedin"]
                name = "LinkedIn 7-day plan" if "linkedin" in lower else "7-day content plan"
                days = 7
                m = re.search(r"(\\d+)\\s*-?\\s*day", lower)
                if m:
                    days = max(1, min(int(m.group(1)), 30))
                selected = [p for p in ["linkedin","instagram","facebook","x","twitter","pinterest","threads","youtube"] if p in lower]
                if not selected:
                    selected = platforms[:1]
                selected = ["twitter" if p == "x" else p for p in selected]
                return self._execute_safe_tool(session, "create_content_plan", {"platforms": selected[:3], "duration_days": days, "name": name}, user_message_id, idempotency_key)
        if any(k in lower for k in ["create post", "write post", "draft post", "i want to create post", "post for"]):
            platforms = [a.get("platform") for a in accounts if a.get("status") == "connected"] or ["linkedin"]
            plat = next((p for p in ["linkedin","instagram","facebook","twitter","x","pinterest","threads","youtube"] if p in lower), platforms[0])
            plat = "twitter" if plat == "x" else plat
            msg = self._add_message(session, role="assistant", kind="ask", content=f"I can draft that post for {plat}. What topic, offer, or announcement should it focus on? If you want, include the audience and tone.", payload={"fallback": "create_post_clarify", "platform": plat})
            return AgentResponse(kind="ask", session=session, message=msg, messages=[msg], suggested_prompts=[f"Draft a {plat} post about a new product launch", f"Write a {plat} post about AI automation for small businesses"], context={"module": session.module})
        if any(k in lower for k in ["image", "thumbnail", "design", "visual"]):
            msg = self._add_message(session, role="assistant", kind="ask", content="Image generation/editing is available in Image Studio. Tell me the goal, platform, and text/style you want, and I can draft a strong image prompt or caption.", payload={"fallback": "image_guidance"})
            return AgentResponse(kind="ask", session=session, message=msg, messages=[msg], suggested_prompts=["Draft an image prompt for a LinkedIn product launch", "Write a caption for an Instagram promo image"], context={"module": session.module})
        if any(k in lower for k in ["video", "reel", "short"]):
            msg = self._add_message(session, role="assistant", kind="ask", content="Video creation is available in Video Studio. Tell me the topic, platform, and length, and I can draft a script/brief you can use there.", payload={"fallback": "video_guidance"})
            return AgentResponse(kind="ask", session=session, message=msg, messages=[msg], suggested_prompts=["Draft a 30-second Instagram Reel script about our service", "Create a YouTube Shorts brief for a product tip"], context={"module": session.module})
        msg = self._add_message(session, role="assistant", kind="error", content="The AI provider is not configured, so I can't fully understand this request right now. Configure an AI provider for contextual replies. I can still help with connected accounts, analytics, or creating a plan from your connected platforms.", payload={"fallback": "no_llm"})
        return AgentResponse(kind="error", session=session, message=msg, messages=[msg], suggested_prompts=self._general_suggestions(ctx), context={"module": session.module, "provider_configured": False})

    def _autopilot_suggestions(self, result: dict[str, Any] | None, tool_input: dict[str, Any]) -> list[str]:
        result = result or {}
        automation_id = result.get("automation_id") or tool_input.get("automation_id")
        if not automation_id:
            return ["Create a content automation for Instagram", "Show my connected accounts"]
        status = result.get("status")
        if status == "active":
            return [f"Pause automation {automation_id}", "Show my Autopilot activity"]
        if status == "paused":
            return [f"Resume automation {automation_id}", f"Stop automation {automation_id}"]
        if status == "stopped":
            return ["Create a new content automation", "Show my Autopilot activity"]
        return [f"Activate automation {automation_id} with approvals required", f"Change automation {automation_id} to two posts per week", "Show my Autopilot activity"]

    def _summarize_tool_result(self, tool_name: str, result: dict[str, Any]) -> str:
        if tool_name == "create_ai_video_project":
            return f"Created video project #{result.get('project_id')} ({(result.get('project') or {}).get('name', 'AI Video')}) with a script and {result.get('scene_count', 0)} storyboard scenes. Review the script and scenes before continuing."
        if tool_name == "rewrite_video_script":
            return f"Updated the {result.get('section', 'requested')} section of the script for project #{result.get('project_id')}. Review the revised script."
        if tool_name == "update_video_scene":
            scene = result.get("scene") or {}
            return f"Updated scene {scene.get('position', '')} in video project #{result.get('project_id')}."
        if tool_name == "generate_video_scene_visual":
            scene = result.get("scene") or {}
            return f"Generated a visual for scene {scene.get('position', '')} in video project #{result.get('project_id')}."
        if tool_name == "generate_video_scene_voice":
            scene = result.get("scene") or {}
            return f"Generated narration for scene {scene.get('position', '')} in video project #{result.get('project_id')}."
        if tool_name == "build_video_timeline":
            return f"Built the editable video timeline for project #{result.get('project_id')} with subtitles."
        if tool_name == "edit_image_layers":
            explanation = str(result.get("explanation") or "I prepared the requested image change.")
            if result.get("needs_regeneration"):
                return f"{explanation} I’m refreshing the artwork while keeping its current layout."
            return f"{explanation} I’m applying the change to the image preview."
        if tool_name == "generate_social_posts":
            count = len(result.get("results") or [])
            return f"Generated {count} platform-specific caption{'s' if count != 1 else ''}. Review and edit the previews before saving or scheduling."
        if tool_name == "revise_social_posts":
            count = len(result.get("results") or [])
            return f"Updated {count} caption preview{'s' if count != 1 else ''}. Review the changes before saving or scheduling."
        if tool_name == "remove_generated_images":
            count = int(result.get("removed_count") or 0)
            platforms = result.get("platforms") or []
            target = f" on {', '.join(platforms)}" if platforms else ""
            return f"Removed the generated image(s) from {count} post preview{'s' if count != 1 else ''}{target}. Captions, hashtags, and settings were left unchanged."
        if tool_name == "create_content_plan":
            return f"Created plan #{result.get('plan_id')} ({result.get('name')}) with {result.get('total_topics', 0)} topics for {', '.join(result.get('platforms', []))}. I can generate posts next, but I’ll need your confirmation before generation."
        if tool_name == "create_autopilot_rule":
            return f"Prepared Autopilot draft #{result.get('automation_id')} for {', '.join(result.get('platforms', []))}, {result.get('posts_per_week')} posts per week. Auto-publishing is off. Review it, then ask me to activate it."
        if tool_name == "get_context":
            accounts = ((result or {}).get("context") or {}).get("connected_accounts") or []
            if not accounts:
                return "No connected social accounts found."
            return "Connected accounts:\n" + "\n".join([f"- {a['platform']}: {a['status']}" + (f" (@{a['username']})" if a.get('username') else "") for a in accounts])
        if tool_name == "get_analytics_overview":
            a = (result or {}).get("analytics", {})
            totals = a.get("totals", {})
            parts = []
            for k in ["impressions", "reach", "engagement", "clicks", "followers"]:
                if k in totals:
                    parts.append(f"{k}={totals[k]}")
            if not parts and totals:
                parts = [f"{k}={v}" for k, v in list(totals.items())[:5]]
            line = ", ".join(parts) if parts else "no platform metrics reported yet"
            unavail = a.get("unavailable") or []
            note = f" Unavailable: {len(unavail)} metric source(s)." if unavail else ""
            return f"Analytics ({a.get('days', 30)} days): {line}.{note}"
        if tool_name == "activate_autopilot":
            return f"Autopilot #{result.get('automation_id')} is active. Auto-publishing is {'on' if result.get('auto_publish') else 'off'}; next execution is {result.get('next_run_at')}."
        if tool_name == "update_autopilot_rule":
            refresh = " I’ll prepare a fresh strategy using the updated rules before the next cycle." if result.get("strategy_refresh_required") else ""
            return f"Updated Autopilot #{result.get('automation_id')}: {', '.join(result.get('platforms', []))}, {result.get('posts_per_week')} posts per week.{refresh}"
        if tool_name in {"pause_autopilot", "resume_autopilot", "stop_autopilot"}:
            return f"Autopilot #{result.get('automation_id')} is {result.get('status')}."
        if tool_name == "update_plan_post":
            changed = ", ".join(result.get("changed", []))
            return f"Updated post #{result.get('post_id')} in plan #{result.get('plan_id')} ({changed})."
        if tool_name == "regenerate_plan_post":
            return f"Regenerated post #{result.get('post_id')} in plan #{result.get('plan_id')}. Review the updated caption/content in the preview."
        if tool_name == "add_plan_post":
            post = result.get("post", {})
            return f"Added post #{post.get('id')} to plan #{result.get('plan_id')} ({post.get('platform')}, {post.get('scheduled_time')})."
        if tool_name == "get_context":
            return "Here is your current planner/account context."
        return "Done."

    def _planned_response_llm(self, session: AgentSession, text: str, user_message_id: int, idempotency_key: str | None) -> AgentResponse:
        parsed = self._llm_plan_response(session, text)
        msg_text = str(parsed.get("assistant_message") or "").strip()
        tool_call = parsed.get("tool_call")
        suggestions = parsed.get("suggested_prompts") if isinstance(parsed.get("suggested_prompts"), list) else self._planner_suggestions({})
        suggestions = [str(s) for s in suggestions[:4] if str(s).strip()]

        if isinstance(tool_call, dict) and tool_call.get("name"):
            name = str(tool_call.get("name"))
            tool_input = tool_call.get("input") if isinstance(tool_call.get("input"), dict) else {}
            tool = self.tools.get(name)
            if not tool:
                msg = self._add_message(session, role="assistant", kind="ask", content="I can’t perform that action. Can you clarify what you want to change in the plan?", payload={"invalid_tool": name})
                return AgentResponse(kind="ask", session=session, message=msg, messages=[msg], suggested_prompts=suggestions or self._planner_suggestions({}), context={"module": session.module})
            # Never execute sensitive tools without confirmation path
            if tool.requires_confirmation:
                # if model omitted essential target, ask.
                try:
                    if tool.preview_builder:
                        tool.preview_builder(session, tool_input)
                except HTTPException as exc:
                    detail = exc.detail if isinstance(exc.detail, str) else str(exc.detail)
                    ask = msg_text or detail
                    msg = self._add_message(session, role="assistant", kind="ask", content=ask, payload={"needs_clarification": True, "tool": name})
                    return AgentResponse(kind="ask", session=session, message=msg, messages=[msg], suggested_prompts=suggestions or self._planner_suggestions({}), context={"module": session.module})
                return self._propose_sensitive(session, name, tool_input, user_message_id, idempotency_key)
            return self._execute_safe_tool(session, name, tool_input, user_message_id, idempotency_key)

        if not msg_text:
            msg_text = "What would you like to change in your content plan?"
        kind = "ask" if bool(parsed.get("clarifying_question", True)) or "?" in msg_text else "ask"
        msg = self._add_message(session, role="assistant", kind=kind, content=msg_text, payload={"planner_llm": True})
        return AgentResponse(kind=kind, session=session, message=msg, messages=[msg], suggested_prompts=suggestions or self._planner_suggestions({}), context={"module": session.module})

    def send_message(self, session_id: int, *, content: str, module: str | None = None, context: dict[str, Any] | None = None, idempotency_key: str | None = None) -> AgentResponse:
        session = self._session(session_id)
        if module and session.module != module:
            session.module = module
            self.db.commit(); self.db.refresh(session)
        require_agent_module(session.module, self.user.id)
        user_msg = self._add_message(session, role="user", kind="message", content=content, payload={"module": module, "context": _summary(context or {})})
        log_audit(self.db, user_id=self.user.id, session_id=session.id, action_id=None, event_type="message.received", tool_name=None, status="ok", input_summary={"content": content[:500], "module": module, "idempotency_key": idempotency_key})
        response = self._planned_response(session, content, user_msg.id, idempotency_key)
        if not any(m.id == user_msg.id for m in response.messages):
            response.messages = [user_msg, *response.messages]
        log_audit(self.db, user_id=self.user.id, session_id=session.id, action_id=response.action.id if response.action else None, event_type="message.responded", tool_name=response.action.tool_name if response.action else None, status="ok", output_summary={"kind": response.kind})
        self.db.refresh(session)
        response.session = session
        return response

    def _lock_action(self, session_id: int, confirmation_token: str | None = None, action_id: int | None = None) -> AgentAction:
        stmt = select(AgentAction).where(AgentAction.session_id == session_id, AgentAction.user_id == self.user.id)
        if confirmation_token is not None:
            stmt = stmt.where(AgentAction.confirmation_token == confirmation_token)
        if action_id is not None:
            stmt = stmt.where(AgentAction.id == action_id)
        bind = self.db.get_bind()
        dialect = bind.dialect.name if bind is not None else ""
        if dialect != "sqlite":
            stmt = stmt.with_for_update()
        action = self.db.scalars(stmt).first()
        if action is None:
            raise HTTPException(status_code=404, detail="Action not found")
        # SQLite has no row FOR UPDATE; force a write lock by touching updated_at in caller flow where needed.
        return action

    def confirm_action(self, session_id: int, *, confirmation_token: str, idempotency_key: str | None = None) -> AgentResponse:
        session = self._session(session_id)
        try:
            action = self._lock_action(session.id, confirmation_token=confirmation_token)
            action = self._ensure_not_expired(action)
            if idempotency_key and action.idempotency_key and action.idempotency_key != idempotency_key:
                raise HTTPException(status_code=409, detail="Idempotency key mismatch for confirmation")
            if action.status == "completed":
                msg = self._add_message(session, role="assistant", kind="execute", content="Action already completed.", payload={"action_id": action.id, "idempotent": True})
                return AgentResponse(kind="execute", session=session, message=msg, action=action, messages=[msg], suggested_prompts=[], context={"idempotent": True})
            if action.status == "executing":
                msg = self._add_message(session, role="assistant", kind="execute", content="Action is already executing.", payload={"action_id": action.id, "status": action.status})
                return AgentResponse(kind="execute", session=session, message=msg, action=action, messages=[msg], suggested_prompts=[], context={"in_progress": True})
            if action.status in {"cancelled", "expired"}:
                raise HTTPException(status_code=409, detail=f"Action is not confirmable (status={action.status})")
            if action.status not in {"pending_confirmation", "confirmed", "failed"}:
                raise HTTPException(status_code=409, detail=f"Action is not confirmable (status={action.status})")
            if action.status == "failed" and action.completed_at is not None:
                raise HTTPException(status_code=409, detail="Failed action requires a new proposal before retry")
            # Acquire execution claim before running side effects.
            claim_now = utcnow()
            claim_values = {
                "status": "executing",
                "confirmed_at": action.confirmed_at or claim_now,
                "executed_at": claim_now,
                "error": None,
                "updated_at": claim_now,
            }
            if idempotency_key and not action.idempotency_key:
                claim_values["idempotency_key"] = idempotency_key
            claim = self.db.execute(
                AgentAction.__table__.update()
                .where(
                    AgentAction.id == action.id,
                    AgentAction.user_id == self.user.id,
                    AgentAction.session_id == session.id,
                    AgentAction.status.in_(["pending_confirmation", "confirmed", "failed"]),
                )
                .values(**claim_values)
            )
            if claim.rowcount != 1:
                self.db.rollback()
                action = self.db.get(AgentAction, action.id)
                if action and action.status == "completed":
                    msg = self._add_message(session, role="assistant", kind="execute", content="Action already completed.", payload={"action_id": action.id, "idempotent": True})
                    return AgentResponse(kind="execute", session=session, message=msg, action=action, messages=[msg], suggested_prompts=[], context={"idempotent": True})
                if action and action.status == "executing":
                    msg = self._add_message(session, role="assistant", kind="execute", content="Action is already executing.", payload={"action_id": action.id, "status": action.status})
                    return AgentResponse(kind="execute", session=session, message=msg, action=action, messages=[msg], suggested_prompts=[], context={"in_progress": True})
                raise HTTPException(status_code=409, detail=f"Action is not confirmable (status={getattr(action,'status',None)})")
            self.db.commit(); self.db.refresh(action)
            log_audit(self.db, user_id=self.user.id, session_id=session.id, action_id=action.id, event_type="action.confirmed", tool_name=action.tool_name, status="ok", input_summary={"confirmation_token_present": True})
            action = self._execute_action(session, action)
            kind = "execute" if action.status == "completed" else "error"
            content = "Action executed." if action.status == "completed" else (action.error or "Action failed.")
            msg = self._add_message(session, role="assistant", kind=kind, content=content, payload={"action_id": action.id, "status": action.status, "result": action.result})
            return AgentResponse(kind=kind, session=session, message=msg, action=action, messages=[msg], suggested_prompts=[], context={"confirmed": True})
        except HTTPException:
            self.db.rollback(); raise
        except Exception:
            self.db.rollback(); raise

    def cancel_action(self, session_id: int, *, action_id: int, reason: str | None = None) -> AgentResponse:
        session = self._session(session_id)
        try:
            action = self._lock_action(session.id, action_id=action_id)
            action = self._ensure_not_expired(action)
            if action.status == "cancelled":
                msg = self._add_message(session, role="assistant", kind="execute", content="Action already cancelled.", payload={"action_id": action.id, "status": action.status})
                return AgentResponse(kind="execute", session=session, message=msg, action=action, messages=[msg], suggested_prompts=[], context={"idempotent": True})
            if action.status != "pending_confirmation":
                raise HTTPException(status_code=409, detail=f"Only pending actions can be cancelled (status={action.status})")
            action = self._transition(action, status="cancelled", error=reason or "Cancelled by user", event_type="action.cancelled")
            msg = self._add_message(session, role="assistant", kind="confirm", content="Action cancelled.", payload={"action_id": action.id, "status": action.status, "reason": reason})
            return AgentResponse(kind="confirm", session=session, message=msg, action=action, messages=[msg], suggested_prompts=[], context={"cancelled": True})
        except HTTPException:
            self.db.rollback(); raise
        except Exception:
            self.db.rollback(); raise
