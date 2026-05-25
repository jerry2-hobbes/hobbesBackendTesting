"""Screenshot-first Daytona demo runner.

The model reasons from pixels and proposes coordinate tools. DOM candidates are
only used as secondary grounding before the browser executor acts.
"""

from __future__ import annotations

import json
import math
import os
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError, field_validator

from .agent import AgentDecision, AgentMode, _candidate_from_element, _normalize_text
from .browser_observation import hobbes_demo_tracks_for_prompt
from .model_planner import (
    _extract_json_object,
    _extract_response_text,
    _get_openai_client,
    _get_planner_semaphore,
    build_model_input,
    build_page_model,
    logger,
    screenshot_data_url,
)


# MVP note: manual remote-browser input supports more browser primitives than
# the visual agent currently exposes. Add hover_at, text/type, key, and drag as
# first-class visual tools before treating the agent as a complete browser actor.
VisualToolName = Literal["click_at", "point", "scroll", "wait", "finish"]
ScreenStateStatus = Literal["ready", "loading", "error", "empty", "unclear"]


class VisualToolCall(BaseModel):
    state: str | None = None
    visible_goal_status: str | None = None
    tool: VisualToolName
    x: int | None = Field(None, ge=0, le=100000)
    y: int | None = Field(None, ge=0, le=100000)
    direction: Literal["up", "down", "left", "right"] = "down"
    amount: int = Field(600, ge=1, le=5000)
    rationale: str
    narration: str
    expected_outcome: str | None = None
    confidence: float = Field(0.0, ge=0.0, le=1.0)
    done: bool = False

    @field_validator("tool", mode="before")
    @classmethod
    def _normalize_tool(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        normalized = value.strip().lower()
        aliases = {
            "click": "click_at",
            "tap": "click_at",
            "highlight": "point",
            "none": "finish",
            "done": "finish",
        }
        return aliases.get(normalized, normalized)

    @field_validator("direction", mode="before")
    @classmethod
    def _normalize_direction(cls, value: object) -> object:
        if value is None or (isinstance(value, str) and not value.strip()):
            return "down"
        return value

    @field_validator("amount", mode="before")
    @classmethod
    def _normalize_amount(cls, value: object) -> object:
        if value is None:
            return 600
        if isinstance(value, int | float) and value < 1:
            return 600
        return value


class VisualScreenStateAssessment(BaseModel):
    status: ScreenStateStatus
    summary: str
    evidence: str | None = None
    confidence: float = Field(0.0, ge=0.0, le=1.0)

    @field_validator("status", mode="before")
    @classmethod
    def _normalize_status(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        normalized = value.strip().lower()
        aliases = {
            "loaded": "ready",
            "complete": "ready",
            "done": "ready",
            "blank": "empty",
            "unknown": "unclear",
        }
        return aliases.get(normalized, normalized)


def visual_runner_enabled(planner_mode: str | None = None) -> bool:
    mode = (planner_mode or os.getenv("DAYTONA_DEMO_AGENT_PLANNER", "deterministic")).strip().lower()
    return mode in {"visual", "vision", "multimodal"} and bool(os.getenv("OPENAI_API_KEY", "").strip())


def _visual_max_output_tokens() -> int:
    try:
        return max(350, min(1400, int(os.getenv("DAYTONA_DEMO_AGENT_MAX_OUTPUT_TOKENS", "900"))))
    except ValueError:
        return 900


def _json_text_config() -> dict[str, Any]:
    return {
        "format": {"type": "json_object"},
        "verbosity": "low",
    }


def _screen_state_prompt(
    *,
    page_model: dict[str, Any],
    user_request: str,
    action_summary: dict[str, Any] | None,
) -> str:
    return "\n".join(
        [
            "You are assessing the current visual state of a live web app after a demo action.",
            "Use the screenshot as the source of truth. URL, title, text, and DOM metadata are secondary hints.",
            "Decide whether the screen is ready for a human demo narration.",
            "ready means meaningful app content is visible and stable enough to explain or interact with, even if minor background requests or small spinners exist.",
            "loading means the visible screen is dominated by loading, skeletons, blank content, or an intermediate transition.",
            "empty means the app frame is blank/white or contains no meaningful product content.",
            "error means a visible error/auth/blocking page prevents the requested demo from continuing.",
            "unclear means the screenshot is ambiguous.",
            "If the page has meaningful app content but the next expected flow content is not visible yet, classify the screen itself as ready; the planner should decide whether to wait or take another action.",
            "Do not mark loading solely because metadata mentions loading; require visible evidence in the screenshot.",
            "Return only JSON matching this shape:",
            json.dumps(
                {
                    "status": "ready|loading|error|empty|unclear",
                    "summary": "one sentence describing what the user is looking at",
                    "evidence": "brief visual evidence for the status",
                    "confidence": 0.0,
                }
            ),
            f"User request: {user_request}",
            f"Action just taken: {json.dumps(action_summary or {}, ensure_ascii=False)}",
            f"Page model: {json.dumps(page_model, ensure_ascii=False)}",
        ]
    )


async def assess_visual_screen_state(
    *,
    latest_event: dict[str, Any] | None,
    user_request: str,
    action_summary: dict[str, Any] | None = None,
) -> VisualScreenStateAssessment | None:
    if not screenshot_data_url(latest_event):
        return None

    client = _get_openai_client()
    if client is None:
        return None

    page_model = build_page_model(latest_event, max_candidates=24)
    prompt = _screen_state_prompt(
        page_model=page_model,
        user_request=user_request,
        action_summary=action_summary,
    )
    model = os.getenv("DAYTONA_DEMO_AGENT_MODEL", "gpt-5.5").strip() or "gpt-5.5"
    try:
        async with _get_planner_semaphore():
            response = await client.responses.create(
                model=model,
                input=build_model_input(prompt, latest_event=latest_event),
                max_output_tokens=360,
                text=_json_text_config(),
            )
    except Exception:
        logger.exception("Daytona demo visual screen-state assessment failed.")
        return None

    text = _extract_response_text(response)
    if not text:
        logger.warning("Daytona demo visual screen-state assessment returned no text.")
        return None
    try:
        return VisualScreenStateAssessment.model_validate(_extract_json_object(text))
    except (ValidationError, ValueError, json.JSONDecodeError):
        logger.exception("Daytona demo visual screen-state assessment returned invalid JSON: %s", text[:600])
        return None


def _visual_prompt(
    *,
    page_model: dict[str, Any],
    user_request: str,
    mode: AgentMode,
    policy: dict[str, Any] | None,
    feedback: list[dict[str, Any]],
    previous_steps: list[dict[str, Any]],
) -> str:
    return "\n".join(
        [
            "You are a closed-loop visual demo agent controlling a live web app.",
            "Use the screenshot as the primary source of truth for what the user sees.",
            "Use URL, title, text, and candidate metadata only as secondary grounding.",
            "Reason over the current screen state only. Do not follow a stale preplanned sequence.",
            "Choose exactly one next tool call. For multi-step requests, do only the best next visible step.",
            "For broad demo requests, first infer the buyer's evaluation goal. If the request is too vague to pick a track, use finish with a single concise discovery question and done=true.",
            "Discovery should be lightweight: ask what they most want to evaluate only when it changes the demo path. Do not ask the user to pick every page or click.",
            "Once a demo track is clear, own the walkthrough like an AE: choose the next high-value flow step, act, observe, then explain the business value of what changed.",
            "The narration field is spoken only when no browser action is selected, or after an action has completed. For action steps, keep narration as an after-action explanation, not a pre-click script.",
            "Do not use narration to merely restate the click. Avoid phrases like 'I will click'; explain the product context or user value.",
            "Canonical Hobbes demo tracks:",
            hobbes_demo_tracks_for_prompt(),
            "Coordinates are viewport pixels with origin at the top-left of the screenshot.",
            "Click the center of the visible target you intend to activate.",
            "Use point to visually indicate something without activating it.",
            "Use scroll only when the target is not visible or is partially obscured.",
            "Do not scroll when the requested item, row, card, link, or ordinal target is already visible.",
            "For ordinal requests, first identify the type of visible thing the user asked for, then count only matching visible rows/cards/buttons in screen order.",
            "In a table or list, ignore headers, nav links, filters, search boxes, and already-selected detail panels when counting ordinal items.",
            "If the user asks for a multi-step workflow, infer which subgoal is already satisfied from the current URL and screen before choosing the next action.",
            "If the same scroll direction was recently attempted and the target is still not found, reassess instead of repeating the scroll.",
            "Use wait if the page appears to be loading, changing, or if an expected flow state has not appeared immediately after navigation.",
            "Do not treat expected content as unavailable after a single observation following a click, route change, or loading state. Wait/re-observe first unless there is clear visible error evidence.",
            "Use finish only when the user's full request is satisfied against the latest screen and flow state.",
            "Never click destructive/account/billing/logout/submit/save/send actions unless policy allows them.",
            "Return only JSON matching this shape:",
            json.dumps(
                {
                    "state": "what page/state is visible right now",
                    "visible_goal_status": "whether the next goal target is visible, hidden, loading, or already satisfied",
                    "tool": "click_at|point|scroll|wait|finish",
                    "x": 0,
                    "y": 0,
                    "direction": "down",
                    "amount": 600,
                    "rationale": "why this is the correct next visual action",
                    "narration": "short user-facing narration",
                    "expected_outcome": "what should change after this call",
                    "confidence": 0.0,
                    "done": False,
                }
            ),
            f"Mode: {mode}",
            f"User request: {user_request}",
            f"Policy: {json.dumps(policy or {}, ensure_ascii=False)}",
            f"Tool feedback from rejected calls: {json.dumps(feedback, ensure_ascii=False)}",
            f"Recent closed-loop steps: {json.dumps(previous_steps[-6:], ensure_ascii=False)}",
            f"Page model: {json.dumps(page_model, ensure_ascii=False)}",
        ]
    )


async def call_visual_tool_planner(
    *,
    latest_event: dict[str, Any] | None,
    user_request: str,
    mode: AgentMode,
    policy: dict[str, Any] | None,
    max_candidates: int,
    feedback: list[dict[str, Any]] | None = None,
    previous_steps: list[dict[str, Any]] | None = None,
) -> VisualToolCall | None:
    if not screenshot_data_url(latest_event):
        return None

    client = _get_openai_client()
    if client is None:
        return None

    page_model = build_page_model(latest_event, max_candidates=max(30, max_candidates * 4))
    prompt = _visual_prompt(
        page_model=page_model,
        user_request=user_request,
        mode=mode,
        policy=policy,
        feedback=feedback or [],
        previous_steps=previous_steps or [],
    )
    model = os.getenv("DAYTONA_DEMO_AGENT_MODEL", "gpt-5.5").strip() or "gpt-5.5"
    try:
        async with _get_planner_semaphore():
            response = await client.responses.create(
                model=model,
                input=build_model_input(prompt, latest_event=latest_event),
                max_output_tokens=_visual_max_output_tokens(),
                text=_json_text_config(),
            )
    except Exception:
        logger.exception("Daytona demo visual planner request failed.")
        return None

    text = _extract_response_text(response)
    if not text:
        logger.warning("Daytona demo visual planner returned no text.")
        return None
    try:
        return VisualToolCall.model_validate(_extract_json_object(text))
    except (ValidationError, ValueError, json.JSONDecodeError):
        logger.exception("Daytona demo visual planner returned invalid JSON: %s", text[:600])
        return None


def visual_planner_requested(planner_mode: str | None = None) -> bool:
    mode = (planner_mode or os.getenv("DAYTONA_DEMO_AGENT_PLANNER", "deterministic")).strip().lower()
    return mode in {"visual", "vision", "multimodal"}


def visual_unavailable_decision(
    *,
    latest_event: dict[str, Any] | None,
    reason: str,
) -> AgentDecision:
    has_screenshot = bool(screenshot_data_url(latest_event))
    return AgentDecision(
        observation="The visual agent could not produce a live screen action.",
        rationale=(
            "Visual mode is authoritative for this run, so the agent will not fall back "
            "to deterministic DOM targeting. "
            f"Reason: {reason}."
        ),
        narration="I need a fresh visual read of the page before taking another action.",
        candidates=[],
        selected_command=None,
        safety={
            "blocked": True,
            "reason": reason,
            "has_screenshot": has_screenshot,
            "target_resolution": {
                "planner": "visual",
                "intent": "visual_decision_unavailable",
                "has_screenshot": has_screenshot,
            },
        },
        target_resolution={
            "planner": "visual",
            "intent": "visual_decision_unavailable",
            "has_screenshot": has_screenshot,
        },
    )


def _viewport_size(latest_event: dict[str, Any] | None) -> tuple[int | None, int | None]:
    viewport = (latest_event or {}).get("viewport") or {}
    width = viewport.get("width")
    height = viewport.get("height")
    return (int(width) if isinstance(width, int | float) else None, int(height) if isinstance(height, int | float) else None)


def _screenshot_size(latest_event: dict[str, Any] | None) -> tuple[int | None, int | None]:
    screenshot = (latest_event or {}).get("screenshot") or {}
    if not isinstance(screenshot, dict):
        return None, None
    width = screenshot.get("width")
    height = screenshot.get("height")
    return (int(width) if isinstance(width, int | float) else None, int(height) if isinstance(height, int | float) else None)


def _screenshot_coordinate_space(latest_event: dict[str, Any] | None) -> str | None:
    screenshot = (latest_event or {}).get("screenshot") or {}
    if not isinstance(screenshot, dict):
        return None
    value = screenshot.get("coordinate_space")
    return str(value).strip() if value else None


def _normalize_visual_point(
    latest_event: dict[str, Any] | None,
    x: int,
    y: int,
) -> tuple[int, int, dict[str, Any], str | None]:
    viewport_width, viewport_height = _viewport_size(latest_event)
    screenshot_width, screenshot_height = _screenshot_size(latest_event)
    coordinate_space = _screenshot_coordinate_space(latest_event)
    metadata: dict[str, Any] = {
        "original_point": {"x": x, "y": y},
        "coordinate_space": coordinate_space,
        "screenshot_size": {"width": screenshot_width, "height": screenshot_height},
        "viewport_size": {"width": viewport_width, "height": viewport_height},
    }

    if coordinate_space not in {None, "browser-viewport"}:
        return x, y, metadata, "screenshot_coordinate_space_mismatch"

    if not screenshot_width or not screenshot_height or not viewport_width or not viewport_height:
        metadata["normalized_point"] = {"x": x, "y": y}
        return x, y, metadata, None

    if coordinate_space is None and abs(screenshot_width - viewport_width) <= 2 and abs(screenshot_height - viewport_height) <= 2:
        metadata["normalized_point"] = {"x": x, "y": y}
        return x, y, metadata, None

    if coordinate_space is None:
        return x, y, metadata, "screenshot_coordinate_space_missing"

    normalized_x = round(x * viewport_width / screenshot_width)
    normalized_y = round(y * viewport_height / screenshot_height)
    metadata["normalized_point"] = {"x": normalized_x, "y": normalized_y}
    metadata["scale"] = {
        "x": viewport_width / screenshot_width,
        "y": viewport_height / screenshot_height,
    }
    return normalized_x, normalized_y, metadata, None


def _point_in_viewport(latest_event: dict[str, Any] | None, x: int, y: int) -> bool:
    width, height = _viewport_size(latest_event)
    if width is None or height is None:
        return True
    return 0 <= x <= width and 0 <= y <= height


def _point_in_bounds(element: dict[str, Any], x: int, y: int) -> bool:
    bounds = element.get("bounds") or {}
    left = int(bounds.get("x") or 0)
    top = int(bounds.get("y") or 0)
    width = int(bounds.get("width") or 0)
    height = int(bounds.get("height") or 0)
    return width > 0 and height > 0 and left <= x <= left + width and top <= y <= top + height


def _area(element: dict[str, Any]) -> int:
    bounds = element.get("bounds") or {}
    return max(1, int(bounds.get("width") or 0) * int(bounds.get("height") or 0))


def _center_point(element: dict[str, Any]) -> dict[str, int]:
    bounds = element.get("bounds") or {}
    left = int(bounds.get("x") or 0)
    top = int(bounds.get("y") or 0)
    width = int(bounds.get("width") or 0)
    height = int(bounds.get("height") or 0)
    return {
        "x": left + max(1, width) // 2,
        "y": top + max(1, height) // 2,
    }


def _safe_point_in_element(element: dict[str, Any], x: int, y: int) -> dict[str, int]:
    bounds = element.get("bounds") or {}
    left = int(bounds.get("x") or 0)
    top = int(bounds.get("y") or 0)
    width = int(bounds.get("width") or 0)
    height = int(bounds.get("height") or 0)
    if width <= 0 or height <= 0:
        return {"x": x, "y": y}

    inset_x = min(12, max(1, width // 4))
    inset_y = min(12, max(1, height // 4))
    min_x = left + inset_x
    max_x = left + max(inset_x, width - inset_x)
    min_y = top + inset_y
    max_y = top + max(inset_y, height - inset_y)
    return {
        "x": max(min_x, min(max_x, x)),
        "y": max(min_y, min(max_y, y)),
    }


def _ground_element_at_point(latest_event: dict[str, Any] | None, x: int, y: int) -> dict[str, Any] | None:
    elements = [
        element
        for element in (latest_event or {}).get("interactive_elements") or []
        if isinstance(element, dict)
        and element.get("element_id")
        and element.get("visible", True)
        and _point_in_bounds(element, x, y)
    ]
    if not elements:
        return None
    return sorted(elements, key=_area)[0]


def _element_center(element: dict[str, Any]) -> tuple[float, float]:
    bounds = element.get("bounds") or {}
    left = float(bounds.get("x") or 0)
    top = float(bounds.get("y") or 0)
    width = float(bounds.get("width") or 0)
    height = float(bounds.get("height") or 0)
    return left + max(1.0, width) / 2, top + max(1.0, height) / 2


def _nearest_ground_element(
    latest_event: dict[str, Any] | None,
    x: int,
    y: int,
    *,
    max_distance: float = 96.0,
) -> dict[str, Any] | None:
    candidates = [
        element
        for element in (latest_event or {}).get("interactive_elements") or []
        if isinstance(element, dict)
        and element.get("element_id")
        and element.get("visible", True)
        and (element.get("bounds") or {}).get("width")
        and (element.get("bounds") or {}).get("height")
    ]
    if not candidates:
        return None
    nearest = min(
        candidates,
        key=lambda element: math.dist((x, y), _element_center(element)),
    )
    return nearest if math.dist((x, y), _element_center(nearest)) <= max_distance else None


def _visual_candidates(
    latest_event: dict[str, Any] | None,
    *,
    allow_submit: bool,
    allow_sensitive: bool,
    policy: dict[str, Any] | None,
    max_candidates: int,
) -> list[dict[str, Any]]:
    return [
        _candidate_from_element(
            element,
            goal_tokens=set(),
            allow_submit=allow_submit,
            allow_sensitive=allow_sensitive,
            penalize_unsafe_click=True,
            policy=policy,
        )
        for element in (latest_event or {}).get("interactive_elements") or []
        if isinstance(element, dict) and element.get("element_id") and element.get("visible", True)
    ][:max_candidates]


def decision_from_visual_tool_call(
    *,
    latest_event: dict[str, Any] | None,
    tool_call: VisualToolCall,
    mode: AgentMode,
    allow_submit: bool,
    allow_sensitive: bool,
    policy: dict[str, Any] | None,
    max_candidates: int,
) -> AgentDecision:
    latest_event = latest_event or {}
    title = _normalize_text(latest_event.get("title")) or "Untitled page"
    path = _normalize_text(latest_event.get("path")) or "/"
    observation = f'Viewing "{title}" at {path} with screenshot-first visual context.'
    candidates = _visual_candidates(
        latest_event,
        allow_submit=allow_submit,
        allow_sensitive=allow_sensitive,
        policy=policy,
        max_candidates=max_candidates,
    )
    target_resolution = {
        "planner": "visual",
        "intent": "coordinate_tool",
        "tool": tool_call.tool,
        "point": {"x": tool_call.x, "y": tool_call.y},
        "state": tool_call.state,
        "visible_goal_status": tool_call.visible_goal_status,
        "expected_outcome": tool_call.expected_outcome,
        "confidence": tool_call.confidence,
        "continue": not tool_call.done,
    }
    allowed_actions = set((policy or {}).get("allowed_actions") or ["highlight", "scroll", "click"])
    action_for_tool = {
        "click_at": "click",
        "point": "point",
        "scroll": "scroll",
    }.get(tool_call.tool)
    if action_for_tool == "point" and not ({"point", "highlight"} & allowed_actions):
        return AgentDecision(
            observation=observation,
            rationale='The visual planner proposed "point", but policy does not allow pointing/highlighting.',
            narration="I will not point at that area because it is outside the approved demo policy.",
            candidates=candidates,
            selected_command=None,
            safety={"blocked": True, "reason": "tool_action_not_allowed", "target_resolution": target_resolution},
            target_resolution=target_resolution,
        )
    if action_for_tool == "click" and not ({"click", "click_at"} & allowed_actions):
        return AgentDecision(
            observation=observation,
            rationale='The visual planner proposed "click_at", but policy does not allow clicks.',
            narration="I will not click because this demo policy does not allow it.",
            candidates=candidates,
            selected_command=None,
            safety={"blocked": True, "reason": "tool_action_not_allowed", "target_resolution": target_resolution},
            target_resolution=target_resolution,
        )
    if action_for_tool == "scroll" and "scroll" not in allowed_actions:
        return AgentDecision(
            observation=observation,
            rationale='The visual planner proposed "scroll", but policy does not allow scrolling.',
            narration="I will not scroll because this demo policy does not allow it.",
            candidates=candidates,
            selected_command=None,
            safety={"blocked": True, "reason": "tool_action_not_allowed", "target_resolution": target_resolution},
            target_resolution=target_resolution,
        )

    if tool_call.tool in {"click_at", "point"}:
        if tool_call.x is None or tool_call.y is None:
            return AgentDecision(
                observation=observation,
                rationale="The visual planner proposed a coordinate action without x/y coordinates.",
                narration="I need a precise point before I can act.",
                candidates=candidates,
                selected_command=None,
                safety={"blocked": True, "reason": "coordinate_missing", "target_resolution": target_resolution},
                target_resolution=target_resolution,
            )
        action_x, action_y, coordinate_metadata, coordinate_error = _normalize_visual_point(
            latest_event,
            tool_call.x,
            tool_call.y,
        )
        target_resolution["coordinate_metadata"] = coordinate_metadata
        if coordinate_error:
            return AgentDecision(
                observation=observation,
                rationale=(
                    "The visual planner proposed coordinates from a screenshot that is not known to match "
                    "the live browser viewport."
                ),
                narration="I need a viewport-aligned screenshot before clicking so I do not press the wrong item.",
                candidates=candidates,
                selected_command=None,
                safety={"blocked": True, "reason": coordinate_error, "target_resolution": target_resolution},
                target_resolution=target_resolution,
            )
        if not _point_in_viewport(latest_event, action_x, action_y):
            return AgentDecision(
                observation=observation,
                rationale="The visual planner proposed coordinates outside the current viewport.",
                narration="I will re-check the page before acting because that point is off screen.",
                candidates=candidates,
                selected_command=None,
                safety={"blocked": True, "reason": "coordinate_out_of_viewport", "target_resolution": target_resolution},
                target_resolution=target_resolution,
            )
    else:
        action_x = tool_call.x
        action_y = tool_call.y

    if tool_call.tool == "click_at":
        grounded = _ground_element_at_point(latest_event, action_x or 0, action_y or 0)
        grounding_mode = "direct"
        if grounded is None:
            grounded = _nearest_ground_element(latest_event, action_x or 0, action_y or 0)
            grounding_mode = "nearest"
        target_resolution["grounded_element_id"] = (grounded or {}).get("element_id")
        target_resolution["grounding_mode"] = grounding_mode if grounded else None
        if grounded is None:
            if tool_call.confidence >= 0.75:
                target_resolution["grounding_mode"] = "raw_coordinate"
                return AgentDecision(
                    observation=observation,
                    rationale=(
                        f"{tool_call.rationale} The coordinate did not match a known interactive element, "
                        "so I will use the high-confidence visual coordinate directly."
                    ),
                    narration=tool_call.narration,
                    candidates=candidates,
                    selected_command={
                        "type": "click_at",
                        "x": action_x,
                        "y": action_y,
                    },
                    safety={
                        "blocked": False,
                        "mode": mode,
                        "reason": "high_confidence_raw_coordinate",
                        "target_resolution": target_resolution,
                    },
                    target_resolution=target_resolution,
                )
            return AgentDecision(
                observation=observation,
                rationale="The visual planner proposed a click that does not intersect a known interactive element.",
                narration="I can see the area, but I will not click it until it is grounded to an interactive target.",
                candidates=candidates,
                selected_command=None,
                safety={"blocked": True, "reason": "coordinate_not_grounded", "target_resolution": target_resolution},
                target_resolution=target_resolution,
            )
        target_safety = _candidate_from_element(
            grounded,
            goal_tokens=set(),
            allow_submit=allow_submit,
            allow_sensitive=allow_sensitive,
            penalize_unsafe_click=True,
            policy=policy,
        )["safety"]
        if not target_safety["safe_for_click"]:
            return AgentDecision(
                observation=observation,
                rationale=f"Safety policy rejected the visual click. Planner rationale: {tool_call.rationale}",
                narration="I can point this out, but I will not click it without approval.",
                candidates=candidates,
                selected_command=None,
                safety={
                    "blocked": True,
                    "reason": "coordinate_target_unsafe",
                    "selected_target_safety": target_safety,
                    "target_resolution": target_resolution,
                },
                target_resolution=target_resolution,
            )
        execution_point = _safe_point_in_element(grounded, action_x, action_y)
        target_resolution["execution_point"] = execution_point
        return AgentDecision(
            observation=observation,
            rationale=tool_call.rationale,
            narration=tool_call.narration,
            candidates=candidates,
            selected_command={
                "type": "click_at",
                "x": execution_point["x"],
                "y": execution_point["y"],
            },
            safety={
                "blocked": False,
                "mode": mode,
                "selected_target_safety": target_safety,
                "target_resolution": target_resolution,
            },
            target_resolution=target_resolution,
        )

    if tool_call.tool == "point":
        return AgentDecision(
            observation=observation,
            rationale=tool_call.rationale,
            narration=tool_call.narration,
            candidates=candidates,
            selected_command={"type": "point", "x": action_x, "y": action_y},
            safety={"blocked": False, "mode": mode, "target_resolution": target_resolution},
            target_resolution=target_resolution,
        )

    if tool_call.tool == "scroll":
        return AgentDecision(
            observation=observation,
            rationale=tool_call.rationale,
            narration=tool_call.narration,
            candidates=candidates,
            selected_command={"type": "scroll", "direction": tool_call.direction, "amount": tool_call.amount},
            safety={"blocked": False, "mode": mode, "target_resolution": target_resolution},
            target_resolution=target_resolution,
        )

    if tool_call.tool == "wait":
        return AgentDecision(
            observation=observation,
            rationale=tool_call.rationale,
            narration=tool_call.narration,
            candidates=candidates,
            selected_command={
                "type": "wait",
                "amount": max(500, min(5000, int(tool_call.amount or 1000))),
            },
            safety={
                "blocked": False,
                "reason": "wait",
                "mode": mode,
                "target_resolution": target_resolution,
            },
            target_resolution=target_resolution,
        )

    return AgentDecision(
        observation=observation,
        rationale=tool_call.rationale,
        narration=tool_call.narration,
        candidates=candidates,
        selected_command=None,
        safety={
            "blocked": False,
            "reason": "wait" if tool_call.tool == "wait" else "no_action",
            "mode": mode,
            "target_resolution": target_resolution,
        },
        target_resolution=target_resolution,
    )


async def plan_visual_agent_step(
    *,
    latest_event: dict[str, Any] | None,
    user_request: str,
    mode: AgentMode,
    max_candidates: int,
    allow_submit: bool,
    allow_sensitive: bool,
    policy: dict[str, Any] | None = None,
    max_revisions: int = 2,
    previous_steps: list[dict[str, Any]] | None = None,
) -> AgentDecision | None:
    feedback: list[dict[str, Any]] = []
    last_decision: AgentDecision | None = None
    for _ in range(max(1, max_revisions + 1)):
        tool_call = await call_visual_tool_planner(
            latest_event=latest_event,
            user_request=user_request,
            mode=mode,
            policy=policy,
            max_candidates=max_candidates,
            feedback=feedback,
            previous_steps=previous_steps or [],
        )
        if tool_call is None:
            return last_decision
        decision = decision_from_visual_tool_call(
            latest_event=latest_event,
            tool_call=tool_call,
            mode=mode,
            allow_submit=allow_submit,
            allow_sensitive=allow_sensitive,
            policy=policy,
            max_candidates=max_candidates,
        )
        last_decision = decision
        if not decision.safety.get("blocked") or decision.selected_command:
            return decision
        feedback.append(
            {
                "rejected_tool": tool_call.model_dump(mode="json"),
                "reason": decision.safety.get("reason"),
                "rationale": decision.rationale,
                "target_resolution": decision.target_resolution,
            }
        )
    return last_decision
