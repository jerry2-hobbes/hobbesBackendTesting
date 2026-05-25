"""Remote browser agent planning and execution helpers."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable
from io import BytesIO
from typing import Any, Literal

from PIL import Image

from .agent import AgentDecision, AgentMode, DemoObjective, plan_agent_step
from .agentic_demo_runner import agentic_runner_enabled, plan_agentic_agent_step
from .model_planner import model_planner_enabled, plan_model_agent_step
from .schemas import DaytonaRemoteBrowserAgentRunRequest, DaytonaRemoteBrowserAgentRunResponse
from .visual_demo_runner import (
    assess_visual_screen_state,
    plan_visual_agent_step,
    visual_planner_requested,
    visual_runner_enabled,
    visual_unavailable_decision,
)

logger = logging.getLogger(__name__)


def _remote_browser_input_verification(before_state: dict[str, Any], after_state: dict[str, Any]) -> dict[str, Any]:
    changed_fields = [
        key
        for key in ("url", "title", "readyState", "scrollX", "scrollY", "bodyTextLength")
        if before_state.get(key) != after_state.get(key)
    ]
    before_active = before_state.get("activeElement") if isinstance(before_state.get("activeElement"), dict) else {}
    after_active = after_state.get("activeElement") if isinstance(after_state.get("activeElement"), dict) else {}
    before_target = before_state.get("elementAtPoint") if isinstance(before_state.get("elementAtPoint"), dict) else {}
    after_target = after_state.get("elementAtPoint") if isinstance(after_state.get("elementAtPoint"), dict) else {}
    active_changed = before_active != after_active
    target_changed = before_target != after_target
    return {
        "changed": bool(changed_fields or active_changed or target_changed),
        "changed_fields": changed_fields,
        "active_element_changed": active_changed,
        "element_at_point_changed": target_changed,
        "before": {
            "url": before_state.get("url"),
            "ready_state": before_state.get("readyState"),
            "scroll_x": before_state.get("scrollX"),
            "scroll_y": before_state.get("scrollY"),
            "active_element": before_active,
            "element_at_point": before_target,
        },
        "after": {
            "url": after_state.get("url"),
            "ready_state": after_state.get("readyState"),
            "scroll_x": after_state.get("scrollX"),
            "scroll_y": after_state.get("scrollY"),
            "active_element": after_active,
            "element_at_point": after_target,
        },
    }


def _remote_page_settle_signature(state: dict[str, Any]) -> tuple[Any, ...]:
    return (
        state.get("url"),
        state.get("title"),
        state.get("readyState"),
        state.get("scrollX"),
        state.get("scrollY"),
        state.get("bodyTextLength"),
        state.get("interactiveCount"),
        state.get("loadingCount"),
    )


def _remote_image_fingerprint(image_bytes: bytes, *, size: int = 16) -> str:
    if not image_bytes:
        return ""
    with Image.open(BytesIO(image_bytes)) as image:
        grayscale = image.convert("L").resize((size, size), Image.Resampling.LANCZOS)
        pixels = list(grayscale.getdata())
    if not pixels:
        return ""
    average = sum(pixels) / len(pixels)
    bits = "".join("1" if pixel >= average else "0" for pixel in pixels)
    return f"{int(bits, 2):0{len(bits) // 4}x}"


def _remote_fingerprint_distance(left: str | None, right: str | None) -> int | None:
    if not left or not right:
        return None
    try:
        left_int = int(left, 16)
        right_int = int(right, 16)
    except ValueError:
        return None
    return (left_int ^ right_int).bit_count()


async def _wait_for_remote_visual_stability(
    *,
    session: Any,
    x: int = 0,
    y: int = 0,
    timeout_seconds: float = 1.45,
    interval_seconds: float = 0.16,
    max_hash_distance: int = 4,
) -> dict[str, Any]:
    started_at = time.perf_counter()
    last_state: dict[str, Any] | None = None
    last_fingerprint: str | None = None
    stable_samples = 0
    samples = 0
    distances: list[int] = []

    while time.perf_counter() - started_at < timeout_seconds:
        image_bytes, state = await asyncio.gather(
            session.screenshot_jpeg_bytes(quality=72),
            session.page_state(x=x, y=y),
        )
        samples += 1
        fingerprint = _remote_image_fingerprint(image_bytes)
        distance = _remote_fingerprint_distance(last_fingerprint, fingerprint)

        if distance is not None:
            distances.append(distance)
        if distance is not None and distance <= max_hash_distance:
            stable_samples += 1
        else:
            stable_samples = 0

        last_state = state
        last_fingerprint = fingerprint
        if stable_samples >= 1 and samples >= 3:
            return {
                "settled": True,
                "strategy": "visual_stability",
                "samples": samples,
                "elapsed_ms": round((time.perf_counter() - started_at) * 1000),
                "last_hash_distance": distance,
                "hash_distances": distances[-5:],
                "state": state,
            }
        await asyncio.sleep(interval_seconds)

    return {
        "settled": False,
        "strategy": "visual_stability",
        "samples": samples,
        "elapsed_ms": round((time.perf_counter() - started_at) * 1000),
        "last_hash_distance": distances[-1] if distances else None,
        "hash_distances": distances[-5:],
        "state": last_state or {},
    }


def _remote_browser_element_by_id(
    latest_event: dict[str, Any],
    target_id: str,
) -> dict[str, Any] | None:
    if not target_id:
        return None
    return next(
        (
            element
            for element in latest_event.get("interactive_elements") or []
            if isinstance(element, dict)
            and element.get("visible", True)
            and str(element.get("element_id") or "") == target_id
        ),
        None,
    )


def _remote_browser_element_center(element: dict[str, Any]) -> dict[str, int]:
    bounds = element.get("bounds") or {}
    left = int(bounds.get("x") or 0)
    top = int(bounds.get("y") or 0)
    width = max(1, int(bounds.get("width") or 1))
    height = max(1, int(bounds.get("height") or 1))
    return {"x": left + width // 2, "y": top + height // 2}


def _remote_browser_observation_summary(
    event: dict[str, Any],
    *,
    screen_state_assessment: dict[str, Any] | None = None,
) -> dict[str, Any]:
    viewport = event.get("viewport") if isinstance(event.get("viewport"), dict) else {}
    title = str(event.get("title") or "")
    visible_text = str(event.get("visible_text") or "")
    ready_state = str(event.get("ready_state") or "")
    interactive_count = len(event.get("interactive_elements") or [])
    meaningfully_loaded = bool(
        ready_state == "complete"
        and (title or visible_text or interactive_count > 0)
    )
    elements = [
        {
            "id": element.get("element_id"),
            "role": element.get("role"),
            "tag": element.get("tag"),
            "text": element.get("text"),
            "placeholder": element.get("placeholder"),
            "bounds": element.get("bounds"),
        }
        for element in (event.get("interactive_elements") or [])[:12]
        if isinstance(element, dict)
    ]
    assessed_status = str((screen_state_assessment or {}).get("status") or "")
    page_status = {
        "ready": "ready",
        "loading": "loading_or_empty",
        "empty": "loading_or_empty",
        "error": "error",
        "unclear": "unclear",
    }.get(assessed_status) or ("ready" if meaningfully_loaded else "loading_or_empty")
    return {
        "url": event.get("url"),
        "path": event.get("path"),
        "title": title,
        "ready_state": ready_state,
        "page_status": page_status,
        "screen_state_assessment": screen_state_assessment,
        "page_context": event.get("page_context") if isinstance(event.get("page_context"), dict) else {},
        "visible_text_preview": visible_text[:1600],
        "viewport": {
            "width": viewport.get("width"),
            "height": viewport.get("height"),
            "scroll_x": viewport.get("scroll_x"),
            "scroll_y": viewport.get("scroll_y"),
        },
        "interactive_count": interactive_count,
        "interactive_sample": elements,
    }


async def _assess_remote_post_action_screen(
    *,
    session: Any,
    latest_event: dict[str, Any],
    user_request: str,
    command: dict[str, Any],
    command_result: dict[str, Any] | None,
    max_attempts: int = 3,
) -> tuple[dict[str, Any], dict[str, Any] | None, int]:
    """Use the screenshot model, not DOM loading hints, to decide final demo readiness."""
    event = latest_event
    assessment: dict[str, Any] | None = None
    extra_observe_ms = 0
    action_summary = {
        "command": command,
        "command_result": command_result,
    }
    attempts = max(1, max_attempts)
    for attempt in range(attempts):
        assessed = await assess_visual_screen_state(
            latest_event=event,
            user_request=user_request,
            action_summary=action_summary,
        )
        assessment = assessed.model_dump(mode="json") if assessed else None
        status_value = str((assessment or {}).get("status") or "")
        confidence = float((assessment or {}).get("confidence") or 0.0)
        terminal_ready = status_value == "ready" and confidence >= 0.55
        terminal_error = status_value == "error" and confidence >= 0.65
        if terminal_ready or terminal_error or attempt >= attempts - 1:
            break
        started_at = time.perf_counter()
        await asyncio.sleep(0.35)
        event = await session.observe(quality=82)
        extra_observe_ms += round((time.perf_counter() - started_at) * 1000)
    return event, assessment, extra_observe_ms


async def _wait_for_remote_requested_target_ready(
    *,
    session,
    user_request: str,
    previous_event: dict[str, Any],
    timeout_seconds: float = 6.0,
) -> dict[str, Any]:
    deadline = asyncio.get_running_loop().time() + timeout_seconds
    latest_event = previous_event
    previous_signature = _page_state_signature(previous_event)

    while asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.5)
        latest_event = await session.observe(quality=82)
        target_resolution = resolve_user_target(
            latest_event=latest_event,
            user_request=user_request,
        )
        terminal_reason = _target_wait_terminal_reason(
            latest_event=latest_event,
            target_resolution=target_resolution,
        )
        if terminal_reason:
            return latest_event
        if _page_state_signature(latest_event) != previous_signature:
            previous_signature = _page_state_signature(latest_event)

    return latest_event


def _remote_missing_target_recovery_decision(
    *,
    latest_event: dict[str, Any],
    blocked_decision: AgentDecision,
    previous_steps: list[dict[str, Any]],
) -> AgentDecision | None:
    target_resolution = blocked_decision.target_resolution or blocked_decision.safety.get("target_resolution") or {}
    if target_resolution.get("candidate_count") != 0:
        return None
    del latest_event  # No longer pattern-matched; the model planner owns "is this empty" judgement.

    recent_scroll_recoveries = [
        step
        for step in previous_steps[-4:]
        if ((step.get("selected_command") or step.get("command") or {}) or {}).get("type") == "scroll"
        and ((step.get("safety") or {}).get("reason") == "missing_target_recovery")
    ]
    if len(recent_scroll_recoveries) >= 2:
        return None

    return AgentDecision(
        observation=blocked_decision.observation,
        rationale=(
            "The requested ordinal target was not visible yet. "
            "I will scroll and re-observe before deciding the target is unavailable."
        ),
        narration="I do not see the requested item yet, so I am checking further down the page.",
        candidates=blocked_decision.candidates,
        selected_command={"type": "scroll", "direction": "down", "amount": 700},
        safety={
            "blocked": False,
            "mode": "act",
            "reason": "missing_target_recovery",
            "target_resolution": target_resolution,
        },
        target_resolution={
            **target_resolution,
            "recovery": "scroll_down_before_blocking",
        },
    )


def _remote_ready_completion_decision(
    *,
    blocked_decision: AgentDecision,
    previous_steps: list[dict[str, Any]],
) -> AgentDecision | None:
    if not blocked_decision.safety.get("blocked"):
        return None
    if blocked_decision.safety.get("reason") != "visual_decision_unavailable":
        return None
    last_step = previous_steps[-1] if previous_steps else {}
    post_action_observation = last_step.get("post_action_observation")
    if not isinstance(post_action_observation, dict):
        return None
    assessment = post_action_observation.get("screen_state_assessment")
    if not isinstance(assessment, dict):
        return None
    if assessment.get("status") != "ready":
        return None
    summary = str(assessment.get("summary") or "").strip()
    return AgentDecision(
        observation=summary or blocked_decision.observation,
        rationale=(
            "The previous browser action produced a visually ready page. "
            "The next planner turn did not return usable JSON, so the run is completing from the verified screen state."
        ),
        narration=summary or "The requested view is now loaded.",
        candidates=blocked_decision.candidates,
        selected_command=None,
        safety={
            "blocked": False,
            "mode": "act",
            "reason": "ready_after_previous_action",
            "source_blocked_reason": blocked_decision.safety.get("reason"),
            "screen_state_assessment": assessment,
        },
        target_resolution={
            "planner": "visual",
            "intent": "completed_from_ready_screen_state",
            "screen_state_assessment": assessment,
        },
    )


def _remote_fast_key_name(raw_key: str) -> str | None:
    normalized = re.sub(r"\s+", " ", raw_key.strip().lower())
    return {
        "enter": "Enter",
        "return": "Enter",
        "escape": "Escape",
        "esc": "Escape",
        "tab": "Tab",
        "backspace": "Backspace",
        "delete": "Delete",
        "del": "Delete",
        "space": " ",
        "spacebar": " ",
        "up": "ArrowUp",
        "up arrow": "ArrowUp",
        "arrow up": "ArrowUp",
        "down": "ArrowDown",
        "down arrow": "ArrowDown",
        "arrow down": "ArrowDown",
        "left": "ArrowLeft",
        "left arrow": "ArrowLeft",
        "arrow left": "ArrowLeft",
        "right": "ArrowRight",
        "right arrow": "ArrowRight",
        "arrow right": "ArrowRight",
        "home": "Home",
        "end": "End",
        "page up": "PageUp",
        "pageup": "PageUp",
        "page down": "PageDown",
        "pagedown": "PageDown",
    }.get(normalized)


def _remote_fast_action_command(user_request: str, *, width: int, height: int) -> tuple[dict[str, Any], str] | None:
    text = re.sub(r"\s+", " ", user_request.strip())
    lowered = text.lower()

    scroll_match = re.fullmatch(
        r"(?:please\s+)?(?:scroll|move)(?:\s+the\s+page)?\s+(up|down|left|right)(?:\s+(?:a\s+)?(?:little|bit|more|page))?",
        lowered,
    )
    if scroll_match:
        direction = scroll_match.group(1)
        amount = 900 if "page" in lowered else 600
        return (
            {
                "type": "scroll",
                "direction": direction,
                "amount": amount,
                "x": width // 2,
                "y": height // 2,
            },
            f"Fast direct control: scroll {direction}.",
        )

    key_match = re.fullmatch(r"(?:please\s+)?(?:press|hit|tap)\s+(?:the\s+)?(.+?)(?:\s+key)?", lowered)
    if key_match:
        key = _remote_fast_key_name(key_match.group(1))
        if key:
            return (
                {
                    "type": "key",
                    "key": key,
                },
                f"Fast direct control: press {key_match.group(1)}.",
            )

    type_match = re.fullmatch(r"(?:please\s+)?(?:type|input|enter text)\s+(.+)", text, flags=re.IGNORECASE)
    if type_match:
        value = type_match.group(1).strip()
        if (value.startswith('"') and value.endswith('"')) or (value.startswith("'") and value.endswith("'")):
            value = value[1:-1]
        if value:
            return (
                {
                    "type": "key",
                    "key": "Text",
                    "text": value,
                },
                "Fast direct control: type text.",
            )

    return None


def _remote_agent_step_budget_for(user_request: str, requested_max_steps: int) -> int:
    if requested_max_steps > 1:
        return requested_max_steps

    normalized = re.sub(r"\s+", " ", user_request.strip().lower())
    if not normalized:
        return 1
    if re.match(r"^(please\s+)?(click|press|hit|tap|scroll|move|type|input|enter text|hover|point|refresh|go back)\b", normalized):
        return 1
    if re.search(
        r"\b(show|demo|demonstrate|walk through|walk me through|guide me through|take me through|explain|feature|how .+ works|i want to see|can i see|let me see)\b",
        normalized,
    ):
        return 4
    return 1


async def _execute_remote_fast_action(
    *,
    session: Any,
    user_request: str,
    organization_id: str,
    sandbox_id: str,
    session_id: str,
) -> DaytonaRemoteBrowserAgentRunResponse | None:
    parsed = _remote_fast_action_command(user_request, width=session.width, height=session.height)
    if parsed is None:
        return None

    command, rationale = parsed
    before_state = await session.page_state(x=int(command.get("x") or 0), y=int(command.get("y") or 0))
    command_type = str(command.get("type") or "")
    if command_type == "scroll":
        direction = str(command.get("direction") or "down")
        amount = int(command.get("amount") or 600)
        if direction in {"left", "right"}:
            # CDP wheel events support horizontal deltas, but our current session
            # primitive only forwards vertical scroll. Keep horizontal requests on
            # the visual lane until drag/wheel-x is implemented.
            return None
        delta = -amount if direction == "up" else amount
        command_result = await session.scroll(int(command["x"]), int(command["y"]), delta)
    elif command_type == "key":
        command_result = await session.key(str(command.get("key") or ""), command.get("text"))
    else:
        return None

    await asyncio.sleep(0.1)
    after_state = await session.page_state(x=int(command.get("x") or 0), y=int(command.get("y") or 0))
    command_result = {
        **command_result,
        "verification": _remote_browser_input_verification(before_state, after_state),
    }
    step = {
        "step_index": 1,
        "observation": "Handled as a low-latency direct browser control without visual model planning.",
        "rationale": rationale,
        "narration": "Done.",
        "observed_interactive_count": 0,
        "observed_interactive_sample": [],
        "selected_command": command,
        "command_result": command_result,
        "safety": {"blocked": False, "mode": "act", "reason": "fast_direct_control"},
        "target_resolution": {"strategy": "fast_direct_control"},
    }
    return DaytonaRemoteBrowserAgentRunResponse(
        sandbox_id=sandbox_id,
        organization_id=organization_id,
        session_id=session_id,
        status="completed",
        executed_steps=[step],
        next_step=step,
    )


RemoteAgentEventSink = Callable[[str, dict[str, Any]], Awaitable[None]]


async def _execute_remote_browser_agent_run(
    *,
    sandbox_id: str,
    session_id: str,
    request: DaytonaRemoteBrowserAgentRunRequest,
    session: Any,
    emit: RemoteAgentEventSink | None = None,
) -> DaytonaRemoteBrowserAgentRunResponse:
    policy = request.policy.model_dump(mode="json")
    run_started_at = time.perf_counter()

    if emit:
        await emit(
            "run_started",
            {
                "sandbox_id": sandbox_id,
                "organization_id": request.organization_id,
                "session_id": session_id,
                "user_request": request.user_request,
                "planner": request.planner,
                "mode": request.mode,
            },
        )

    if request.mode == "act":
        fast_response = await _execute_remote_fast_action(
            session=session,
            user_request=request.user_request,
            organization_id=request.organization_id,
            sandbox_id=sandbox_id,
            session_id=session_id,
        )
        if fast_response is not None:
            if emit:
                await emit("step_completed", fast_response.next_step or {})
                await emit(
                    "run_completed",
                    {
                        "status": fast_response.status,
                        "executed_step_count": len(fast_response.executed_steps),
                        "total_ms": round((time.perf_counter() - run_started_at) * 1000),
                        "response": fast_response.model_dump(mode="json"),
                    },
                )
            return fast_response

    executed_steps: list[dict[str, Any]] = []
    previous_steps = list(request.previous_steps)
    status_value: Literal["running", "completed", "blocked"] = "completed"
    effective_max_steps = _remote_agent_step_budget_for(
        request.user_request,
        requested_max_steps=request.max_steps,
    )

    for step_index in range(effective_max_steps):
        step_started_at = time.perf_counter()
        if emit:
            await emit(
                "step_started",
                {
                    "step_index": step_index + 1,
                    "effective_max_steps": effective_max_steps,
                    "user_request": request.user_request,
                },
            )
        latest_event = await session.observe(quality=82)
        observe_elapsed_ms = round((time.perf_counter() - step_started_at) * 1000)
        if emit:
            await emit(
                "observed",
                {
                    "step_index": step_index + 1,
                    "url": latest_event.get("url"),
                    "path": latest_event.get("path"),
                    "title": latest_event.get("title"),
                    "interactive_count": len(latest_event.get("interactive_elements") or []),
                    "observe_ms": observe_elapsed_ms,
                },
            )
        objective = DemoObjective(
            user_request=request.user_request,
            demo_goal=f"Use the remote browser to demo: {request.user_request}",
            success_criteria=[
                "The user sees the requested area or workflow in the controlled browser.",
                "The agent re-observes after each action and adapts to the current page.",
            ],
            plan_steps=[
                "Observe the current remote browser screenshot.",
                "Choose the next safe visible action.",
                "Execute the action in the same remote browser viewport.",
            ],
            objective=request.user_request,
            policy=policy,
        )
        decision = await _plan_next_demo_agent_decision(
            latest_event=latest_event,
            objective=objective,
            user_request=request.user_request,
            mode=request.mode,
            planner=request.planner,
            max_candidates=request.max_candidates,
            previous_steps=previous_steps[-6:],
        )
        planning_elapsed_ms = round((time.perf_counter() - step_started_at) * 1000) - observe_elapsed_ms
        if request.mode == "act" and _decision_should_wait_for_candidates(decision):
            latest_event = await _wait_for_remote_requested_target_ready(
                session=session,
                user_request=request.user_request,
                previous_event=latest_event,
            )
            decision = await _plan_next_demo_agent_decision(
                latest_event=latest_event,
                objective=objective,
                user_request=request.user_request,
                mode=request.mode,
                planner=request.planner,
                max_candidates=request.max_candidates,
                previous_steps=previous_steps[-6:],
            )
            if _decision_should_wait_for_candidates(decision):
                recovery_decision = _remote_missing_target_recovery_decision(
                    latest_event=latest_event,
                    blocked_decision=decision,
                    previous_steps=previous_steps,
                )
                if recovery_decision is not None:
                    decision = recovery_decision
        ready_completion_decision = _remote_ready_completion_decision(
            blocked_decision=decision,
            previous_steps=previous_steps,
        )
        if ready_completion_decision is not None:
            decision = ready_completion_decision
        planning_elapsed_ms = round((time.perf_counter() - step_started_at) * 1000) - observe_elapsed_ms
        command = decision.selected_command
        if emit:
            await emit(
                "action_planned",
                {
                    "step_index": step_index + 1,
                    "observation": decision.observation,
                    "rationale": decision.rationale,
                    "narration": decision.narration,
                    "selected_command": command,
                    "safety": decision.safety,
                    "target_resolution": decision.target_resolution,
                    "plan_ms": max(0, planning_elapsed_ms),
                },
            )
        command_result: dict[str, Any] | None = None
        command_started_at = time.perf_counter()
        settle_result: dict[str, Any] | None = None
        post_action_event: dict[str, Any] | None = None
        post_action_screen_assessment: dict[str, Any] | None = None
        post_action_observe_ms = 0
        post_action_assessment_ms = 0
        if command and request.mode == "act":
            command_type = command.get("type")
            started_command = dict(command)
            if command_type == "click":
                started_target = _remote_browser_element_by_id(latest_event, str(command.get("target_id") or ""))
                if started_target is not None:
                    started_command.update(_remote_browser_element_center(started_target))
            if emit:
                await emit(
                    "action_started",
                    {
                        "step_index": step_index + 1,
                        "command": started_command,
                        "narration": decision.narration,
                    },
                )
            if command_type == "click":
                target = _remote_browser_element_by_id(latest_event, str(command.get("target_id") or ""))
                if target is None:
                    command_result = {
                        "ok": False,
                        "type": "click",
                        "target_id": command.get("target_id"),
                        "error": "target_not_visible",
                    }
                else:
                    center = _remote_browser_element_center(target)
                    command_result = await session.smart_click(center["x"], center["y"])
                    command_result["target_id"] = command.get("target_id")
            elif command_type == "click_at":
                command_result = await session.click(int(command.get("x") or 0), int(command.get("y") or 0))
            elif command_type == "scroll":
                direction = str(command.get("direction") or "down")
                amount = int(command.get("amount") or 600)
                delta = -amount if direction == "up" else amount
                command_result = await session.scroll(session.width // 2, session.height // 2, delta)
            elif command_type == "point":
                command_result = {"ok": True, "type": "point", "x": command.get("x"), "y": command.get("y")}
            elif command_type == "wait":
                wait_ms = max(500, min(5000, int(command.get("amount") or 1000)))
                await asyncio.sleep(wait_ms / 1000)
                command_result = {"ok": True, "type": "wait", "elapsed_ms": wait_ms}
        command_elapsed_ms = round((time.perf_counter() - command_started_at) * 1000) if command else 0
        command_type_for_settle = str((command or {}).get("type") or "")
        if command_result and command_type_for_settle in {"click", "click_at", "scroll"}:
            if emit:
                await emit(
                    "page_wait_started",
                    {
                        "step_index": step_index + 1,
                        "command": command,
                        "reason": "Waiting for the page to finish updating after the browser action.",
                    },
                )
            settle_result = await _wait_for_remote_visual_stability(
                session=session,
                x=int((command or {}).get("x") or session.width // 2),
                y=int((command or {}).get("y") or session.height // 2),
            )
            if emit:
                await emit(
                    "page_settled",
                    {
                        "step_index": step_index + 1,
                        "settle_result": {
                            key: settle_result.get(key)
                            for key in (
                                "settled",
                                "strategy",
                                "samples",
                                "elapsed_ms",
                                "last_hash_distance",
                                "hash_distances",
                            )
                        },
                    },
                )
        if emit and command:
            await emit(
                "action_completed",
                {
                    "step_index": step_index + 1,
                    "command": command,
                    "command_result": command_result,
                    "settle_result": {
                        key: settle_result.get(key)
                        for key in (
                            "settled",
                            "strategy",
                            "samples",
                            "elapsed_ms",
                            "last_hash_distance",
                            "hash_distances",
                        )
                    } if settle_result else None,
                    "command_ms": command_elapsed_ms,
                },
            )
        if command and request.mode == "act":
            post_action_started_at = time.perf_counter()
            post_action_event = await session.observe(quality=82)
            post_action_observe_ms = round((time.perf_counter() - post_action_started_at) * 1000)
            if visual_runner_enabled(request.planner):
                assessment_started_at = time.perf_counter()
                post_action_event, post_action_screen_assessment, extra_observe_ms = await _assess_remote_post_action_screen(
                    session=session,
                    latest_event=post_action_event,
                    user_request=request.user_request,
                    command=command,
                    command_result=command_result,
                )
                post_action_assessment_ms = round((time.perf_counter() - assessment_started_at) * 1000)
                post_action_observe_ms += extra_observe_ms
            if emit:
                await emit(
                    "post_action_observed",
                    {
                        "step_index": step_index + 1,
                        "observe_ms": post_action_observe_ms,
                        "assessment_ms": post_action_assessment_ms,
                        **_remote_browser_observation_summary(
                            post_action_event,
                            screen_state_assessment=post_action_screen_assessment,
                        ),
                    },
                )

        step = {
            "step_index": step_index + 1,
            "observation": decision.observation,
            "rationale": decision.rationale,
            "narration": decision.narration,
            "observed_interactive_count": len(latest_event.get("interactive_elements") or []),
            "observed_interactive_sample": [
                {
                    "id": element.get("element_id"),
                    "role": element.get("role"),
                    "tag": element.get("tag"),
                    "text": element.get("text"),
                    "placeholder": element.get("placeholder"),
                    "bounds": element.get("bounds"),
                }
                for element in (latest_event.get("interactive_elements") or [])[:12]
                if isinstance(element, dict)
            ],
            "selected_command": command,
            "command_result": command_result,
            "settle_result": {
                key: settle_result.get(key)
                for key in (
                    "settled",
                    "strategy",
                    "samples",
                    "elapsed_ms",
                    "last_hash_distance",
                    "hash_distances",
                )
            } if settle_result else None,
            "post_action_observation": _remote_browser_observation_summary(
                post_action_event,
                screen_state_assessment=post_action_screen_assessment,
            )
            if post_action_event
            else None,
            "safety": decision.safety,
            "target_resolution": decision.target_resolution,
            "timing": {
                "observe_ms": observe_elapsed_ms,
                "plan_ms": max(0, planning_elapsed_ms),
                "command_ms": command_elapsed_ms,
                "settle_ms": int((settle_result or {}).get("elapsed_ms") or 0),
                "post_action_observe_ms": post_action_observe_ms,
                "post_action_assessment_ms": post_action_assessment_ms,
                "total_ms": round((time.perf_counter() - step_started_at) * 1000),
            },
        }
        executed_steps.append(step)
        previous_steps.append(step)
        if emit:
            await emit("step_completed", step)

        if decision.safety.get("blocked") and not command:
            status_value = "blocked"
            break
        if not command:
            status_value = "completed"
            break
        status_value = "running"
        if step_index < effective_max_steps - 1:
            command_type = str((command or {}).get("type") or "")
            page_settled = bool((settle_result or {}).get("settled"))
            wait_seconds = 0.02 if page_settled else 0.18 if command_type in {"click", "click_at"} else 0.05 if command_type == "scroll" else 0.02
            step["timing"]["post_action_wait_ms"] = round(wait_seconds * 1000)
            await asyncio.sleep(wait_seconds)

    if status_value == "running":
        status_value = "completed"

    response = DaytonaRemoteBrowserAgentRunResponse(
        sandbox_id=sandbox_id,
        organization_id=request.organization_id,
        session_id=session_id,
        status=status_value,
        executed_steps=executed_steps,
        next_step={
            **executed_steps[-1],
            "run_timing": {
                "total_ms": round((time.perf_counter() - run_started_at) * 1000),
                "effective_max_steps": effective_max_steps,
                "executed_step_count": len(executed_steps),
            },
        } if executed_steps else None,
    )
    if emit:
        await emit(
            "run_completed",
            {
                "status": response.status,
                "executed_step_count": len(response.executed_steps),
                "total_ms": round((time.perf_counter() - run_started_at) * 1000),
                "response": response.model_dump(mode="json"),
            },
        )
    return response


def _remote_agent_sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str, ensure_ascii=False)}\n\n"


def _target_wait_terminal_reason(
    *,
    latest_event: dict | None,
    target_resolution: dict | None,
) -> str | None:
    # Kept generic on purpose: we no longer pattern-match app-specific empty-state
    # strings ("no sessions yet", etc.). The wait loop only treats a resolved
    # target as terminal; everything else is left to the model planner.
    del latest_event
    if not target_resolution or target_resolution.get("resolved_target_id"):
        return "ready"
    return None


def _decision_should_wait_for_candidates(decision: AgentDecision) -> bool:
    target_resolution = decision.target_resolution or decision.safety.get("target_resolution") or {}
    return bool(
        decision.safety.get("blocked")
        and decision.safety.get("reason") == "explicit_target_not_found"
        and target_resolution.get("intent") == "target_ordinal_item"
        and target_resolution.get("candidate_count") == 0
    )


def _page_state_signature(event: dict | None) -> tuple[str, str, str, int]:
    event = event or {}
    return (
        str(event.get("url") or ""),
        str(event.get("path") or ""),
        str(event.get("visible_text") or "")[:500],
        len(event.get("interactive_elements") or []),
    )


async def _plan_next_demo_agent_decision(
    *,
    latest_event: dict | None,
    objective: DemoObjective,
    user_request: str,
    mode: AgentMode,
    planner: str,
    max_candidates: int,
    previous_steps: list[dict[str, Any]] | None = None,
) -> AgentDecision:
    """Plan one step with tool-style precedence.

    Hard facts from the page model, such as requested routes and ordinals, are
    resolved deterministically before any model planner can choose an action.
    The model planner is reserved for ambiguous judgement calls.
    """

    if visual_runner_enabled(planner):
        decision = await plan_visual_agent_step(
            latest_event=latest_event,
            user_request=user_request,
            mode=mode,
            max_candidates=max_candidates,
            allow_submit=bool(objective.policy.get("allow_submit")),
            allow_sensitive=bool(objective.policy.get("allow_sensitive")),
            policy=objective.policy,
            previous_steps=previous_steps or [],
        )
        if decision is not None:
            return decision
        return visual_unavailable_decision(
            latest_event=latest_event,
            reason="visual_decision_unavailable",
        )

    if visual_planner_requested(planner):
        return visual_unavailable_decision(
            latest_event=latest_event,
            reason="visual_planner_not_configured",
        )

    if agentic_runner_enabled(planner):
        decision = await plan_agentic_agent_step(
            latest_event=latest_event,
            user_request=user_request,
            mode=mode,
            max_candidates=max_candidates,
            allow_submit=bool(objective.policy.get("allow_submit")),
            allow_sensitive=bool(objective.policy.get("allow_sensitive")),
            policy=objective.policy,
            previous_steps=previous_steps or [],
        )
        if decision is not None:
            return decision

    if model_planner_enabled(planner):
        decision = await plan_model_agent_step(
            latest_event=latest_event,
            user_request=user_request,
            mode=mode,
            max_candidates=max_candidates,
            allow_submit=bool(objective.policy.get("allow_submit")),
            allow_sensitive=bool(objective.policy.get("allow_sensitive")),
            policy=objective.policy,
        )
        if decision is not None:
            return decision

    return plan_agent_step(
        latest_event=latest_event,
        objective=objective.objective,
        user_request=user_request,
        mode=mode,
        max_candidates=max_candidates,
        allow_submit=bool(objective.policy.get("allow_submit")),
        allow_sensitive=bool(objective.policy.get("allow_sensitive")),
        policy=objective.policy,
    )
