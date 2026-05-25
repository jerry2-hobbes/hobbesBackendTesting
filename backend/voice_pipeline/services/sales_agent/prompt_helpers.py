from __future__ import annotations

import re
from typing import Optional

from db.models.sales_agent import SalesAgent
from voice_pipeline.prompts import (
    PromptConfig,
    build_personality_customization,
    get_base_instruction,
    get_booking_instructions,
    get_brand_personality,
    get_complete_few_shot_examples,
    get_discovery_driven_demo_selection,
    get_error_recovery,
    get_example_interactions,
    get_faq_instructions,
    get_guardrails_and_boundaries,
    get_integrations_deployment,
    get_objection_handling_framework,
    get_pricing_competitors,
    get_qualification_principles,
    get_slide_talk_tracks,
    get_structured_conversation_flow,
    get_tool_disambiguation_rules,
    get_tool_trigger_conditions,
    get_tool_usage_instructions,
    get_voice_conversation_rules,
)
from services.prompt_section_policy import (
    SECTION_COMPANY,
    SECTION_HYBRID,
    get_section_policy,
)


def _build_base_prompt_config(config: PromptConfig) -> PromptConfig:
    return PromptConfig(
        agent_name=config.agent_name,
        company_name=config.company_name,
        contact_email=config.contact_email,
        conversation_control_mode=config.conversation_control_mode,
        product_description=None,
        faq_content=None,
        conversation_flow=None,
        qualification_principles=None,
        guardrails_content=None,
        example_interactions=None,
        booking_instructions=None,
        integrations_list=None,
        objection_responses=None,
        calendar_link=config.calendar_link,
        slide_talk_tracks=None,
        demo_selection_guidance=None,
        pricing_competitors_content=None,
        brand_personality_content=None,
        fallback_message=None,
    )


def _normalize_company_content(company_content: str) -> str:
    text = (company_content or "").replace("\r\n", "\n")
    if not text:
        return ""
    text = "\n".join(line.rstrip() for line in text.split("\n"))
    text = re.sub(r"(?<=\S) {2,}(?=\S)", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _sanitize_company_content_for_capabilities(
    company_content: str,
    *,
    include_video_tools: bool,
    include_slides: bool,
    include_documentation: bool,
) -> str:
    text = _normalize_company_content(company_content)
    if not text:
        return ""

    fallback_tool_name = (
        "show_documentation" if include_documentation else "content tool"
    )
    fallback_content_label = (
        "documentation page" if include_documentation else "content item"
    )
    fallback_catalog_label = (
        "documentation catalog" if include_documentation else "content catalog"
    )

    if not include_video_tools:
        text = re.sub(
            r"\bfetch_video_segment\b",
            fallback_tool_name,
            text,
            flags=re.IGNORECASE,
        )
        text = re.sub(
            r"\breplay_video\b",
            fallback_tool_name,
            text,
            flags=re.IGNORECASE,
        )
        text = re.sub(
            r"\bvideo\s+catalog\b",
            fallback_catalog_label,
            text,
            flags=re.IGNORECASE,
        )
        text = re.sub(
            r"\bvideo\s+segments?\b",
            f"{fallback_content_label}s",
            text,
            flags=re.IGNORECASE,
        )
        text = re.sub(
            r"\bsegment_id\b",
            "page_path" if include_documentation else "content_id",
            text,
            flags=re.IGNORECASE,
        )

    if not include_slides:
        text = re.sub(
            r"\bshow_presentation_slide\b",
            fallback_tool_name,
            text,
            flags=re.IGNORECASE,
        )
        text = re.sub(r"\(\s*[Ss]lide\s*\d+\s*\)", "", text)
        text = re.sub(
            r"\bslide\s+\d+\b",
            fallback_content_label,
            text,
            flags=re.IGNORECASE,
        )
        text = re.sub(
            r"\bslides?\b",
            f"{fallback_content_label}s",
            text,
            flags=re.IGNORECASE,
        )
        text = re.sub(
            r"\bdeck\b",
            "documentation set" if include_documentation else "content set",
            text,
            flags=re.IGNORECASE,
        )

    text = re.sub(
        r"\b(show_documentation)\s+or\s+\1\b",
        r"\1",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(
        r"\bdocumentation pages?\s+or\s+documentation pages?\b",
        "documentation pages",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(
        r"different documentation pages?\s+that covers similar content",
        "a different documentation page that covers similar content",
        text,
        flags=re.IGNORECASE,
    )

    text = re.sub(r"(?<=\S) {2,}(?=\S)", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text


def _apply_prompt_capability_constraints(
    prompt_text: str,
    sales_agent: Optional[SalesAgent],
) -> str:
    if not prompt_text:
        return prompt_text

    normalized = "\n".join(line.rstrip() for line in prompt_text.splitlines())
    normalized = re.sub(r"\n{3,}", "\n\n", normalized).strip()
    return normalized


def _build_capability_section_overrides(
    sales_agent: Optional[SalesAgent],
    config: PromptConfig,
) -> dict[str, str]:
    if not sales_agent:
        return {}

    include_video_tools = bool(getattr(sales_agent, "use_all_videos", True))
    include_slides = bool(getattr(sales_agent, "use_active_deck", True))
    include_documentation = bool(getattr(sales_agent, "use_documentation", False))

    if include_video_tools and include_slides and not include_documentation:
        return {}

    base_config = _build_base_prompt_config(config)
    overrides: dict[str, str] = {
        "get_voice_conversation_rules": get_voice_conversation_rules(
            include_video_tools=include_video_tools,
            include_slides=include_slides,
            include_documentation=include_documentation,
        ),
        "get_base_instruction": get_base_instruction(
            config=base_config,
            include_video_tools=include_video_tools,
            include_slides=include_slides,
            include_documentation=include_documentation,
        ),
        "get_guardrails_and_boundaries": get_guardrails_and_boundaries(
            config=base_config,
            include_video_tools=include_video_tools,
            include_slides=include_slides,
            include_documentation=include_documentation,
        ),
        "get_tool_disambiguation_rules": get_tool_disambiguation_rules(
            include_schedule_meeting=True,
            include_video_tools=include_video_tools,
            include_slides=include_slides,
            include_documentation=include_documentation,
        ),
        "get_tool_trigger_conditions": get_tool_trigger_conditions(
            base_config,
            include_video_tools=include_video_tools,
            include_slides=include_slides,
            include_documentation=include_documentation,
        ),
        "get_tool_usage_instructions": get_tool_usage_instructions(
            include_schedule_meeting=True,
            config=base_config,
            include_video_tools=include_video_tools,
            include_slides=include_slides,
            include_documentation=include_documentation,
        ),
        "get_complete_few_shot_examples": get_complete_few_shot_examples(
            config=base_config,
            include_video_tools=include_video_tools,
            include_slides=include_slides,
        ),
        "get_error_recovery": get_error_recovery(
            include_video_tools=include_video_tools,
            include_slides=include_slides,
            include_documentation=include_documentation,
        ),
    }

    if not include_video_tools or not include_slides:
        overrides["get_structured_conversation_flow"] = (
            get_structured_conversation_flow(
                config=base_config,
                include_video_tools=include_video_tools,
                include_slides=include_slides,
                include_documentation=include_documentation,
            )
        )
        overrides["get_qualification_principles"] = (
            get_qualification_principles(
                config=base_config,
                include_video_tools=include_video_tools,
                include_slides=include_slides,
                include_documentation=include_documentation,
            )
        )

    if not include_slides:
        overrides["get_slide_usage_instructions"] = ""
        overrides["get_slide_talk_tracks"] = ""
        overrides["get_slide_vs_video_guidance"] = ""

    return overrides


def _compose_company_section_override(
    section_name: str,
    base_text: str,
    company_content: str,
) -> str:
    policy = get_section_policy(section_name)
    if not policy or policy.section_type not in (SECTION_COMPANY, SECTION_HYBRID):
        return base_text

    content = _normalize_company_content(company_content)
    if not content:
        return base_text

    if section_name == "get_structured_conversation_flow":
        if re.search(r"(?im)^\s*##\s*4\.\s*CONVERSATION FLOW\b", content):
            return content
        return f"## 4. CONVERSATION FLOW\n\n{content}"

    if section_name == "get_qualification_principles":
        if re.search(r"(?im)^\s*##\s*DISCOVERY FRAMEWORK\b", content):
            return content
        return f"## DISCOVERY FRAMEWORK\n\n{content}"

    return f"{base_text}\n\n### COMPANY-SPECIFIC INSTRUCTIONS\n{content}"


def _build_langfuse_section_overrides(
    sales_agent: Optional[SalesAgent],
    config: PromptConfig,
) -> dict[str, str]:
    if not sales_agent:
        return {}

    include_video_tools = bool(getattr(sales_agent, "use_all_videos", True))
    include_slides = bool(getattr(sales_agent, "use_active_deck", True))
    include_documentation = bool(getattr(sales_agent, "use_documentation", False))

    base_config = _build_base_prompt_config(config)
    overrides: dict[str, str] = {}
    section_inputs = {
        "get_base_instruction": (
            get_base_instruction(
                base_config,
                include_video_tools=include_video_tools,
                include_slides=include_slides,
                include_documentation=include_documentation,
            ),
            getattr(sales_agent, "product_description", None),
        ),
        "get_guardrails_and_boundaries": (
            get_guardrails_and_boundaries(
                base_config,
                include_video_tools=include_video_tools,
                include_slides=include_slides,
                include_documentation=include_documentation,
            ),
            getattr(sales_agent, "guardrails_content", None),
        ),
        "get_structured_conversation_flow": (
            get_structured_conversation_flow(
                base_config,
                include_video_tools=include_video_tools,
                include_slides=include_slides,
                include_documentation=include_documentation,
            ),
            getattr(sales_agent, "conversation_flow", None),
        ),
        "get_qualification_principles": (
            get_qualification_principles(
                base_config,
                include_video_tools=include_video_tools,
                include_slides=include_slides,
                include_documentation=include_documentation,
            ),
            getattr(sales_agent, "qualification_principles", None),
        ),
        "get_objection_handling_framework": (
            get_objection_handling_framework(base_config),
            getattr(sales_agent, "objection_responses", None),
        ),
        "get_booking_instructions": (
            get_booking_instructions(base_config),
            getattr(sales_agent, "booking_instructions", None),
        ),
        "get_example_interactions": (
            get_example_interactions(base_config),
            getattr(sales_agent, "example_interactions", None),
        ),
        "get_integrations_deployment": (
            get_integrations_deployment(base_config),
            getattr(sales_agent, "integrations_list", None),
        ),
        "get_discovery_driven_demo_selection": (
            get_discovery_driven_demo_selection(base_config),
            getattr(sales_agent, "demo_selection_guidance", None),
        ),
        "get_pricing_competitors": (
            get_pricing_competitors(base_config),
            getattr(sales_agent, "pricing_competitors_content", None),
        ),
        "get_faq_instructions": (
            get_faq_instructions(base_config),
            getattr(sales_agent, "faq_content", None),
        ),
        "get_slide_talk_tracks": (
            get_slide_talk_tracks(base_config),
            getattr(sales_agent, "slide_talk_tracks", None),
        ),
    }

    for section_name, (base_text, company_content) in section_inputs.items():
        if company_content:
            sanitized_company_content = _sanitize_company_content_for_capabilities(
                company_content,
                include_video_tools=include_video_tools,
                include_slides=include_slides,
                include_documentation=include_documentation,
            )
            if not sanitized_company_content:
                continue
            overrides[section_name] = _compose_company_section_override(
                section_name=section_name,
                base_text=base_text,
                company_content=sanitized_company_content,
            )

    personality_customizations = build_personality_customization(
        tone=sales_agent.tone,
        response_style=sales_agent.response_style,
        language=sales_agent.language,
    )
    personality_parts = []
    if getattr(sales_agent, "brand_personality_content", None):
        sanitized_brand_personality = _sanitize_company_content_for_capabilities(
            getattr(sales_agent, "brand_personality_content", None),
            include_video_tools=include_video_tools,
            include_slides=include_slides,
            include_documentation=include_documentation,
        )
        if sanitized_brand_personality:
            personality_parts.append(sanitized_brand_personality)
    if personality_customizations:
        personality_parts.append(" ".join(personality_customizations))

    if personality_parts:
        overrides["get_brand_personality"] = _compose_company_section_override(
            section_name="get_brand_personality",
            base_text=get_brand_personality(config=base_config),
            company_content="\n\n".join(personality_parts),
        )

    return overrides


def _build_langfuse_prompt_variables(
    config: PromptConfig,
    section_overrides: Optional[dict[str, str]] = None,
) -> dict[str, str]:
    base_config = _build_base_prompt_config(config)
    section_overrides = section_overrides or {}
    section_to_variable = {
        "get_base_instruction": "base_instruction_block",
        "get_guardrails_and_boundaries": "guardrails_block",
        "get_structured_conversation_flow": "conversation_flow_block",
        "get_qualification_principles": "qualification_block",
        "get_objection_handling_framework": "objection_block",
        "get_booking_instructions": "booking_block",
        "get_example_interactions": "example_interactions_block",
        "get_integrations_deployment": "integrations_block",
        "get_pricing_competitors": "pricing_competitors_block",
        "get_faq_instructions": "faq_block",
        "get_slide_talk_tracks": "slide_talk_tracks_block",
    }

    blocks = {
        "base_instruction_block": get_base_instruction(base_config),
        "guardrails_block": get_guardrails_and_boundaries(base_config),
        "conversation_flow_block": get_structured_conversation_flow(base_config),
        "qualification_block": get_qualification_principles(base_config),
        "objection_block": get_objection_handling_framework(base_config),
        "booking_block": get_booking_instructions(base_config),
        "example_interactions_block": get_example_interactions(base_config),
        "integrations_block": get_integrations_deployment(base_config),
        "pricing_competitors_block": get_pricing_competitors(base_config),
        "faq_block": get_faq_instructions(base_config),
        "slide_talk_tracks_block": get_slide_talk_tracks(base_config),
    }

    for section_name, section_text in section_overrides.items():
        variable_name = section_to_variable.get(section_name)
        if variable_name:
            blocks[variable_name] = section_text

    return {
        "agent_name": config.agent_name,
        "company_name": config.company_name,
        "contact_email": config.contact_email,
        "product_description": config.product_description or "",
        **blocks,
    }


def _build_company_specific_overlay(config: PromptConfig) -> str:
    parts = []
    has_pricing = config.pricing_summary or config.pricing_disclosure_status
    has_competitors = config.competitor_positioning
    has_icp = config.icp_criteria

    if not (has_pricing or has_competitors or has_icp):
        return ""

    parts.append(f"## COMPANY-SPECIFIC CONTEXT FOR {config.company_name.upper()}")
    parts.append("(This section overrides any generic defaults above.)")

    if has_pricing:
        pricing_status = (config.pricing_disclosure_status or "").strip().lower()
        if config.pricing_summary and pricing_status == "publicly_available":
            parts.append(f"\nPricing: {config.pricing_summary}")
        elif pricing_status == "contact_sales":
            parts.append(
                f"\nPricing: Customized per customer. Do NOT speculate on numbers. Guide to {config.company_name} team."
            )
        else:
            parts.append(
                f"\nPricing: Not publicly available. Guide prospects to {config.company_name} team for details."
            )

    if has_competitors:
        parts.append(
            f"\nKey competitors to be aware of: {config.competitor_positioning}"
        )
        parts.append("Stay factual, do NOT bash competitors or compare features.")

    if has_icp:
        parts.append(f"\nIdeal Customer Profile:\n{config.icp_criteria}")

    return "\n".join(parts)
