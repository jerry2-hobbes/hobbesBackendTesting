"""First-pass Daytona demo agent planner.

This module is intentionally deterministic for the MVP. It establishes the
planner contract and safety gates that a model-backed planner can later use.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal


AgentMode = Literal["observe", "guide", "act"]
DemoPolicyMode = Literal["read_only", "guided", "interactive"]

_UNSAFE_ACTION_WORDS = {
    "delete",
    "remove",
    "cancel",
    "disconnect",
    "disable",
    "revoke",
    "archive",
    "destroy",
    "reset",
    "logout",
    "log out",
    "sign out",
    "payment",
    "billing",
    "upgrade",
}
_SUBMIT_WORDS = {"submit", "send", "confirm", "save", "sign in", "login", "log in", "continue"}
_DEFAULT_GOAL_TOKENS = {"start", "continue", "sign", "dashboard", "demo", "open", "show"}
_ORDINAL_WORDS = {
    "first": 1,
    "second": 2,
    "third": 3,
    "fourth": 4,
    "fifth": 5,
    "sixth": 6,
    "seventh": 7,
    "eighth": 8,
    "ninth": 9,
    "tenth": 10,
}


@dataclass(slots=True)
class AgentDecision:
    observation: str
    rationale: str
    narration: str
    candidates: list[dict[str, Any]]
    selected_command: dict[str, Any] | None
    safety: dict[str, Any]
    target_resolution: dict[str, Any] | None = None


@dataclass(slots=True)
class DemoObjective:
    user_request: str
    demo_goal: str
    success_criteria: list[str]
    plan_steps: list[str]
    objective: str
    policy: dict[str, Any]


def _normalize_text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _tokens(value: str | None) -> set[str]:
    normalized = _normalize_text(value).lower()
    return {token for token in re.split(r"[^a-z0-9]+", normalized) if len(token) >= 3}


def _expand_goal_tokens(value: str | None) -> set[str]:
    tokens = _tokens(value)
    if not tokens:
        return set(_DEFAULT_GOAL_TOKENS)
    return tokens


def _parse_ordinal(value: str | None) -> dict[str, Any] | None:
    lowered = _normalize_text(value).lower()
    if not lowered:
        return None
    if re.search(r"\blast\b", lowered):
        return {"kind": "last", "ordinal": None, "source": "last"}
    if re.search(r"\b(newest|latest|most recent)\b", lowered):
        return {"kind": "ordinal", "ordinal": 1, "source": "newest"}
    numeric_match = re.search(r"\b(\d+)(st|nd|rd|th)?\b", lowered)
    if numeric_match:
        ordinal = int(numeric_match.group(1))
        if ordinal > 0:
            return {"kind": "ordinal", "ordinal": ordinal, "source": numeric_match.group(0)}
    for word, ordinal in _ORDINAL_WORDS.items():
        if re.search(rf"\b{re.escape(word)}\b", lowered):
            return {"kind": "ordinal", "ordinal": ordinal, "source": word}
    return None


def build_demo_objective(
    *,
    user_request: str,
    policy: dict[str, Any] | None = None,
) -> DemoObjective:
    normalized_request = _normalize_text(user_request)
    merged_policy = {
        "mode": "read_only",
        "allowed_actions": ["highlight", "scroll", "click"],
        "requires_confirmation": ["type", "submit", "save", "send", "delete"],
        "blocked_intents": sorted(_UNSAFE_ACTION_WORDS),
        "blocked_text": [],
        "allowed_routes": [],
        "allow_submit": False,
        "allow_sensitive": False,
        **(policy or {}),
    }
    objective = " ".join(sorted(_expand_goal_tokens(normalized_request)))
    return DemoObjective(
        user_request=normalized_request,
        demo_goal=f"Use the live app to explain: {normalized_request}",
        success_criteria=[
            "The user sees the relevant area of the live product.",
            "The agent explains what the user is seeing before or while highlighting it.",
            "The agent avoids mutating data unless policy explicitly allows it.",
        ],
        plan_steps=[
            "Observe the current live page and identify relevant visible controls.",
            "Highlight or open the safest relevant target for the user's request.",
            "Explain the product context in plain language.",
            "Re-observe after each action and adapt the next step.",
        ],
        objective=objective,
        policy=merged_policy,
    )


def _element_text(element: dict[str, Any]) -> str:
    values = [
        element.get("role"),
        element.get("text"),
        element.get("aria_label"),
        element.get("placeholder"),
        element.get("name"),
        element.get("type"),
        element.get("nearby_text"),
    ]
    return _normalize_text(" ".join(str(value) for value in values if value))


def _element_action_text(element: dict[str, Any]) -> str:
    """Text intrinsic to the actionable target, excluding ambient nearby copy."""
    values = [
        element.get("role"),
        element.get("text"),
        element.get("aria_label"),
        element.get("placeholder"),
        element.get("name"),
        element.get("type"),
    ]
    return _normalize_text(" ".join(str(value) for value in values if value))


def _element_sort_key(element: dict[str, Any]) -> tuple[int, int, str]:
    bounds = element.get("bounds") or {}
    return (
        int(bounds.get("y") or 0),
        int(bounds.get("x") or 0),
        str(element.get("element_id") or ""),
    )


def resolve_user_target(
    *,
    latest_event: dict[str, Any] | None,
    user_request: str | None,
) -> dict[str, Any] | None:
    """Resolve a generic ordinal request (e.g. "the third one") against visible elements.

    This intentionally does not know anything about specific app routes,
    collection labels, or row-shape heuristics. It only handles the case
    where the user's request contains an explicit ordinal ("first", "3rd",
    "last", "newest") and ranks visible interactive elements by goal-token
    relevance, breaking ties by visual position. Any deeper semantic
    understanding (e.g. which list of items the user means) is left to the
    visual or agentic model planners.
    """

    if not latest_event or not user_request:
        return None

    ordinal = _parse_ordinal(user_request)
    if not ordinal:
        return None

    elements = [
        element
        for element in latest_event.get("interactive_elements") or []
        if isinstance(element, dict) and element.get("element_id") and element.get("visible", True)
    ]
    if not elements:
        return {
            "intent": "target_ordinal_item",
            "ordinal": ordinal,
            "resolved_target_id": None,
            "confidence": 0.0,
            "reason": "No visible interactive elements were available.",
            "candidate_count": 0,
        }

    goal_tokens = _expand_goal_tokens(user_request)
    scored = [
        (
            _score_element(element, goal_tokens)[0],
            _element_sort_key(element),
            element,
        )
        for element in elements
    ]
    # Rank primarily by relevance to the request, then visual order top-to-bottom.
    scored.sort(key=lambda entry: (-entry[0], entry[1]))
    ranked_elements = [entry[2] for entry in scored]

    if ordinal["kind"] == "last":
        index = len(ranked_elements) - 1
    else:
        index = int(ordinal["ordinal"]) - 1

    if index < 0 or index >= len(ranked_elements):
        return {
            "intent": "target_ordinal_item",
            "ordinal": ordinal,
            "resolved_target_id": None,
            "confidence": 0.0,
            "reason": (
                f"Requested ordinal is outside the {len(ranked_elements)} visible candidates."
            ),
            "candidate_count": len(ranked_elements),
        }

    target = ranked_elements[index]
    return {
        "intent": "target_ordinal_item",
        "ordinal": ordinal,
        "resolved_target_id": target.get("element_id"),
        "resolved_text": target.get("text") or target.get("nearby_text"),
        "confidence": 0.7,
        "reason": (
            f"Resolved {ordinal['source']} candidate from {len(ranked_elements)} visible "
            "interactive elements ranked by request relevance."
        ),
        "candidate_count": len(ranked_elements),
        "candidate_ids": [element.get("element_id") for element in ranked_elements[:20]],
    }


def _is_submit_like(element_text: str, element: dict[str, Any]) -> bool:
    lowered = element_text.lower()
    if element.get("type") == "submit":
        return True
    return any(word in lowered for word in _SUBMIT_WORDS)


def _safety_for_element(
    element: dict[str, Any],
    *,
    allow_submit: bool,
    allow_sensitive: bool,
    policy: dict[str, Any] | None = None,
) -> dict[str, Any]:
    policy = policy or {}
    element_text = _element_action_text(element)
    lowered = element_text.lower()
    reasons: list[str] = []

    if any(word in lowered for word in _UNSAFE_ACTION_WORDS):
        reasons.append("Element text suggests a destructive, account, billing, or session action.")
    for blocked_text in policy.get("blocked_text") or []:
        blocked = _normalize_text(blocked_text).lower()
        if blocked and blocked in lowered:
            reasons.append(f'Element matches blocked policy text "{blocked_text}".')
    for blocked_intent in policy.get("blocked_intents") or []:
        blocked = _normalize_text(blocked_intent).lower()
        if blocked and blocked in lowered:
            reasons.append(f'Element matches blocked policy intent "{blocked_intent}".')
    if _is_submit_like(element_text, element) and not allow_submit:
        reasons.append("Submit-like actions are disabled for this demo agent step.")
    if element.get("type") in {"password", "email"} and not allow_sensitive:
        reasons.append("Sensitive input fields require explicit sensitive-data handling.")

    return {
        "safe_for_click": not reasons,
        "safe_for_highlight": True,
        "reasons": reasons,
    }


def _score_element(element: dict[str, Any], goal_tokens: set[str]) -> tuple[int, list[str]]:
    element_text = _element_text(element)
    element_tokens = _tokens(element_text)
    matches = sorted(goal_tokens & element_tokens)
    role = element.get("role")
    score = len(matches) * 10
    reasons: list[str] = []

    if matches:
        reasons.append(f"Matches objective terms: {', '.join(matches)}.")
    if role == "button":
        score += 5
        reasons.append("Button is likely actionable.")
    elif role == "link":
        score += 3
        reasons.append("Link is navigational.")
    elif role in {"textbox", "combobox"}:
        score += 2
        reasons.append("Input may be relevant for guided form walkthroughs.")
    if element.get("text"):
        score += 2
    if element.get("aria_label") or element.get("placeholder"):
        score += 1

    if not reasons:
        reasons.append("Visible interactive element.")
    return score, reasons


def _candidate_from_element(
    element: dict[str, Any],
    *,
    goal_tokens: set[str],
    allow_submit: bool,
    allow_sensitive: bool,
    penalize_unsafe_click: bool,
    policy: dict[str, Any] | None = None,
) -> dict[str, Any]:
    score, score_reasons = _score_element(element, goal_tokens)
    safety = _safety_for_element(
        element,
        allow_submit=allow_submit,
        allow_sensitive=allow_sensitive,
        policy=policy,
    )
    if penalize_unsafe_click and not safety["safe_for_click"]:
        score -= 20
    return {
        "element_id": element.get("element_id"),
        "role": element.get("role"),
        "text": element.get("text"),
        "placeholder": element.get("placeholder"),
        "nearby_text": element.get("nearby_text"),
        "href": element.get("href"),
        "bounds": element.get("bounds"),
        "score": score,
        "score_reasons": score_reasons,
        "safety": safety,
    }


def plan_agent_step(
    *,
    latest_event: dict[str, Any] | None,
    objective: str | None,
    mode: AgentMode,
    max_candidates: int,
    allow_submit: bool,
    allow_sensitive: bool,
    policy: dict[str, Any] | None = None,
    user_request: str | None = None,
) -> AgentDecision:
    if not latest_event:
        return AgentDecision(
            observation="No browser state has been received yet.",
            rationale="The agent cannot choose an action until the preview page connects and sends page state.",
            narration="I am waiting for the live demo page to connect.",
            candidates=[],
            selected_command=None,
            safety={"blocked": True, "reason": "missing_page_state"},
            target_resolution=None,
        )

    title = _normalize_text(latest_event.get("title")) or "Untitled page"
    path = _normalize_text(latest_event.get("path")) or "/"
    visible_text = _normalize_text(latest_event.get("visible_text"))
    elements = [
        element
        for element in latest_event.get("interactive_elements") or []
        if isinstance(element, dict) and element.get("element_id") and element.get("visible", True)
    ]
    observation = f'Viewing "{title}" at {path} with {len(elements)} visible interactive element(s).'
    if visible_text:
        observation += f" Page summary: {visible_text[:220]}"

    allowed_routes = [
        _normalize_text(route)
        for route in (policy or {}).get("allowed_routes", [])
        if _normalize_text(route)
    ]
    if allowed_routes and not any(path.startswith(route) for route in allowed_routes):
        return AgentDecision(
            observation=observation,
            rationale=f"The current route {path} is outside the allowed demo routes.",
            narration="I am not going to act on this page because it is outside the approved demo path.",
            candidates=[],
            selected_command=None,
            safety={
                "blocked": True,
                "reason": "route_not_allowed",
                "allowed_routes": allowed_routes,
                "current_route": path,
            },
            target_resolution=None,
        )

    goal_tokens = _expand_goal_tokens(objective)
    candidates = [
        _candidate_from_element(
            element,
            goal_tokens=goal_tokens,
            allow_submit=allow_submit,
            allow_sensitive=allow_sensitive,
            penalize_unsafe_click=mode == "act",
            policy=policy,
        )
        for element in elements
    ]
    candidates.sort(key=lambda candidate: candidate["score"], reverse=True)
    target_resolution = resolve_user_target(
        latest_event=latest_event,
        user_request=user_request or objective,
    )
    if (
        target_resolution
        and target_resolution.get("intent") == "target_ordinal_item"
        and not target_resolution.get("resolved_target_id")
    ):
        return AgentDecision(
            observation=observation,
            rationale=target_resolution.get("reason")
            or "The user asked for a specific ordinal item, but the agent could not resolve that target on the current page.",
            narration="I cannot find the requested item on the current page, so I will not click anything else.",
            candidates=[],
            selected_command=None,
            safety={
                "blocked": True,
                "reason": "explicit_target_not_found",
                "target_resolution": target_resolution,
            },
            target_resolution=target_resolution,
        )
    selected_override = None
    if target_resolution and target_resolution.get("resolved_target_id"):
        selected_override = next(
            (
                candidate
                for candidate in candidates
                if candidate.get("element_id") == target_resolution["resolved_target_id"]
            ),
            None,
        )
    response_candidates = candidates[:max_candidates]

    if not candidates:
        return AgentDecision(
            observation=observation,
            rationale="The page observation did not report any visible interactive elements to act on.",
            narration="I can see the page, but I do not see a safe interactive target yet.",
            candidates=[],
            selected_command=None,
            safety={"blocked": True, "reason": "no_interactive_elements"},
            target_resolution=target_resolution,
        )

    selected = selected_override or candidates[0]
    if selected_override and all(
        candidate.get("element_id") != selected_override.get("element_id")
        for candidate in response_candidates
    ):
        response_candidates = [selected_override, *response_candidates[: max_candidates - 1]]
    selected_label = (
        selected.get("text")
        or selected.get("placeholder")
        or selected.get("nearby_text")
        or selected.get("role")
        or selected.get("element_id")
    )
    selected_command: dict[str, Any] | None = None
    safety = {
        "blocked": False,
        "mode": mode,
        "selected_target_safety": selected["safety"],
    }
    if target_resolution:
        safety["target_resolution"] = target_resolution

    if mode == "observe":
        if selected_override:
            rationale = f"Observe mode resolved the requested target: {target_resolution['reason']}"
        else:
            rationale = "Observe mode only returns the page understanding and ranked candidates."
        narration = f"I am looking at {title} and identifying the most relevant controls."
    elif mode == "guide":
        selected_command = {
            "type": "highlight",
            "target_id": selected["element_id"],
        }
        if selected_override:
            rationale = f'Guide mode highlights the resolved target, "{selected_label}", without taking a mutating action.'
        else:
            rationale = f'Guide mode highlights the best current target, "{selected_label}", without taking a mutating action.'
        narration = f'I am highlighting "{selected_label}" as the next relevant part of the demo.'
    elif "click" not in set((policy or {}).get("allowed_actions") or ["click"]):
        selected_command = {
            "type": "highlight",
            "target_id": selected["element_id"],
        }
        safety["blocked"] = True
        safety["fallback"] = "highlight"
        rationale = "Act mode requested a click, but the policy does not allow click actions; the agent will highlight instead."
        narration = f'I am pointing out "{selected_label}" without clicking because this demo policy is read-only.'
    elif selected["safety"]["safe_for_click"]:
        selected_command = {
            "type": "click",
            "target_id": selected["element_id"],
        }
        if selected_override:
            rationale = f'Act mode clicked the resolved target, "{selected_label}".'
        else:
            rationale = f'Act mode selected a safe click target, "{selected_label}".'
        narration = f'I am opening "{selected_label}" now.'
    else:
        selected_command = {
            "type": "highlight",
            "target_id": selected["element_id"],
        }
        safety["blocked"] = True
        safety["fallback"] = "highlight"
        rationale = (
            f'Act mode did not click "{selected_label}" because the safety policy blocked it; '
            "the agent will highlight it instead."
        )
        narration = f'I am pointing out "{selected_label}", but I will not click it without approval.'

    return AgentDecision(
        observation=observation,
        rationale=rationale,
        narration=narration,
        candidates=response_candidates,
        selected_command=selected_command,
        safety=safety,
        target_resolution=target_resolution,
    )
