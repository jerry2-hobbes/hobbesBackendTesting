"""Widget API endpoints for FastAPI."""

import asyncio
import base64
import contextlib
import logging
import os
import re
import time
from typing import Optional, Dict, Any
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Query, Depends, WebSocket, WebSocketDisconnect, status
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from auth.session_dependency import get_session
from daytona_demo.browser_observation import (
    gemini_browser_observation as _gemini_browser_observation,
    gemini_compact_observation_for_prompt as _gemini_compact_observation_for_prompt,
)
from daytona_demo.remote_browser import remote_browser_store
from daytona_demo.service import LABEL_ORGANIZATION_ID, DaytonaSandboxError, daytona_demo_service
from daytona_demo.customer_recipe_registry import CustomerDemoRecipeNotFoundError
from services.exa_company_research_service import get_exa_company_research_service
from sales_agents.service import SalesAgentService
from voice_pipeline.core.models import VisitorCompanyContext
from .daytona_launch import (
    WidgetDaytonaLaunchConfigResponse,
    WidgetDaytonaLaunchOptions,
    WidgetDaytonaLaunchRequest,
    WidgetDaytonaLaunchResponse,
    daytona_demo_bypass_active,
    ensure_daytona_widget_organization_allowed,
    ensure_daytona_widget_launch_configured,
    hobbes_widget_launch_config_response,
    launch_hobbes_widget_sandbox_deduped,
    launch_widget_recipe_sandbox_deduped,
    widget_daytona_launch_enabled,
    widget_recipe_launch_config_response,
)
from .gemini_live_prompts import (
    BROWSER_READY_INTERACTION_LINE,
    is_widget_acknowledgement_text,
    widget_company_context_update_prompt,
    widget_gemini_live_instructions,
    widget_manual_page_guidance_prompt,
    widget_startup_greeting,
)
from .service import widget_service

# Create router
router = APIRouter(prefix="/api/widget", tags=["Widget"])
logger = logging.getLogger(__name__)

# Response models
class WidgetConfigResponse(BaseModel):
    """Response model for widget configuration."""
    display_id: Optional[str] = None
    primary_color: Optional[str] = None
    header_message: Optional[str] = None
    subheader_message: Optional[str] = None
    issues_enabled: Optional[bool] = None
    visibility_conditions: Optional[Dict[str, Any]] = None
    advanced_visibility: Optional[Dict[str, Any]] = None
    theme: Optional[str] = None
    enable_highlight: Optional[bool] = None
    support_email: Optional[str] = None
    platform_resources: Optional[Dict[str, Any]] = None
    keyboard_shortcut: Optional[Dict[str, Any]] = None
    font_family: Optional[str] = None
    default_layout_mode: Optional[str] = None
    selected_voice: Optional[str] = None
    resources_enabled: Optional[bool] = None
    onboarding_enabled: Optional[bool] = None
    onboarding_steps: Optional[list] = None
    onboarding_auto_start: Optional[bool] = None
    onboarding_enable_highlight: Optional[bool] = None


def _widget_gemini_live_enabled() -> bool:
    return widget_daytona_launch_enabled()


def _widget_company_research_grace_seconds() -> float:
    try:
        return max(
            0.0,
            min(3.0, float(os.getenv("WIDGET_GEMINI_COMPANY_RESEARCH_GRACE_SECONDS", "1.2"))),
        )
    except ValueError:
        return 1.2


def _domain_from_email(email: str) -> str | None:
    normalized = (email or "").strip().lower()
    match = re.fullmatch(r"[^@\s]+@([^@\s]+\.[^@\s]+)", normalized)
    if not match:
        return None
    return match.group(1).strip().lower()


async def _validated_widget_research_domain(email: str) -> str | None:
    domain = _domain_from_email(email)
    if not domain:
        return None
    try:
        from email_checker.service import validate_email

        result = await asyncio.wait_for(validate_email(email.strip().lower()), timeout=5.0)
    except Exception as exc:
        logger.warning("Widget Gemini company research skipped; email validation failed for %s: %s", domain, exc)
        return None

    if (
        not result.syntax_valid
        or not result.domain_valid
        or result.is_disposable
        or result.is_personal
        or not result.is_corporate
    ):
        logger.info("Widget Gemini company research skipped for non-corporate domain=%s", domain)
        return None
    return (result.corporate_domain or domain).strip().lower()


def _visitor_company_context_from_exa_result(domain: str, result: dict[str, Any]) -> VisitorCompanyContext:
    return VisitorCompanyContext(
        company_name=str(result.get("company_name") or "Unknown"),
        what_they_do=str(result.get("what_they_do") or "Not specified"),
        who_they_sell_to=str(result.get("who_they_sell_to") or "Not specified"),
        industry=str(result.get("industry") or "Not specified"),
        primary_users=result.get("primary_users"),
        product_type=result.get("product_type"),
        domain=domain,
        research_successful=True,
    )


async def _research_widget_visitor_company_context(email: str) -> VisitorCompanyContext | None:
    domain = await _validated_widget_research_domain(email)
    if not domain:
        return None
    start = asyncio.get_running_loop().time()
    try:
        exa_research = get_exa_company_research_service()
        result = await asyncio.to_thread(exa_research.research_company_from_domain, domain)
    except Exception as exc:
        logger.warning("Widget Gemini Exa company research failed for %s: %s", domain, exc)
        return None
    if not result:
        logger.info("Widget Gemini Exa company research returned no context for %s", domain)
        return None
    elapsed_ms = int((asyncio.get_running_loop().time() - start) * 1000)
    logger.info("Widget Gemini Exa company research succeeded for %s (%dms)", domain, elapsed_ms)
    return _visitor_company_context_from_exa_result(domain, result)


def _collapse_adjacent_repeated_widget_phrases(text: str) -> str:
    words = re.sub(r"\s+", " ", text).strip().split()
    if len(words) < 4:
        return " ".join(words)

    changed = True
    while changed:
        changed = False
        collapsed: list[str] = []
        index = 0
        while index < len(words):
            removed_repeat = False
            max_phrase_words = min(24, (len(words) - index) // 2)
            for phrase_words in range(max_phrase_words, 1, -1):
                phrase = words[index : index + phrase_words]
                repeated = words[index + phrase_words : index + (phrase_words * 2)]
                if phrase == repeated:
                    collapsed.extend(phrase)
                    index += phrase_words * 2
                    changed = True
                    removed_repeat = True
                    break
            if not removed_repeat:
                collapsed.append(words[index])
                index += 1
        words = collapsed

    return " ".join(words)


def _merge_widget_gemini_incremental_text(previous: str, next_text: str) -> str:
    clean_previous = re.sub(r"\s+", " ", previous).strip()
    clean_next = re.sub(r"\s+", " ", next_text).strip()
    if not clean_previous:
        return _collapse_adjacent_repeated_widget_phrases(clean_next)
    if not clean_next:
        return clean_previous
    if (
        clean_previous == clean_next
        or clean_previous.endswith(clean_next)
        or clean_next in clean_previous
    ):
        return clean_previous
    if clean_next.startswith(clean_previous):
        return clean_next

    previous_words = clean_previous.split()
    next_words = clean_next.split()
    max_overlap = min(len(previous_words), len(next_words), 40)
    for overlap in range(max_overlap, 0, -1):
        if previous_words[-overlap:] == next_words[:overlap]:
            return _collapse_adjacent_repeated_widget_phrases(
                " ".join(previous_words + next_words[overlap:])
            )

    # Gemini Live output transcription can resend a revised phrase that starts
    # inside the recent transcript. Treat that as a replacement from that phrase
    # forward instead of appending another copy.
    max_prefix = min(len(next_words), 24)
    search_start = max(0, len(previous_words) - 120)
    for prefix_length in range(max_prefix, 2, -1):
        prefix = next_words[:prefix_length]
        for start in range(len(previous_words) - prefix_length, search_start - 1, -1):
            if previous_words[start : start + prefix_length] == prefix:
                return _collapse_adjacent_repeated_widget_phrases(
                    " ".join(previous_words[:start] + next_words)
                )

    return _collapse_adjacent_repeated_widget_phrases(f"{clean_previous} {clean_next}")


async def _send_widget_gemini_tool_unavailable(gemini_session: Any, function_call: Any, reason: str) -> None:
    from google.genai import types

    await gemini_session.send_tool_response(
        function_responses=types.FunctionResponse(
            id=function_call.id,
            name=str(function_call.name or ""),
            response={
                "ok": False,
                "error": "browser_not_ready",
                "message": reason,
            },
        )
    )


@router.websocket("/gemini/live")
async def connect_widget_gemini_live(
    websocket: WebSocket,
    organization_id: str = Query(..., min_length=1),
    lead_email: str = Query("", min_length=0),
    lead_name: str = Query("", min_length=0),
    company_name: str = Query("", min_length=0),
    browser_visible: bool = Query(False),
    model: str = Query("", min_length=0),
):
    await websocket.accept()
    from daytona_demo.gemini_live import (
        GeminiLiveNarrationGate,
        INTERNAL_NARRATION_DIRECTIVE_GUARD,
        defer_gemini_browser_tool_call,
        handle_gemini_browser_tool_call,
        gemini_live_display_text,
        remote_browser_gemini_live_model,
        remote_browser_gemini_tools,
        send_gemini_live_event,
        send_gemini_live_text_turn,
    )

    if not _widget_gemini_live_enabled():
        await send_gemini_live_event(
            websocket,
            "error",
            {"message": "Widget Gemini Live is not enabled."},
        )
        await websocket.close(code=1008)
        return

    api_key = os.getenv("GEMINI_API_KEY", "").strip() or os.getenv("GOOGLE_API_KEY", "").strip()
    if not api_key:
        await send_gemini_live_event(
            websocket,
            "error",
            {"message": "GEMINI_API_KEY or GOOGLE_API_KEY is required for widget Gemini Live."},
        )
        await websocket.close(code=1011)
        return

    from google import genai

    client = genai.Client(api_key=api_key)
    gemini_model = model.strip() or remote_browser_gemini_live_model()
    browser_session: Any | None = None
    browser_sandbox_id = ""
    browser_session_id = ""
    active_goal_text = ""
    latest_user_message = ""
    latest_agent_response = ""
    latest_agent_response_narration_id = ""
    last_suggested_agent_response = ""
    suggestion_request_id = 0
    conversation_history: list[str] = []
    action_history: list[dict[str, Any]] = []
    waiting_for_audio_goal_transcript = False
    pending_pre_browser_text = ""
    startup_greeting_sent = False
    visitor_company_context: VisitorCompanyContext | None = None
    visitor_context_sent_to_model = False
    visitor_research_task: asyncio.Task[VisitorCompanyContext | None] | None = (
        asyncio.create_task(_research_widget_visitor_company_context(lead_email.strip()))
        if lead_email.strip()
        else None
    )
    page_guidance_signature: tuple[str, str] | None = None
    page_guidance_in_flight = False
    suppress_model_output_until = 0.0
    narration_gate = GeminiLiveNarrationGate(websocket)
    widget_live_tasks: set[asyncio.Task[None]] = set()
    gemini_max_actions = max(1, min(12, int(os.getenv("GEMINI_LIVE_BROWSER_MAX_ACTIONS", "8"))))
    config = {
        "response_modalities": ["AUDIO"],
        "system_instruction": widget_gemini_live_instructions(
            organization_id=organization_id,
            lead_email=lead_email.strip() or None,
            lead_name=lead_name.strip() or None,
            company_name=company_name.strip() or None,
        ),
        "input_audio_transcription": {},
        "output_audio_transcription": {},
        "tools": remote_browser_gemini_tools(),
    }

    async def resolve_visitor_company_context(timeout_seconds: float = 0.0) -> VisitorCompanyContext | None:
        nonlocal visitor_company_context
        if visitor_company_context is not None:
            return visitor_company_context
        if visitor_research_task is None:
            return None
        try:
            if timeout_seconds > 0:
                visitor_company_context = await asyncio.wait_for(
                    asyncio.shield(visitor_research_task),
                    timeout=timeout_seconds,
                )
            elif visitor_research_task.done():
                visitor_company_context = visitor_research_task.result()
            else:
                return None
        except asyncio.TimeoutError:
            return None
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Widget Gemini company context task failed")
            visitor_company_context = None
        return visitor_company_context

    async def send_visitor_company_context_if_ready(
        gemini_session: Any,
        *,
        timeout_seconds: float = 0.0,
    ) -> VisitorCompanyContext | None:
        nonlocal visitor_context_sent_to_model
        context = await resolve_visitor_company_context(timeout_seconds)
        if context is None or visitor_context_sent_to_model:
            return context
        prompt = widget_company_context_update_prompt(context)
        if prompt:
            await send_gemini_live_text_turn(gemini_session, prompt)
            visitor_context_sent_to_model = True
        return context

    async def bind_browser(payload: dict[str, Any]) -> str:
        nonlocal browser_session, browser_sandbox_id, browser_session_id, active_goal_text
        sandbox_id = str(payload.get("sandbox_id") or "").strip()
        session_id = str(payload.get("session_id") or "").strip()
        payload_org_id = str(payload.get("organization_id") or organization_id).strip()
        stream_mode = str(payload.get("stream_mode") or "webrtc").strip()
        if not sandbox_id or not session_id:
            raise ValueError("browser_ready requires sandbox_id and session_id.")
        if payload_org_id != organization_id:
            raise ValueError("Browser session organization does not match widget organization.")

        sandbox = await daytona_demo_service.describe_sandbox(sandbox_id)
        sandbox_org_id = sandbox.labels.get(LABEL_ORGANIZATION_ID) or sandbox.organization_id
        if sandbox_org_id != organization_id:
            raise ValueError("Sandbox not found for this organization.")

        browser_session = await remote_browser_store.get(
            session_id=session_id,
            sandbox_id=sandbox_id,
            organization_id=organization_id,
        )
        browser_sandbox_id = sandbox_id
        browser_session_id = session_id
        action_history.clear()
        active_goal_text = ""
        return stream_mode

    def start_widget_live_task(coro: Any) -> None:
        task = asyncio.create_task(coro)
        widget_live_tasks.add(task)

        def _discard_task(done_task: asyncio.Task[None]) -> None:
            widget_live_tasks.discard(done_task)
            with contextlib.suppress(asyncio.CancelledError):
                exc = done_task.exception()
                if isinstance(exc, WebSocketDisconnect):
                    return
                if exc:
                    logger.error(
                        "Widget Gemini Live background task failed",
                        exc_info=(type(exc), exc, exc.__traceback__),
                    )

        task.add_done_callback(_discard_task)

    def merge_incremental_text(previous: str, next_text: str) -> str:
        return _merge_widget_gemini_incremental_text(previous, next_text)

    def current_output_narration_id() -> str:
        nonlocal latest_agent_response_narration_id
        current_narration_id = narration_gate.current_speech_id()
        if current_narration_id:
            latest_agent_response_narration_id = current_narration_id
        elif not latest_agent_response_narration_id:
            latest_agent_response_narration_id = str(uuid4())
        return latest_agent_response_narration_id

    async def current_suggestion_context() -> dict[str, Any]:
        current_content: dict[str, Any] = {}
        if browser_session is not None:
            with contextlib.suppress(Exception):
                observation = await _gemini_browser_observation(browser_session, max_candidates=16)
                page_context = observation.get("page_context") if isinstance(observation.get("page_context"), dict) else {}
                current_content = {
                    "type": "browser_page",
                    "title": str(observation.get("title") or page_context.get("route_label") or "Live product page"),
                    "description": _gemini_compact_observation_for_prompt(observation)[:1200],
                    "playlist_group": str(page_context.get("route_hint") or ""),
                }
        return {
            "company_name": company_name.strip() or "the product",
            "visitor_company": (
                visitor_company_context.company_name
                if visitor_company_context and visitor_company_context.company_name
                else ""
            ),
            "current_content": current_content,
            "shown_content": [],
        }

    async def generate_follow_up_suggestions(agent_response: str, request_id: int) -> None:
        if request_id != suggestion_request_id:
            return
        clean_response = re.sub(r"\s+", " ", agent_response).strip()
        if len(clean_response) < 8:
            return
        try:
            from voice_pipeline.services.suggestions import get_suggestion_service

            service = get_suggestion_service()
            if not service.client:
                return
            suggestions = await service.generate_suggestions(
                user_message=latest_user_message,
                agent_response=clean_response,
                recent_transcript="\n".join(conversation_history[-10:]),
                available_content=await current_suggestion_context(),
            )
            if request_id != suggestion_request_id:
                return
            if suggestions:
                await send_gemini_live_event(
                    websocket,
                    "follow_up_suggestions",
                    {"suggestions": suggestions[:3]},
                )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Widget Gemini Live suggestion generation failed")

    async def speak_browser_ready(gemini_session: Any, *, stream_mode: str) -> None:
        nonlocal latest_agent_response, latest_agent_response_narration_id, pending_pre_browser_text
        ready_text = BROWSER_READY_INTERACTION_LINE
        narration_id = str(uuid4())
        latest_agent_response = ""
        latest_agent_response_narration_id = narration_id
        await send_gemini_live_event(
            websocket,
            "browser_ready",
            {
                "narration_id": narration_id,
                "text": ready_text,
                "sandbox_id": browser_sandbox_id,
                "session_id": browser_session_id,
                "organization_id": organization_id,
                "stream_mode": stream_mode,
                "user_visible": True,
                "x": round(browser_session.width * 0.5) if browser_session is not None else None,
                "y": round(browser_session.height * 0.42) if browser_session is not None else None,
            },
        )
        if browser_session is not None:
            await send_gemini_live_event(
                websocket,
                "browser_cursor",
                {
                    "x": round(browser_session.width * 0.5),
                    "y": round(browser_session.height * 0.42),
                    "label": "Hobbes browser",
                    "rationale": "Initial visible cursor position after the shared browser becomes ready.",
                },
            )
        await narration_gate.speak_and_wait(
            gemini_session,
            narration_id=narration_id,
            narration_prompt=(
                f"{INTERNAL_NARRATION_DIRECTIVE_GUARD}\n"
                "Say only this browser-ready sentence to the user. "
                "Do not add anything else and do not ask a question.\n"
                f"Final spoken sentence: {ready_text}"
            ),
        )
        queued_goal = pending_pre_browser_text.strip()
        if queued_goal:
            pending_pre_browser_text = ""
            await _send_browser_goal(gemini_session, queued_goal)

    async def speak_startup_greeting(gemini_session: Any) -> None:
        nonlocal latest_agent_response, latest_agent_response_narration_id, visitor_context_sent_to_model
        context = await resolve_visitor_company_context(_widget_company_research_grace_seconds())
        greeting_text = widget_startup_greeting(context)
        context_update = widget_company_context_update_prompt(context) if context else ""
        if context_update:
            visitor_context_sent_to_model = True
        narration_id = str(uuid4())
        latest_agent_response = ""
        latest_agent_response_narration_id = narration_id
        await send_gemini_live_event(
            websocket,
            "gemini_narration_started",
            {
                "narration_id": narration_id,
                "phase": "startup",
                "step_index": None,
                "text": greeting_text,
            },
        )
        await narration_gate.speak_and_wait(
            gemini_session,
            narration_id=narration_id,
            narration_prompt=(
                f"{context_update}\n\n" if context_update else ""
            ) + (
                f"{INTERNAL_NARRATION_DIRECTIVE_GUARD}\n"
                "Say only this startup greeting to the user. Do not call browser tools.\n"
                f"Final spoken sentence: {greeting_text}"
            ),
        )

    async def guide_user_browser_click(gemini_session: Any, payload: dict[str, Any]) -> None:
        nonlocal latest_agent_response, latest_agent_response_narration_id, page_guidance_signature, page_guidance_in_flight
        if browser_session is None:
            return

        page_guidance_in_flight = True
        narration_id = str(uuid4())
        latest_agent_response = ""
        latest_agent_response_narration_id = narration_id
        try:
            await asyncio.sleep(0.75)
            observation = await _gemini_browser_observation(browser_session, max_candidates=36)
            page_context = observation.get("page_context") if isinstance(observation.get("page_context"), dict) else {}
            route_hint = str(page_context.get("route_hint") or "current_page")
            current_signature = (
                str(observation.get("path") or observation.get("url") or ""),
                route_hint,
            )
            repeated_page = page_guidance_signature == current_signature
            page_guidance_signature = current_signature
            await send_gemini_live_event(
                websocket,
                "browser_user_guidance_started",
                {
                    "narration_id": narration_id,
                    "phase": "user_page_guidance",
                    "action_type": str(payload.get("action_type") or "click"),
                    "route_hint": route_hint,
                    "message": "Reading this page.",
                },
            )
            await send_gemini_live_event(
                websocket,
                "status",
                {
                    "kind": "working",
                    "phase": "user_page_guidance",
                    "message": "Reading this page.",
                },
            )
            await narration_gate.speak_and_wait(
                gemini_session,
                narration_id=narration_id,
                narration_prompt=widget_manual_page_guidance_prompt(
                    repeated_page=repeated_page,
                    observation_text=_gemini_compact_observation_for_prompt(observation),
                ),
                timeout_seconds=10.0,
                playback_timeout_seconds=20.0,
            )
            await send_gemini_live_event(
                websocket,
                "browser_user_guidance_finished",
                {
                    "narration_id": narration_id,
                    "phase": "user_page_guidance",
                    "route_hint": route_hint,
                },
            )
        finally:
            page_guidance_in_flight = False

    async def interrupt_current_turn(*, reason: str) -> None:
        nonlocal latest_agent_response, latest_agent_response_narration_id, page_guidance_in_flight, suggestion_request_id
        suggestion_request_id += 1
        latest_agent_response = ""
        latest_agent_response_narration_id = ""
        await narration_gate.cancel(reason=reason)
        current_task = asyncio.current_task()
        tasks_to_cancel = [
            task
            for task in list(widget_live_tasks)
            if task is not current_task and not task.done()
        ]
        if tasks_to_cancel:
            logger.info("Widget Gemini Live interrupt canceling %s task(s): reason=%s", len(tasks_to_cancel), reason)
            for task in tasks_to_cancel:
                task.cancel()
            with contextlib.suppress(Exception):
                await asyncio.wait(tasks_to_cancel, timeout=0.8)
            page_guidance_in_flight = False

    def _default_browser_walkthrough_goal() -> str:
        return (
            "Run a concise standard Hobbes product walkthrough from the current screen. "
            "Use browser tools, start by observing the current page, then show one useful next page at a time. "
            "Do not speak pseudo-commands like 'Hobbes, go to...' and do not claim a navigation before a tool confirms it."
        )

    async def _send_browser_goal(gemini_session: Any, goal_text: str) -> None:
        nonlocal active_goal_text, latest_user_message, latest_agent_response, latest_agent_response_narration_id
        clean_goal = goal_text.strip()
        if not clean_goal:
            return
        await send_visitor_company_context_if_ready(gemini_session)
        active_goal_text = clean_goal
        latest_user_message = clean_goal
        latest_agent_response = ""
        latest_agent_response_narration_id = str(uuid4())
        action_history.clear()
        logger.info("Widget Gemini Live browser goal: %s", clean_goal[:240])
        await send_gemini_live_text_turn(gemini_session, clean_goal)

    async def _send_pre_browser_reply(gemini_session: Any, text: str) -> None:
        nonlocal latest_agent_response, latest_agent_response_narration_id
        clean_text = text.strip()
        if not clean_text:
            return
        await send_visitor_company_context_if_ready(gemini_session)
        if is_widget_acknowledgement_text(clean_text):
            return
        latest_agent_response = ""
        narration_id = str(uuid4())
        latest_agent_response_narration_id = narration_id
        await narration_gate.speak_and_wait(
            gemini_session,
            narration_id=narration_id,
            narration_prompt=(
                "The Hobbes browser is still starting and browser tools are not available yet.\n"
                f"The user said: {clean_text}\n\n"
                "Reply naturally in one short sentence. Do not call browser tools. "
                "If the user asked to see or demo something in the product, acknowledge that you will show it once the sandbox is ready."
            ),
            timeout_seconds=8.0,
            playback_timeout_seconds=18.0,
            post_wait_seconds=0.1,
        )

    async def receive_from_widget(gemini_session: Any) -> None:
        nonlocal active_goal_text, latest_user_message, startup_greeting_sent, waiting_for_audio_goal_transcript, pending_pre_browser_text, suppress_model_output_until
        audio_chunk_count = 0
        streaming_audio_active = False
        while True:
            try:
                payload = await websocket.receive_json()
                event_type = str(payload.get("type") or "")
                if event_type == "audio_ready":
                    logger.info("Widget Gemini Live event: audio_ready browser_visible=%s", browser_visible)
                    if not browser_visible and not startup_greeting_sent:
                        startup_greeting_sent = True
                        start_widget_live_task(speak_startup_greeting(gemini_session))
                elif event_type == "browser_ready":
                    logger.info("Widget Gemini Live event: browser_ready")
                    startup_greeting_sent = True
                    stream_mode = await bind_browser(payload)
                    start_widget_live_task(speak_browser_ready(gemini_session, stream_mode=stream_mode))
                elif event_type == "text":
                    text = str(payload.get("text") or "").strip()
                    if not text:
                        continue
                    if browser_session is None:
                        if not is_widget_acknowledgement_text(text):
                            pending_pre_browser_text = text
                        logger.info("Widget Gemini Live queued pre-browser text until browser_ready: %s", text[:240])
                        latest_user_message = text
                        conversation_history.append(f"User: {text}")
                        await interrupt_current_turn(reason="pre_browser_user_text")
                        start_widget_live_task(_send_pre_browser_reply(gemini_session, text))
                        continue
                    latest_user_message = text
                    conversation_history.append(f"User: {text}")
                    await interrupt_current_turn(reason="user_text")
                    if is_widget_acknowledgement_text(text):
                        goal_text = pending_pre_browser_text or active_goal_text
                        pending_pre_browser_text = ""
                        await _send_browser_goal(
                            gemini_session,
                            goal_text or _default_browser_walkthrough_goal(),
                        )
                    else:
                        pending_pre_browser_text = ""
                        await _send_browser_goal(gemini_session, text)
                elif event_type == "browser_user_action":
                    action_type = str(payload.get("action_type") or payload.get("input_type") or "").strip()
                    if browser_session is None or action_type != "click":
                        continue
                    await interrupt_current_turn(reason="browser_user_action")
                    start_widget_live_task(guide_user_browser_click(gemini_session, payload))
                elif event_type == "audio":
                    data = payload.get("data")
                    if not isinstance(data, str) or not data:
                        continue
                    decoded_audio = base64.b64decode(data)
                    if not decoded_audio:
                        continue
                    if audio_chunk_count == 0:
                        await interrupt_current_turn(reason="user_audio")
                        suppress_model_output_until = time.monotonic() + 8.0
                        await send_visitor_company_context_if_ready(gemini_session)
                        streaming_audio_active = True
                    audio_chunk_count += 1
                    from google.genai import types

                    await gemini_session.send_realtime_input(
                        audio=types.Blob(
                            data=decoded_audio,
                            mimeType=str(payload.get("mime_type") or "audio/pcm;rate=16000"),
                        )
                    )
                elif event_type == "audio_end":
                    if audio_chunk_count == 0 and not streaming_audio_active:
                        continue
                    await gemini_session.send_realtime_input(audio_stream_end=True)
                    audio_chunk_count = 0
                    streaming_audio_active = False
                    suppress_model_output_until = 0.0
                    waiting_for_audio_goal_transcript = browser_session is not None
                elif event_type == "observe":
                    await send_gemini_live_text_turn(
                        gemini_session,
                        (
                            "The widget requested an update. "
                            "If the browser is ready and page context is needed, call observe_browser."
                        ),
                    )
                elif event_type == "narration_playback_finished":
                    narration_id = str(payload.get("narration_id") or "").strip()
                    if narration_id:
                        await narration_gate.note_playback_finished(narration_id)
                elif event_type == "interrupt":
                    logger.info("Widget Gemini Live event: interrupt")
                    if bool(payload.get("expect_audio")):
                        suppress_model_output_until = time.monotonic() + 8.0
                    await interrupt_current_turn(reason="user_interrupt")
                elif event_type == "close":
                    break
            except WebSocketDisconnect:
                logger.info("Widget Gemini Live websocket disconnected")
                break
            except Exception as exc:
                logger.exception("Widget Gemini Live receive/send failed")
                with contextlib.suppress(Exception):
                    await send_gemini_live_event(
                        websocket,
                        "error",
                        {"message": str(exc)},
                    )

    try:
        async with client.aio.live.connect(model=gemini_model, config=config) as gemini_session:
            await send_gemini_live_event(
                websocket,
                "ready",
                {
                    "model": gemini_model,
                    "input_audio_format": "audio/pcm;rate=16000",
                    "output_audio_format": "audio/pcm;rate=24000",
                    "browser_bound": False,
                },
            )
            widget_task = asyncio.create_task(receive_from_widget(gemini_session))
            while not widget_task.done():
                async for message in gemini_session.receive():
                    if message.server_content:
                        nonlocal_turn_finished = False
                        content = message.server_content
                        suppress_model_output = time.monotonic() < suppress_model_output_until
                        if content.input_transcription and getattr(content.input_transcription, "text", None):
                            transcript_text = str(content.input_transcription.text or "").strip()
                            if (
                                transcript_text
                                and browser_session is not None
                                and waiting_for_audio_goal_transcript
                            ):
                                if not is_widget_acknowledgement_text(transcript_text):
                                    active_goal_text = transcript_text
                                    latest_user_message = transcript_text
                                    conversation_history.append(f"User: {transcript_text}")
                                    action_history.clear()
                                waiting_for_audio_goal_transcript = False
                            await send_gemini_live_event(
                                websocket,
                                "input_transcript",
                                {"text": content.input_transcription.text},
                            )
                        if (
                            not suppress_model_output
                            and content.output_transcription
                            and getattr(content.output_transcription, "text", None)
                        ):
                            display_text = gemini_live_display_text(content.output_transcription.text)
                            if display_text:
                                current_narration_id = current_output_narration_id()
                                latest_agent_response = merge_incremental_text(latest_agent_response, display_text)
                                streaming_agent_response = re.sub(r"\s+", " ", latest_agent_response).strip()
                                await send_gemini_live_event(
                                    websocket,
                                    "output_transcript",
                                    {
                                        "narration_id": current_narration_id,
                                        "text": streaming_agent_response or display_text,
                                        "is_final": False,
                                    },
                                )
                        if not suppress_model_output:
                            model_turn = content.model_turn
                            parts = model_turn.parts if model_turn and model_turn.parts else []
                            for part in parts:
                                display_text = gemini_live_display_text(part.text)
                                if display_text:
                                    current_narration_id = current_output_narration_id()
                                    latest_agent_response = merge_incremental_text(latest_agent_response, display_text)
                                    narration_gate.note_model_output()
                                    await send_gemini_live_event(websocket, "text", {"text": display_text})
                                inline_data = part.inline_data
                                if inline_data and inline_data.data:
                                    mime_type = getattr(inline_data, "mime_type", None) or getattr(
                                        inline_data,
                                        "mimeType",
                                        None,
                                    ) or "audio/pcm;rate=24000"
                                    if mime_type.startswith("audio/"):
                                        narration_gate.note_model_output()
                                        await send_gemini_live_event(
                                            websocket,
                                            "audio",
                                            {
                                                "narration_id": narration_gate.current_speech_id() or current_output_narration_id(),
                                                "mime_type": mime_type,
                                                "data": base64.b64encode(inline_data.data).decode("ascii"),
                                            },
                                        )
                            await narration_gate.note_server_content(gemini_session, content)
                        nonlocal_turn_finished = (
                            getattr(content, "turn_complete", False)
                            or getattr(content, "generation_complete", False)
                            or getattr(content, "waiting_for_input", False)
                        )
                        if not suppress_model_output and nonlocal_turn_finished and latest_agent_response:
                            clean_agent_response = re.sub(r"\s+", " ", latest_agent_response).strip()
                            if clean_agent_response:
                                await send_gemini_live_event(
                                    websocket,
                                    "output_transcript",
                                    {
                                        "narration_id": latest_agent_response_narration_id or current_output_narration_id(),
                                        "text": clean_agent_response,
                                        "is_final": True,
                                    },
                                )
                                if clean_agent_response != last_suggested_agent_response:
                                    conversation_history.append(f"Assistant: {clean_agent_response}")
                                    last_suggested_agent_response = clean_agent_response
                                    suggestion_request_id += 1
                                    start_widget_live_task(
                                        generate_follow_up_suggestions(
                                            clean_agent_response,
                                            suggestion_request_id,
                                        )
                                    )
                            latest_agent_response = ""
                            latest_agent_response_narration_id = ""
                    if message.tool_call:
                        for function_call in message.tool_call.function_calls or []:
                            if time.monotonic() < suppress_model_output_until:
                                await defer_gemini_browser_tool_call(
                                    gemini_session,
                                    function_call,
                                    "The user is speaking and interrupted the previous turn. Wait for the new user input.",
                                )
                                continue
                            if browser_session is None:
                                await _send_widget_gemini_tool_unavailable(
                                    gemini_session,
                                    function_call,
                                    "The Daytona browser is still starting. Continue discovery until browser_ready arrives.",
                                )
                                continue
                            if await narration_gate.browser_tools_paused():
                                logger.info(
                                    "Widget Gemini Live deferred tool during narration: name=%s",
                                    str(function_call.name or ""),
                                )
                                await defer_gemini_browser_tool_call(
                                    gemini_session,
                                    function_call,
                                    (
                                        "Narration is still in progress. Wait for the continuation turn before "
                                        "calling the next browser tool."
                                    ),
                                )
                                continue
                            await handle_gemini_browser_tool_call(
                                websocket=websocket,
                                gemini_session=gemini_session,
                                browser_session=browser_session,
                                function_call=function_call,
                                active_goal=active_goal_text,
                                action_history=action_history,
                                max_actions=gemini_max_actions,
                                narration_gate=narration_gate,
                            )
            widget_task.cancel()
            for task in list(widget_live_tasks):
                task.cancel()
    except WebSocketDisconnect:
        return
    except Exception as exc:
        logger.exception("Widget Gemini Live bridge failed")
        with contextlib.suppress(Exception):
            await send_gemini_live_event(websocket, "error", {"message": str(exc)})
            await websocket.close(code=1011)
    finally:
        if visitor_research_task is not None and not visitor_research_task.done():
            visitor_research_task.cancel()


@router.get("/onboarding/demo-steps")
async def get_demo_onboarding_steps():
    """
    Get demo onboarding steps for testing.
    This endpoint provides a sample onboarding flow for testing the onboarding system.

    Returns:
        dict: Demo onboarding configuration with steps
    """
    return {
        "onboarding_enabled": True,
        "onboarding_auto_start": True,
        "onboarding_enable_highlight": False,
        "onboarding_steps": [
            {
                "id": "1",
                "title": "Open Settings",
                "description": "Click on Settings in the sidebar to configure your app",
                "text_hint": "Settings",
                "success_event": None,
                "metadata": {}
            },
            {
                "id": "2",
                "title": "Open Integrations Dropdown",
                "description": "Click on the Slack tag that appears in the Integrations field. The Integrations section is below App Icon. Look for a tag/chip that says 'Slack' with an X button next to it.",
                "text_hint": "Slack",
                "success_event": None,
                "enable_polling": True,
                "polling_interval_ms": 500,
                "polling_timeout_ms": 5000,
                "metadata": {}
            },
            {
                "id": "3",
                "title": "Select Gmail Integration",
                "description": "Select Gmail from the integrations dropdown",
                "text_hint": "Gmail",
                "success_event": None,
                "enable_polling": True,
                "polling_interval_ms": 500,
                "polling_timeout_ms": 5000,
                "metadata": {}
            },
            {
                "id": "4",
                "title": "Save Settings",
                "description": "Click the Save button to apply your changes",
                "text_hint": "Save",
                "success_event": None,
                "metadata": {}
            },
        ]
    }


@router.post("/daytona/hobbes/launch", response_model=WidgetDaytonaLaunchResponse)
async def launch_hobbes_widget_sandbox(
    request: WidgetDaytonaLaunchRequest,
    session: AsyncSession = Depends(get_session),
):
    """Start the Hobbes Daytona sandbox for the public widget.

    This is intentionally narrower than the authenticated Daytona admin API:
    it only launches the Hobbes recipe, validates that the organization has a
    public widget config, and dedupes concurrent in-flight requests by organization.
    """

    await _validate_widget_daytona_launch_request(request, session=session)
    try:
        return await launch_hobbes_widget_sandbox_deduped(request)
    except DaytonaSandboxError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc


@router.post("/daytona/recipes/{recipe_id}/launch", response_model=WidgetDaytonaLaunchResponse)
async def launch_widget_recipe_sandbox(
    recipe_id: str,
    request: WidgetDaytonaLaunchOptions,
    session: AsyncSession = Depends(get_session),
):
    """Start a registered Daytona recipe sandbox for the public widget."""

    await _validate_widget_daytona_launch_request(request, session=session)
    try:
        return await launch_widget_recipe_sandbox_deduped(
            recipe_id=recipe_id,
            request=request,
        )
    except CustomerDemoRecipeNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except DaytonaSandboxError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc


async def _validate_widget_daytona_launch_request(
    request: WidgetDaytonaLaunchOptions,
    *,
    session: AsyncSession,
) -> None:
    ensure_daytona_widget_launch_configured()
    try:
        organization_id = UUID(request.organization_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid organization ID format",
        ) from exc
    ensure_daytona_widget_organization_allowed(str(organization_id))

    if not daytona_demo_bypass_active():
        sales_agent_service = SalesAgentService(session)
        widget_config = await sales_agent_service.get_widget_config(organization_id)
        if widget_config is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Widget config not found for this organization",
            )


@router.get("/daytona/hobbes/launch-config", response_model=WidgetDaytonaLaunchConfigResponse)
async def get_hobbes_widget_launch_config():
    """Return non-secret launch strategy details for the public widget startup UI."""

    return hobbes_widget_launch_config_response()


@router.get("/daytona/recipes/{recipe_id}/launch-config", response_model=WidgetDaytonaLaunchConfigResponse)
async def get_widget_recipe_launch_config(recipe_id: str):
    """Return non-secret launch strategy details for a registered widget recipe."""

    try:
        return widget_recipe_launch_config_response(recipe_id)
    except CustomerDemoRecipeNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc


@router.get("/assets/{asset_name}")
async def get_widget_asset(asset_name: str):
    """
    Serve widget static assets (favicon, logos, etc.).


    Args:
        asset_name: Name of the asset file (e.g., 'favicon.png', 'hobbes-logo.png')

    Returns:
        FileResponse: The requested asset file

    Raises:
        HTTPException: 404 if asset not found
    """
    try:
        # Call widget service to get asset
        return await widget_service.get_widget_asset(asset_name)

    except FileNotFoundError:
        raise HTTPException(status_code=404, detail=f"Asset not found: {asset_name}")
    except Exception as e:
        print(f"Error serving widget asset: {e}")
        raise HTTPException(status_code=500, detail="Internal server error")
