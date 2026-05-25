"""Shared helpers for converting persona dataset-item inputs into prompt text.

Personas in LangFuse use a structured shape with discrete fields: ``name``, ``title``,
``age_range``, ``company``, ``industry``, ``goal``, ``pain_points``, ``constraints``.

Consumers (transcript generation, custom evaluator templates) need a single string for
the persona description. ``format_persona_fields`` returns a dict with ``persona``,
``goal``, ``constraint`` keys so existing prompt templates and ``{{persona}}`` /
``{{goal}}`` / ``{{constraint}}`` substitutions keep working.
"""

from __future__ import annotations

from typing import Any, Mapping


def is_structured_persona(input_dict: Mapping[str, Any] | None) -> bool:
    """Return True if the dataset item input uses the new structured shape."""
    if not isinstance(input_dict, Mapping):
        return False
    return bool(input_dict.get("name")) and bool(input_dict.get("title"))


def _coerce_str(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _compose_structured_bio(input_dict: Mapping[str, Any]) -> str:
    """Compose a multi-line bio string from structured persona fields."""
    name = _coerce_str(input_dict.get("name"))
    title = _coerce_str(input_dict.get("title"))
    age_range = _coerce_str(input_dict.get("age_range"))
    company = _coerce_str(input_dict.get("company"))
    industry = _coerce_str(input_dict.get("industry"))
    pain_points = _coerce_str(input_dict.get("pain_points"))

    company_line = company
    if industry:
        company_line = f"{company} — {industry}" if company else industry

    candidate_lines = [
        f"Name: {name}" if name else "",
        f"Title: {title}" if title else "",
        f"Age range: {age_range}" if age_range else "",
        f"Company: {company_line}" if company_line else "",
        f"Pain points: {pain_points}" if pain_points else "",
    ]
    return "\n".join(line for line in candidate_lines if line)


def format_persona_fields(
    input_dict: Mapping[str, Any] | None,
    *,
    persona_default: str = "A curious visitor",
    goal_default: str = "Learn about the product",
    constraint_default: str = "N/A",
) -> dict[str, str]:
    """Return ``{"persona", "goal", "constraint"}`` strings for prompt injection.

    Defaults preserve the existing fall-back behavior used by transcript generation
    when an item is missing fields entirely.
    """
    if not isinstance(input_dict, Mapping):
        return {
            "persona": persona_default,
            "goal": goal_default,
            "constraint": constraint_default,
        }

    persona_text = _compose_structured_bio(input_dict) or persona_default

    goal_text = _coerce_str(input_dict.get("goal")) or goal_default

    constraint_raw = input_dict.get("constraints")
    if constraint_raw in (None, ""):
        constraint_raw = input_dict.get("constraint")
    constraint_text = _coerce_str(constraint_raw) or constraint_default

    return {
        "persona": persona_text,
        "goal": goal_text,
        "constraint": constraint_text,
    }
