"""Agent-owned Daytona demo runner.

The model owns planning by proposing tool calls. Deterministic code only
validates and grounds those tool calls before the browser executor acts.
"""

from __future__ import annotations

import json
import os
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

from .agent import (
    AgentDecision,
    AgentMode,
    _candidate_from_element,
    _normalize_text,
    resolve_user_target,
)
from .model_planner import (
    build_model_input,
    _extract_json_object,
    _extract_response_text,
    _get_openai_client,
    _get_planner_semaphore,
    build_page_model,
    logger,
)


AgenticToolName = Literal["click_candidate", "highlight_candidate", "scroll", "wait", "finish"]


class AgenticToolCall(BaseModel):
    tool: AgenticToolName
    target_id: str | None = None
    direction: Literal["up", "down", "left", "right"] = "down"
    amount: int = Field(600, ge=1, le=5000)
    rationale: str
    narration: str
    expected_outcome: str | None = None
    done: bool = False


def agentic_runner_enabled(planner_mode: str | None = None) -> bool:
    mode = (planner_mode or os.getenv("DAYTONA_DEMO_AGENT_PLANNER", "deterministic")).strip().lower()
    return mode in {"agentic", "tools", "tool", "sdk"} and bool(os.getenv("OPENAI_API_KEY", "").strip())


def _agentic_prompt(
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
            "You are a demo agent controlling a live web app through tools.",
            "You own the plan. Choose exactly one next tool call.",
            "Use the current visible page model only. Do not invent target ids.",
            "Prefer the user's intent over fixed scripts. Re-observe mentally after each action.",
            "If the user asks for an ordinal item, choose that visible ordinal in visual/candidate order.",
            "Use click_candidate for navigation or opening visible rows/cards/buttons.",
            "Use highlight_candidate when explaining without taking an action.",
            "Use scroll when the relevant target is likely below/above the viewport.",
            "Use wait only when the page appears to still be loading.",
            "Use finish only when the user request is already satisfied.",
            "Never choose destructive/account/billing/logout/submit/save/send actions unless policy allows them.",
            "Return only JSON matching this shape:",
            json.dumps(
                {
                    "tool": "click_candidate|highlight_candidate|scroll|wait|finish",
                    "target_id": "candidate id or null",
                    "direction": "down",
                    "amount": 600,
                    "rationale": "why this is the correct next tool call",
                    "narration": "short user-facing narration",
                    "expected_outcome": "what should change after this call",
                    "done": False,
                }
            ),
            f"Mode: {mode}",
            f"User request: {user_request}",
            f"Policy: {json.dumps(policy or {}, ensure_ascii=False)}",
            f"Tool feedback from rejected calls: {json.dumps(feedback, ensure_ascii=False)}",
            f"Recent completed steps: {json.dumps(previous_steps[-6:], ensure_ascii=False)}",
            f"Page model: {json.dumps(page_model, ensure_ascii=False)}",
        ]
    )


async def call_agentic_tool_planner(
    *,
    latest_event: dict[str, Any] | None,
    user_request: str,
    mode: AgentMode,
    policy: dict[str, Any] | None,
    max_candidates: int,
    feedback: list[dict[str, Any]] | None = None,
    previous_steps: list[dict[str, Any]] | None = None,
) -> AgenticToolCall | None:
    client = _get_openai_client()
    if client is None:
        return None

    page_model = build_page_model(latest_event, max_candidates=max(30, max_candidates * 4))
    prompt = _agentic_prompt(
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
                max_output_tokens=700,
            )
    except Exception:
        logger.exception("Daytona demo agentic planner request failed.")
        return None
    text = _extract_response_text(response)
    if not text:
        return None
    try:
        return AgenticToolCall.model_validate(_extract_json_object(text))
    except (ValidationError, ValueError, json.JSONDecodeError):
        return None


def decision_from_agentic_tool_call(
    *,
    latest_event: dict[str, Any] | None,
    user_request: str,
    tool_call: AgenticToolCall,
    mode: AgentMode,
    allow_submit: bool,
    allow_sensitive: bool,
    policy: dict[str, Any] | None,
    max_candidates: int,
) -> AgentDecision:
    latest_event = latest_event or {}
    title = _normalize_text(latest_event.get("title")) or "Untitled page"
    path = _normalize_text(latest_event.get("path")) or "/"
    elements = [
        element
        for element in latest_event.get("interactive_elements") or []
        if isinstance(element, dict) and element.get("element_id") and element.get("visible", True)
    ]
    by_id = {str(element.get("element_id")): element for element in elements}
    candidates = [
        _candidate_from_element(
            element,
            goal_tokens=set(),
            allow_submit=allow_submit,
            allow_sensitive=allow_sensitive,
            penalize_unsafe_click=tool_call.tool == "click_candidate",
            policy=policy,
        )
        for element in elements
    ][:max_candidates]
    observation = f'Viewing "{title}" at {path} with {len(elements)} visible candidate(s).'
    target_resolution = {
        "planner": "agentic",
        "intent": "tool_call",
        "tool": tool_call.tool,
        "resolved_target_id": tool_call.target_id,
        "expected_outcome": tool_call.expected_outcome,
        "continue": not tool_call.done,
    }

    allowed_actions = set((policy or {}).get("allowed_actions") or ["highlight", "scroll", "click"])
    action_for_tool = {
        "click_candidate": "click",
        "highlight_candidate": "highlight",
        "scroll": "scroll",
    }.get(tool_call.tool)
    if action_for_tool and action_for_tool not in allowed_actions:
        return AgentDecision(
            observation=observation,
            rationale=f'The agent proposed "{tool_call.tool}", but policy does not allow {action_for_tool}.',
            narration="I will not take that action because it is outside the approved demo policy.",
            candidates=candidates,
            selected_command=None,
            safety={
                "blocked": True,
                "reason": "tool_action_not_allowed",
                "allowed_actions": sorted(allowed_actions),
                "target_resolution": target_resolution,
            },
            target_resolution=target_resolution,
        )

    if tool_call.tool in {"click_candidate", "highlight_candidate"}:
        if not tool_call.target_id or tool_call.target_id not in by_id:
            return AgentDecision(
                observation=observation,
                rationale="The agent proposed a target that is not visible in the current page state.",
                narration="I do not see that target clearly enough to act on it.",
                candidates=candidates,
                selected_command=None,
                safety={"blocked": True, "reason": "tool_target_not_visible", "target_resolution": target_resolution},
                target_resolution=target_resolution,
            )

        explicit_target = resolve_user_target(latest_event=latest_event, user_request=user_request)
        expected_target_id = (explicit_target or {}).get("resolved_target_id")
        if expected_target_id and tool_call.target_id != expected_target_id:
            target_resolution["explicit_target_resolution"] = explicit_target
            return AgentDecision(
                observation=observation,
                rationale=(
                    f'The agent proposed {tool_call.target_id}, but the visible page resolves the '
                    f'user\'s concrete target to {expected_target_id}.'
                ),
                narration="I am going to re-check the page before clicking because that target does not match the request.",
                candidates=candidates,
                selected_command=None,
                safety={
                    "blocked": True,
                    "reason": "tool_target_mismatches_explicit_request",
                    "target_resolution": target_resolution,
                },
                target_resolution=target_resolution,
            )

        target = by_id[tool_call.target_id]
        target_safety = _candidate_from_element(
            target,
            goal_tokens=set(),
            allow_submit=allow_submit,
            allow_sensitive=allow_sensitive,
            penalize_unsafe_click=tool_call.tool == "click_candidate",
            policy=policy,
        )["safety"]
        if tool_call.tool == "click_candidate" and not target_safety["safe_for_click"]:
            return AgentDecision(
                observation=observation,
                rationale=f"Safety policy rejected the proposed click. Agent rationale: {tool_call.rationale}",
                narration="I can point this out, but I will not click it without approval.",
                candidates=candidates,
                selected_command=None,
                safety={
                    "blocked": True,
                    "reason": "tool_target_unsafe",
                    "selected_target_safety": target_safety,
                    "target_resolution": target_resolution,
                },
                target_resolution=target_resolution,
            )

        command_type = "click" if tool_call.tool == "click_candidate" else "highlight"
        return AgentDecision(
            observation=observation,
            rationale=tool_call.rationale,
            narration=tool_call.narration,
            candidates=candidates,
            selected_command={"type": command_type, "target_id": tool_call.target_id},
            safety={
                "blocked": False,
                "mode": mode,
                "selected_target_safety": target_safety,
                "target_resolution": target_resolution,
            },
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


async def plan_agentic_agent_step(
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
        tool_call = await call_agentic_tool_planner(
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
        decision = decision_from_agentic_tool_call(
            latest_event=latest_event,
            user_request=user_request,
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
