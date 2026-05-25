"""Model-backed planner boundary for Daytona demo agents.

The browser executor remains deterministic. This module only turns a generic
page observation into a structured proposed next action.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

from .agent import AgentDecision, AgentMode, _candidate_from_element, _normalize_text


ModelPlannerAction = Literal["click", "highlight", "scroll", "wait", "none"]
_EMAIL_PATTERN = re.compile(r"\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b")
_URL_EMAIL_PATTERN = re.compile(r"\b[\w.+-]+%40[\w.-]+\.[A-Za-z]{2,}\b", re.IGNORECASE)
_PHONE_PATTERN = re.compile(r"(?<!\d)(?:\+?1[\s.-]?)?(?:\(?\d{3}\)?[\s.-]?)\d{3}[\s.-]?\d{4}(?!\d)")
_UUID_PATTERN = re.compile(
    r"\b[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\b",
    re.IGNORECASE,
)


class ModelPlannerStep(BaseModel):
    action: ModelPlannerAction = "none"
    target_id: str | None = None
    direction: Literal["up", "down", "left", "right"] = "down"
    amount: int = Field(600, ge=1, le=5000)
    rationale: str
    narration: str
    confidence: float = Field(0.0, ge=0.0, le=1.0)
    wait_for: str | None = None
    done: bool = False


_OPENAI_CLIENT: Any | None = None
_PLANNER_SEMAPHORE: asyncio.Semaphore | None = None
logger = logging.getLogger(__name__)


def model_planner_configured() -> bool:
    return bool(os.getenv("OPENAI_API_KEY", "").strip())


def model_planner_enabled(planner_mode: str | None = None) -> bool:
    mode = (planner_mode or os.getenv("DAYTONA_DEMO_AGENT_PLANNER", "deterministic")).strip().lower()
    return mode in {"auto", "model", "llm"} and model_planner_configured()


def _get_openai_client() -> Any | None:
    global _OPENAI_CLIENT
    if _OPENAI_CLIENT is not None:
        return _OPENAI_CLIENT
    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not api_key:
        return None
    try:
        from openai import AsyncOpenAI
    except ImportError:
        return None
    _OPENAI_CLIENT = AsyncOpenAI(api_key=api_key, timeout=20.0)
    return _OPENAI_CLIENT


def _get_planner_semaphore() -> asyncio.Semaphore:
    global _PLANNER_SEMAPHORE
    if _PLANNER_SEMAPHORE is None:
        _PLANNER_SEMAPHORE = asyncio.Semaphore(4)
    return _PLANNER_SEMAPHORE


def _extract_response_text(response: object) -> str:
    output_text = getattr(response, "output_text", None)
    if isinstance(output_text, str) and output_text.strip():
        return output_text.strip()

    texts: list[str] = []
    for output_item in getattr(response, "output", []) or []:
        for content_item in getattr(output_item, "content", []) or []:
            text_value = getattr(content_item, "text", None)
            if isinstance(text_value, str) and text_value.strip():
                texts.append(text_value.strip())
    return "\n".join(texts).strip()


def _extract_json_object(text: str) -> dict[str, Any]:
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```(?:json)?", "", stripped).strip()
        stripped = re.sub(r"```$", "", stripped).strip()
    try:
        parsed = json.loads(stripped)
    except json.JSONDecodeError:
        start = stripped.find("{")
        end = stripped.rfind("}")
        if start < 0 or end < start:
            raise
        parsed = json.loads(stripped[start : end + 1])
    if not isinstance(parsed, dict):
        raise ValueError("Planner response must be a JSON object.")
    return parsed


def _redact_model_text(value: Any) -> str:
    text = _normalize_text(value)
    if not text:
        return ""
    text = _URL_EMAIL_PATTERN.sub("[email]", text)
    text = _EMAIL_PATTERN.sub("[email]", text)
    text = _PHONE_PATTERN.sub("[phone]", text)
    text = _UUID_PATTERN.sub("[id]", text)
    return text


def build_page_model(latest_event: dict[str, Any] | None, *, max_candidates: int = 80) -> dict[str, Any]:
    latest_event = latest_event or {}
    elements = [
        element
        for element in latest_event.get("interactive_elements") or []
        if isinstance(element, dict) and element.get("element_id") and element.get("visible", True)
    ]
    compact_elements = []
    for index, element in enumerate(elements[:max_candidates], start=1):
        compact_elements.append(
            {
                "order": index,
                "id": element.get("element_id"),
                "role": element.get("role"),
                "tag": element.get("tag"),
                "text": _redact_model_text(element.get("text"))[:240],
                "aria_label": _redact_model_text(element.get("aria_label"))[:160] or None,
                "placeholder": _redact_model_text(element.get("placeholder"))[:120] or None,
                "href": _redact_model_text(element.get("href"))[:240] or None,
                "nearby_text": _redact_model_text(element.get("nearby_text"))[:300] or None,
                "bounds": element.get("bounds"),
            }
        )
    screenshot = latest_event.get("screenshot")
    screenshot_summary = None
    if isinstance(screenshot, dict):
        screenshot_summary = {
            "available": bool(screenshot.get("data_url") or screenshot.get("url")),
            "mime_type": screenshot.get("mime_type"),
            "width": screenshot.get("width"),
            "height": screenshot.get("height"),
            "capture_mode": screenshot.get("capture_mode"),
            "coordinate_space": screenshot.get("coordinate_space"),
            "captured_at": screenshot.get("captured_at"),
        }
    return {
        "url": latest_event.get("url"),
        "path": latest_event.get("path"),
        "title": latest_event.get("title"),
        "visible_text": _redact_model_text(latest_event.get("visible_text"))[:2500],
        "viewport": latest_event.get("viewport"),
        "screenshot": screenshot_summary,
        "candidates": compact_elements,
    }


def screenshot_data_url(latest_event: dict[str, Any] | None) -> str | None:
    screenshot = (latest_event or {}).get("screenshot")
    if not isinstance(screenshot, dict):
        return None
    data_url = screenshot.get("data_url")
    if not isinstance(data_url, str) or not data_url.startswith("data:image/"):
        return None
    # Keep requests bounded; oversized screenshots should be downsampled before storage.
    if len(data_url) > 3_500_000:
        return None
    return data_url


def build_model_input(prompt: str, *, latest_event: dict[str, Any] | None) -> str | list[dict[str, Any]]:
    data_url = screenshot_data_url(latest_event)
    if not data_url:
        return prompt
    return [
        {
            "role": "user",
            "content": [
                {"type": "input_text", "text": prompt},
                {"type": "input_image", "image_url": data_url},
            ],
        }
    ]


def _planner_prompt(
    *,
    page_model: dict[str, Any],
    user_request: str,
    mode: AgentMode,
    policy: dict[str, Any] | None,
) -> str:
    policy = policy or {}
    return "\n".join(
        [
            "You are controlling a live web product demo like a careful human guide.",
            "Choose exactly one next action based only on the visible page model and candidate ids.",
            "Do not invent ids. If no safe/relevant action is visible, return action 'wait' or 'none'.",
            "Prefer visible order and visual layout over CSS/DOM assumptions.",
            "For multi-step requests, choose only the next step, not the whole plan.",
            "Never choose destructive/account/billing/logout/submit/save/send actions unless explicitly allowed by policy.",
            "Return only JSON matching this shape:",
            json.dumps(
                {
                    "action": "click|highlight|scroll|wait|none",
                    "target_id": "candidate id or null",
                    "direction": "down",
                    "amount": 600,
                    "rationale": "why this is the correct next action",
                    "narration": "short user-facing narration",
                    "confidence": 0.0,
                    "wait_for": "what should become visible after action, if any",
                    "done": False,
                }
            ),
            f"Mode: {mode}",
            f"User request: {user_request}",
            f"Policy: {json.dumps(policy, ensure_ascii=False)}",
            f"Page model: {json.dumps(page_model, ensure_ascii=False)}",
        ]
    )


async def call_model_planner(
    *,
    latest_event: dict[str, Any] | None,
    user_request: str,
    mode: AgentMode,
    policy: dict[str, Any] | None,
    max_candidates: int,
) -> ModelPlannerStep | None:
    client = _get_openai_client()
    if client is None:
        return None

    page_model = build_page_model(latest_event, max_candidates=max(20, max_candidates * 4))
    prompt = _planner_prompt(
        page_model=page_model,
        user_request=user_request,
        mode=mode,
        policy=policy,
    )
    model = os.getenv("DAYTONA_DEMO_AGENT_MODEL", "gpt-5.5").strip() or "gpt-5.5"
    try:
        async with _get_planner_semaphore():
            response = await client.responses.create(
                model=model,
                input=build_model_input(prompt, latest_event=latest_event),
                max_output_tokens=700,
            )
    except Exception:
        logger.exception("Daytona demo model planner request failed; falling back to deterministic planner.")
        return None
    text = _extract_response_text(response)
    if not text:
        return None
    try:
        return ModelPlannerStep.model_validate(_extract_json_object(text))
    except (ValidationError, ValueError, json.JSONDecodeError):
        return None


def decision_from_model_step(
    *,
    latest_event: dict[str, Any] | None,
    step: ModelPlannerStep,
    mode: AgentMode,
    allow_submit: bool,
    allow_sensitive: bool,
    policy: dict[str, Any] | None,
    max_candidates: int,
) -> AgentDecision:
    title = _normalize_text((latest_event or {}).get("title")) or "Untitled page"
    path = _normalize_text((latest_event or {}).get("path")) or "/"
    elements = [
        element
        for element in (latest_event or {}).get("interactive_elements") or []
        if isinstance(element, dict) and element.get("element_id") and element.get("visible", True)
    ]
    by_id = {str(element.get("element_id")): element for element in elements}
    candidates = [
        _candidate_from_element(
            element,
            goal_tokens=set(),
            allow_submit=allow_submit,
            allow_sensitive=allow_sensitive,
            penalize_unsafe_click=step.action == "click",
            policy=policy,
        )
        for element in elements
    ][:max_candidates]
    observation = f'Viewing "{title}" at {path} with {len(elements)} visible candidate(s).'

    selected_command: dict[str, Any] | None = None
    target_resolution = {
        "planner": "model",
        "intent": "model_action",
        "action": step.action,
        "resolved_target_id": step.target_id,
        "confidence": step.confidence,
        "wait_for": step.wait_for,
        "continue": not step.done,
    }

    if step.action in {"click", "highlight"}:
        allowed_actions = set((policy or {}).get("allowed_actions") or ["highlight", "scroll", "click"])
        if step.action not in allowed_actions:
            return AgentDecision(
                observation=observation,
                rationale=f'Model proposed action "{step.action}", but this demo policy does not allow it.',
                narration="I will not take that action because it is outside the approved demo policy.",
                candidates=candidates,
                selected_command=None,
                safety={
                    "blocked": True,
                    "reason": "model_action_not_allowed",
                    "allowed_actions": sorted(allowed_actions),
                    "target_resolution": target_resolution,
                },
                target_resolution=target_resolution,
            )
        if not step.target_id or step.target_id not in by_id:
            return AgentDecision(
                observation=observation,
                rationale="The model selected a target that is not visible in the current page state.",
                narration="I do not see the target clearly enough to act on it.",
                candidates=candidates,
                selected_command=None,
                safety={"blocked": True, "reason": "model_target_not_visible", "target_resolution": target_resolution},
                target_resolution=target_resolution,
            )
        target = by_id[step.target_id]
        target_safety = _candidate_from_element(
            target,
            goal_tokens=set(),
            allow_submit=allow_submit,
            allow_sensitive=allow_sensitive,
            penalize_unsafe_click=step.action == "click",
            policy=policy,
        )["safety"]
        if step.action == "click" and not target_safety["safe_for_click"]:
            selected_command = {"type": "highlight", "target_id": step.target_id}
            return AgentDecision(
                observation=observation,
                rationale=f"Model proposed a click, but safety policy blocked it. Model rationale: {step.rationale}",
                narration="I can point this out, but I will not click it without approval.",
                candidates=candidates,
                selected_command=selected_command,
                safety={
                    "blocked": True,
                    "fallback": "highlight",
                    "mode": mode,
                    "selected_target_safety": target_safety,
                    "target_resolution": target_resolution,
                },
                target_resolution=target_resolution,
            )
        selected_command = {"type": step.action, "target_id": step.target_id}
        return AgentDecision(
            observation=observation,
            rationale=step.rationale,
            narration=step.narration,
            candidates=candidates,
            selected_command=selected_command,
            safety={
                "blocked": False,
                "mode": mode,
                "selected_target_safety": target_safety,
                "target_resolution": target_resolution,
            },
            target_resolution=target_resolution,
        )

    if step.action == "scroll":
        selected_command = {"type": "scroll", "direction": step.direction, "amount": step.amount}
    return AgentDecision(
        observation=observation,
        rationale=step.rationale,
        narration=step.narration,
        candidates=candidates,
        selected_command=selected_command,
        safety={
            "blocked": False,
            "reason": "no_action" if step.action in {"wait", "none"} else None,
            "mode": mode,
            "target_resolution": target_resolution,
        },
        target_resolution=target_resolution,
    )


async def plan_model_agent_step(
    *,
    latest_event: dict[str, Any] | None,
    user_request: str,
    mode: AgentMode,
    max_candidates: int,
    allow_submit: bool,
    allow_sensitive: bool,
    policy: dict[str, Any] | None = None,
) -> AgentDecision | None:
    step = await call_model_planner(
        latest_event=latest_event,
        user_request=user_request,
        mode=mode,
        policy=policy,
        max_candidates=max_candidates,
    )
    if step is None:
        return None
    return decision_from_model_step(
        latest_event=latest_event,
        step=step,
        mode=mode,
        allow_submit=allow_submit,
        allow_sensitive=allow_sensitive,
        policy=policy,
        max_candidates=max_candidates,
    )
