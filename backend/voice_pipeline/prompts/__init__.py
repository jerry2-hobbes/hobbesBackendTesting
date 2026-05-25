"""
Phone Agent Prompts Module

This module contains the reusable prompt functions that back the current
block-based prompt architecture.

Current serving model:
- global Hobbes prompt block in Langfuse
- per-org company/coaching block from `company_prompt_body`
- global tool contract in Langfuse plus org-specific `tools_policy_prompt`
- runtime asset sections appended from current org content

The individual `get_*` helpers in `sales_agent_prompt.py` are still used as:
- fallback/default content when an org has not stored block text yet
- source material for migration and Langfuse sync scripts
- capability-aware section generation in compatibility paths
"""

from .sales_agent_prompt import (
    # PromptConfig dataclass for white-label customization
    PromptConfig,

    # Section 0: Voice Conversation Rules (always first)
    get_voice_conversation_rules,

    # Section 1: Identity & Base Instructions
    get_base_greeting,
    get_base_instruction,

    # Section 2: Brand Personality & Guidelines
    get_brand_personality,
    get_guardrails_and_boundaries,
    get_objection_handling_framework,

    # Section 3: Conversation Flow
    get_structured_conversation_flow,
    get_qualification_principles,

    # Discovery Framework (single source of truth)
    get_discovery_framework,
    get_transition_phrases,

    # Section 4: Supporting Content
    get_booking_instructions,
    get_example_interactions,
    get_integrations_deployment,
    get_pricing_competitors,

    # Section 5: Tool Instructions
    get_tool_disambiguation_rules,
    get_tool_trigger_conditions,
    get_complete_few_shot_examples,
    get_tool_usage_instructions,
    get_discovery_driven_demo_selection,
    build_complete_tool_instructions,

    # Section 6: Presentation & Slides
    build_presentation_section,
    render_decks_for_prompt,
    resolve_deck_display_titles,
    get_slide_usage_instructions,
    get_slide_talk_tracks,
    get_slide_vs_video_guidance,
    get_overview_tour_section,

    # Section 7: FAQ & Objection Handling
    get_faq_instructions,

    # Section 8: Voice Edge Cases
    get_voice_edge_cases,

    # Section 9: Error Recovery
    get_error_recovery,

    # Database Integration Helpers
    build_personality_customization,

    # Render helpers for Langfuse template variables
    render_pricing_block,
    render_competitor_block,
    render_icp_block,
    render_features_block,
    render_use_cases_block,
    render_partners_block,
    render_clients_block,
    render_privacy_compliance_block,
)

__all__ = [
    # PromptConfig dataclass
    "PromptConfig",

    # Voice Conversation Rules (always first)
    "get_voice_conversation_rules",

    # Identity & Base Instructions
    "get_base_greeting",
    "get_base_instruction",

    # Brand Personality & Guidelines
    "get_brand_personality",
    "get_guardrails_and_boundaries",
    "get_objection_handling_framework",

    # Conversation Flow
    "get_structured_conversation_flow",
    "get_qualification_principles",

    # Discovery Framework (single source of truth)
    "get_discovery_framework",
    "get_transition_phrases",

    # Supporting Content
    "get_booking_instructions",
    "get_example_interactions",
    "get_integrations_deployment",
    "get_pricing_competitors",

    # Tool Instructions
    "get_tool_disambiguation_rules",
    "get_tool_trigger_conditions",
    "get_complete_few_shot_examples",
    "get_tool_usage_instructions",
    "get_discovery_driven_demo_selection",
    "build_complete_tool_instructions",

    # Presentation & Slides
    "build_presentation_section",
    "render_decks_for_prompt",
    "resolve_deck_display_titles",
    "get_slide_usage_instructions",
    "get_slide_talk_tracks",
    "get_slide_vs_video_guidance",
    "get_overview_tour_section",

    # FAQ & Objection Handling
    "get_faq_instructions",

    # Voice Edge Cases
    "get_voice_edge_cases",

    # Error Recovery
    "get_error_recovery",

    # Database Integration Helpers
    "build_personality_customization",

    # Render helpers for Langfuse template variables
    "render_pricing_block",
    "render_competitor_block",
    "render_icp_block",
    "render_features_block",
    "render_use_cases_block",
    "render_partners_block",
    "render_clients_block",
    "render_privacy_compliance_block",
]
