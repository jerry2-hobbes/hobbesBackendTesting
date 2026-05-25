"""Browser observation helpers for Daytona-backed demo sessions."""

from __future__ import annotations

import json
import re
from typing import Any

from .platform_route_context import platform_route_context_by_path


HOBBES_DEMO_TRACKS: tuple[dict[str, Any], ...] = (
    {
        "name": "Inbound sales conversion",
        "when_to_use": "Sales leaders evaluating how Hobbes qualifies inbound finance buyers and helps reps prioritize Ramp follow-up.",
        "flow": ["Home", "Sessions", "People", "Person detail"],
        "story": "Show aggregate Ramp demand, inspect session evidence, then open a high-intent finance buyer profile.",
    },
    {
        "name": "Finance systems and integrations",
        "when_to_use": "Finance operations or systems buyers asking about accounting integrations, QuickBooks, NetSuite, GL mapping, or data flow.",
        "flow": ["People", "Ravi Patel", "Sessions", "Integrations", "Knowledge Gaps"],
        "story": "Use Ravi's accounting migration session to show structured objections, handoff needs, and implementation follow-up.",
    },
    {
        "name": "Continuous improvement loop",
        "when_to_use": "Leaders asking how Hobbes improves the agent or identifies what buyers keep asking.",
        "flow": ["Sessions", "Knowledge Gaps", "Agent Versions"],
        "story": "Connect unanswered buyer questions to knowledge gaps and prompt/version updates.",
    },
    {
        "name": "Security and procurement",
        "when_to_use": "Security, legal, finance, healthcare, biotech, or procurement-oriented buyers.",
        "flow": ["Sessions", "Elena Garcia", "Knowledge Gaps", "Knowledge Base"],
        "story": "Show how financial data, RBAC, audit-log, security, and DPA blockers are captured, escalated, and backed by approved knowledge assets.",
    },
    {
        "name": "Content and configuration",
        "when_to_use": "Enablement, product marketing, or admins asking how the demo agent is configured and what it can use.",
        "flow": ["Asset Library", "Knowledge Base", "Agent Versions", "Agent Configure"],
        "story": "Show reusable assets, approved knowledge, and the agent controls that shape the live demo experience.",
    },
)


def hobbes_demo_tracks_for_prompt() -> str:
    lines: list[str] = []
    for index, track in enumerate(HOBBES_DEMO_TRACKS, start=1):
        lines.append(
            f"{index}. {track['name']}: use when {track['when_to_use']} "
            f"Flow: {' -> '.join(track['flow'])}. Story: {track['story']}"
        )
    return "\n".join(lines)


def compact_remote_browser_interactive_elements(
    elements: list[Any],
    *,
    max_candidates: int,
) -> list[dict[str, Any]]:
    compact: list[dict[str, Any]] = []
    for element in elements:
        if not isinstance(element, dict) or not element.get("element_id") or not element.get("visible", True):
            continue
        bounds = element.get("bounds") if isinstance(element.get("bounds"), dict) else {}
        compact.append(
            {
                "element_id": element.get("element_id"),
                "role": element.get("role"),
                "tag": element.get("tag"),
                "text": element.get("text"),
                "aria_label": element.get("aria_label"),
                "placeholder": element.get("placeholder"),
                "name": element.get("name"),
                "type": element.get("type"),
                "href": element.get("href"),
                "nearby_text": element.get("nearby_text"),
                "bounds": {
                    "x": int(bounds.get("x") or 0),
                    "y": int(bounds.get("y") or 0),
                    "width": int(bounds.get("width") or 0),
                    "height": int(bounds.get("height") or 0),
                },
            }
        )
        if len(compact) >= max_candidates:
            break
    return compact


def remote_browser_visible_text_lines(visible_text: str, *, limit: int = 28) -> list[str]:
    lines: list[str] = []
    seen: set[str] = set()
    for raw_line in re.split(r"[\n\r]+", visible_text):
        line = re.sub(r"\s+", " ", raw_line).strip()
        if not line or len(line) < 2:
            continue
        key = line.lower()
        if key in seen:
            continue
        seen.add(key)
        lines.append(line[:140])
        if len(lines) >= limit:
            break
    return lines


def remote_browser_metric_cards(visible_text: str) -> list[dict[str, str]]:
    metrics: list[dict[str, str]] = []
    patterns = [
        re.compile(r"([A-Z][A-Za-z /&-]{2,42})\s+(\$?\d[\d,.%kKmM]*\+?)"),
        re.compile(r"(\$?\d[\d,.%kKmM]*\+?)\s+([A-Z][A-Za-z /&-]{2,42})"),
    ]
    for pattern in patterns:
        for match in pattern.finditer(visible_text):
            first = re.sub(r"\s+", " ", match.group(1)).strip()
            second = re.sub(r"\s+", " ", match.group(2)).strip()
            label, value = (first, second) if not first[:1].isdigit() and not first.startswith("$") else (second, first)
            if len(label) > 48 or len(value) > 24:
                continue
            item = {"label": label, "value": value}
            if item not in metrics:
                metrics.append(item)
            if len(metrics) >= 8:
                return metrics
    return metrics


def hobbes_demo_page_context(event: dict[str, Any], candidates: list[dict[str, Any]]) -> dict[str, Any]:
    url = str(event.get("url") or "")
    path = str(event.get("path") or "")
    title = str(event.get("title") or "")
    visible_text = str(event.get("visible_text") or "")
    visible_lower = visible_text.lower()
    candidate_labels = " ".join(
        str(candidate.get("text") or candidate.get("aria_label") or candidate.get("name") or "")
        for candidate in candidates[:24]
    ).lower()
    route_context = platform_route_context_by_path(url or path)
    route_hint = route_context["key"] if route_context else "dashboard"
    if route_context is None:
        if "/people" in path or "people" in title.lower() or "people" in candidate_labels:
            route_hint = "people"
        if "/sessions" in path or "sessions" in title.lower() or "sessions" in candidate_labels:
            route_hint = "sessions"
        if "knowledge" in visible_lower or "gap" in visible_lower:
            route_hint = "knowledge_gaps"
        if "profile" in visible_lower or "buying intent" in visible_lower or "engagement level" in visible_lower:
            route_hint = "person_detail"
        if "ask hobbes" in visible_lower:
            route_hint = "ask_hobbes" if route_hint == "dashboard" else route_hint

    lines = remote_browser_visible_text_lines(visible_text)
    headings = [
        line
        for line in lines
        if len(line) <= 72
        and (
            line.istitle()
            or line.isupper()
            or any(token in line.lower() for token in ("dashboard", "people", "sessions", "profile", "intent", "objection", "summary"))
        )
    ][:10]
    key_signals = [
        phrase
        for phrase in (
            "high intent",
            "qualified",
            "buying intent",
            "engagement level",
            "positive sentiment",
            "objections",
            "pricing",
            "salesforce",
            "crm routing",
            "knowledge gaps",
            "ask hobbes",
        )
        if phrase in visible_lower
    ]
    playbook = {
        "home": [
            "Orient on aggregate funnel and activity metrics.",
            "Call out Ask Hobbes as the fast way to interrogate session data.",
            "Offer to drill into People for account/person-level buying signals.",
        ],
        "dashboard": [
            "Orient on aggregate funnel and activity metrics.",
            "Call out Ask Hobbes as the fast way to interrogate session data.",
            "Offer to drill into People for account/person-level buying signals.",
        ],
        "people": [
            "Show how reps scan leads by qualification, intent, source, and recency.",
            "Open a high-intent or qualified person to explain the evidence behind the score.",
            "Tie person-level metrics back to follow-up prioritization.",
        ],
        "person_detail": [
            "Explain contact/company context first.",
            "Call out buying intent, qualification, engagement, sentiment, and objections.",
            "Use sessions on the profile as evidence for what the prospect cared about.",
        ],
        "sessions": [
            "Show the conversation/session list as the raw evidence layer.",
            "Open a representative session to review summary, timeline, objections, and next steps.",
            "Connect session insights to coaching, routing, or knowledge-gap workflows.",
        ],
        "knowledge_gaps": [
            "Frame gaps as recurring unanswered buyer questions.",
            "Call out pricing, integrations, and competitor questions when visible.",
            "Explain how teams can update approved knowledge to improve future demos.",
        ],
        "ask_hobbes": [
            "Position Ask Hobbes as an analytics copilot over captured demo conversations.",
            "Suggest asking about high-intent leads, common objections, or pricing questions.",
        ],
    }.get(route_hint, [
        route_context["talk_track"] if route_context else "Orient the user to the visible product surface.",
        "Name what matters on screen and offer the next useful drill-down.",
    ])
    return {
        "route_hint": route_hint,
        "route_label": route_context["page"] if route_context else route_hint.replace("_", " ").title(),
        "route_context": route_context or {},
        "visible_headings": headings,
        "metric_cards": remote_browser_metric_cards(visible_text),
        "key_sales_signals": key_signals,
        "demo_playbook": playbook,
        "demo_tracks": [
            {"name": track["name"], "flow": track["flow"]}
            for track in HOBBES_DEMO_TRACKS
        ],
    }


async def gemini_browser_observation(browser_session: Any, *, max_candidates: int) -> dict[str, Any]:
    event = await browser_session.observe(quality=68)
    candidates = compact_remote_browser_interactive_elements(
        event.get("interactive_elements") or [],
        max_candidates=max_candidates,
    )
    screenshot = event.get("screenshot") if isinstance(event.get("screenshot"), dict) else {}
    return {
        "url": str(event.get("url") or ""),
        "path": str(event.get("path") or ""),
        "title": str(event.get("title") or ""),
        "ready_state": str(event.get("ready_state") or ""),
        "viewport": event.get("viewport") if isinstance(event.get("viewport"), dict) else {},
        "scrollable_containers": event.get("scrollable_containers")
        if isinstance(event.get("scrollable_containers"), list)
        else [],
        "loading_count": int(event.get("loading_count") or 0),
        "loading_signals": event.get("loading_signals") if isinstance(event.get("loading_signals"), list) else [],
        "visible_text": str(event.get("visible_text") or "")[:1600],
        "interactive_elements": candidates,
        "page_context": hobbes_demo_page_context(event, candidates),
        "screenshot": {
            "width": screenshot.get("width"),
            "height": screenshot.get("height"),
            "coordinate_space": screenshot.get("coordinate_space"),
            "capture_mode": screenshot.get("capture_mode"),
        },
    }


def gemini_compact_observation_for_prompt(observation: dict[str, Any]) -> str:
    candidates = observation.get("interactive_elements")
    if not isinstance(candidates, list):
        candidates = []
    candidate_lines: list[str] = []
    for index, candidate in enumerate(candidates[:18], start=1):
        if not isinstance(candidate, dict):
            continue
        element_id = str(candidate.get("element_id") or "")
        role = str(candidate.get("role") or "")
        label = str(
            candidate.get("label")
            or candidate.get("text")
            or candidate.get("aria_label")
            or candidate.get("title")
            or ""
        )
        if len(label) > 100:
            label = f"{label[:97]}..."
        candidate_lines.append(
            f"{index}. id={element_id or 'unknown'} role={role or 'unknown'} label={label or 'unlabeled'}"
        )

    visible_text = str(observation.get("visible_text") or "")
    if len(visible_text) > 700:
        visible_text = f"{visible_text[:697]}..."

    return "\n".join(
        [
            f"URL: {observation.get('url') or ''}",
            f"Title: {observation.get('title') or ''}",
            f"Ready state: {observation.get('ready_state') or 'unknown'}",
            f"Loading signals: {int(observation.get('loading_count') or 0)}",
            f"Scroll: {gemini_scroll_summary(observation)}",
            f"Page context: {json.dumps(observation.get('page_context') or {}, ensure_ascii=True)[:1200]}",
            f"Visible text: {visible_text or '(none captured)'}",
            "Top visible interactive candidates:",
            "\n".join(candidate_lines) or "(none captured)",
        ]
    )


def gemini_scroll_summary(observation: dict[str, Any]) -> str:
    viewport = observation.get("viewport") if isinstance(observation.get("viewport"), dict) else {}
    scroll_y = int(viewport.get("scroll_y") or 0)
    client_height = int(viewport.get("client_height") or viewport.get("height") or 0)
    scroll_height = int(viewport.get("scroll_height") or 0)
    at_top = bool(viewport.get("at_top"))
    at_bottom = bool(viewport.get("at_bottom"))
    containers = observation.get("scrollable_containers")
    container_count = len(containers) if isinstance(containers, list) else 0
    if scroll_height and client_height:
        return (
            f"page y={scroll_y}, viewport={client_height}, scroll_height={scroll_height}, "
            f"at_top={at_top}, at_bottom={at_bottom}, visible_scroll_containers={container_count}"
        )
    return f"page y={scroll_y}, at_top={at_top}, at_bottom={at_bottom}, visible_scroll_containers={container_count}"


def gemini_normalized_tokens(text: str) -> list[str]:
    return [
        token
        for token in re.sub(r"[^a-zA-Z0-9]+", " ", text.lower()).split()
        if len(token) >= 3
    ][:10]


def gemini_observation_signature(observation: dict[str, Any]) -> tuple[str, str, int, int, int]:
    visible_text = re.sub(r"\s+", " ", str(observation.get("visible_text") or "")).strip()
    viewport = observation.get("viewport") if isinstance(observation.get("viewport"), dict) else {}
    candidates = observation.get("interactive_elements")
    return (
        str(observation.get("url") or ""),
        visible_text[:900],
        len(candidates) if isinstance(candidates, list) else 0,
        int(viewport.get("scroll_y") or 0),
        int(observation.get("loading_count") or 0),
    )


def gemini_target_visible(observation: dict[str, Any], target_description: str) -> bool:
    tokens = gemini_normalized_tokens(target_description)
    if not tokens:
        return False
    haystacks = [str(observation.get("visible_text") or "").lower()]
    candidates = observation.get("interactive_elements")
    if isinstance(candidates, list):
        for candidate in candidates:
            if not isinstance(candidate, dict):
                continue
            haystacks.append(
                " ".join(
                    str(candidate.get(key) or "")
                    for key in ("text", "aria_label", "placeholder", "nearby_text", "role")
                ).lower()
            )
    return all(any(token in haystack for haystack in haystacks) for token in tokens)
