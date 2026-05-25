"""
Canonical section policy model for sales-agent prompts.

This model reflects the block-based prompt architecture shared across all
organizations.
"""

from dataclasses import dataclass
from typing import Optional


SECTION_LOCKED = "LOCKED"
SECTION_HYBRID = "HYBRID"
SECTION_COMPANY = "COMPANY"
EDITABLE_SECTION_TYPES = frozenset({SECTION_HYBRID, SECTION_COMPANY})


@dataclass(frozen=True)
class SectionPolicy:
    """Policy metadata for a single prompt section."""

    prompt_name: str
    section_type: str
    company_field: Optional[str] = None
    locked_intent: Optional[str] = None
    required: bool = False


GLOBAL_SECTION_POLICIES: tuple[SectionPolicy, ...] = (
    SectionPolicy(
        "get_hobbes_proprietary_section",
        SECTION_LOCKED,
        locked_intent="Global Hobbes operating rules, truthfulness constraints, and runtime behavior.",
        required=True,
    ),
    SectionPolicy(
        "company_prompt_body",
        SECTION_COMPANY,
        company_field="company_prompt_body",
        locked_intent="Organization-specific positioning, call flow, objection handling, and coaching guidance.",
        required=True,
    ),
    SectionPolicy(
        "get_tools_action_policy_section",
        SECTION_HYBRID,
        company_field="tools_policy_prompt",
        locked_intent="Global tool semantics and execution rules with an append-only organization preference block.",
        required=True,
    ),
)


def get_global_section_policy_model() -> tuple[SectionPolicy, ...]:
    """Return the global section policy model."""
    return GLOBAL_SECTION_POLICIES


def get_langfuse_section_names() -> list[str]:
    """Ordered global Langfuse prompt names used in block-based composition."""
    return [
        policy.prompt_name
        for policy in get_global_section_policy_model()
        if policy.prompt_name.startswith("get_")
    ]


def get_editable_section_policy_names() -> list[str]:
    """Return editable block policies the optimizer is allowed to modify."""
    return [
        p.prompt_name
        for p in get_global_section_policy_model()
        if p.section_type in EDITABLE_SECTION_TYPES
    ]


def get_company_section_field_map(include_hybrid: bool = True) -> dict[str, str]:
    """Return mapping of writable DB fields to block policy names."""
    allowed_types = {SECTION_COMPANY}
    if include_hybrid:
        allowed_types.add(SECTION_HYBRID)

    field_map: dict[str, str] = {}
    for policy in get_global_section_policy_model():
        if policy.company_field and policy.section_type in allowed_types:
            field_map[policy.company_field] = policy.prompt_name
    return field_map


def get_section_policy(prompt_name: str) -> Optional[SectionPolicy]:
    """Get a section policy by prompt name."""
    for policy in GLOBAL_SECTION_POLICIES:
        if policy.prompt_name == prompt_name:
            return policy
    return None


def is_editable_section_policy(prompt_name: str) -> bool:
    """Return whether the policy is company-editable or hybrid-editable."""
    policy = get_section_policy(prompt_name)
    return bool(policy and policy.section_type in EDITABLE_SECTION_TYPES)
