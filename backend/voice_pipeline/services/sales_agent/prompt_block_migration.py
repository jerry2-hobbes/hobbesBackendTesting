from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, Field

from prompt_optimizer.services.prompt_service import PromptService

from voice_pipeline.services.evaluation.gemini_retry_utils import (
    STRUCTURED_OUTPUT_RETRY_ATTEMPTS,
    STRUCTURED_OUTPUT_RETRY_DELAY_SECONDS,
    should_retry_structured_output,
)

from .runtime import _strip_runtime_sections

TOOL_POLICY_PROMPT_NAMES = frozenset(
    {
        "get_tool_disambiguation_rules",
        "get_tool_trigger_conditions",
        "get_complete_few_shot_examples",
        "get_tool_usage_instructions",
    }
)

COMPANY_EDITABLE_PROMPT_NAMES = frozenset(
    {
        "get_base_instruction",
        "get_custom_instructions",
        "get_structured_conversation_flow",
        "get_qualification_principles",
        "get_guardrails_and_boundaries",
        "get_discovery_driven_demo_selection",
        "get_brand_personality",
        "get_objection_handling_framework",
        "get_booking_instructions",
        "get_example_interactions",
        "get_integrations_deployment",
        "get_pricing_competitors",
        "get_faq_instructions",
        "get_slide_talk_tracks",
    }
)


def _normalize_block_spacing(text: str) -> str:
    if not text:
        return ""
    text = text.replace("\r\n", "\n")
    text = "\n".join(line.rstrip() for line in text.split("\n"))
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _normalize_company_prompt_body(text: str) -> str:
    normalized = _normalize_block_spacing(text)
    if not normalized:
        return ""
    wrapper_prefix = "# COMPANY CONTEXT AND COACHING SECTION"
    if normalized.startswith(wrapper_prefix):
        normalized = _normalize_block_spacing(normalized[len(wrapper_prefix):])
    return normalized


def _normalize_tools_policy_prompt(text: str) -> str:
    normalized = _normalize_block_spacing(text)
    if not normalized:
        return ""
    wrapper_prefix = "# TOOLS AND ACTION POLICY"
    if normalized.startswith(wrapper_prefix):
        normalized = _normalize_block_spacing(normalized[len(wrapper_prefix):])
    if normalized.lower() in {"none", "n/a", "no org-specific tool preferences"}:
        return ""
    return normalized


def _build_anchor_spans(prompt_text: str) -> list[tuple[str, str]]:
    prompt_service = PromptService()
    sections = prompt_service.parse_sections(prompt_text)
    prompt_lines = prompt_text.split("\n")
    spans: list[tuple[str, str]] = []
    seen_prompt_names: set[str] = set()

    for section in sections:
        policy_prompt_name = getattr(section, "policy_prompt_name", None)
        if not policy_prompt_name or getattr(section, "heading_level", 0) > 2:
            continue
        if policy_prompt_name in seen_prompt_names:
            continue

        start = max(int(section.line_start) - 1, 0)
        end = int(getattr(section, "policy_anchor_line_end", None) or section.line_end)
        anchor_text = "\n".join(prompt_lines[start:end]).strip()
        if not anchor_text:
            continue

        spans.append((policy_prompt_name, anchor_text))
        seen_prompt_names.add(policy_prompt_name)

    return spans


def extract_prompt_blocks_from_compiled_prompt(prompt_text: str) -> dict[str, str]:
    """
    Partition a compiled Langfuse prompt into the new stored block format.

    Returns:
        {
            "base_prompt": prompt without runtime sections,
            "company_prompt_body": customer-editable middle block,
            "tools_policy_prompt": tool/action policy block,
        }
    """
    base_prompt = _normalize_block_spacing(_strip_runtime_sections(prompt_text))
    spans = _build_anchor_spans(base_prompt)

    company_parts: list[str] = []
    tools_parts: list[str] = []

    for policy_prompt_name, anchor_text in spans:
        normalized_text = _normalize_block_spacing(anchor_text)
        if policy_prompt_name in COMPANY_EDITABLE_PROMPT_NAMES:
            company_parts.append(normalized_text)
        elif policy_prompt_name in TOOL_POLICY_PROMPT_NAMES:
            tools_parts.append(normalized_text)

    return {
        "base_prompt": base_prompt,
        "company_prompt_body": _normalize_company_prompt_body("\n\n".join(company_parts)),
        "tools_policy_prompt": _normalize_tools_policy_prompt("\n\n".join(tools_parts)),
    }


class PromptBlockMigrationDraft(BaseModel):
    synthesis_summary: str = Field(
        description="Brief explanation of how the legacy prompt was mapped into the new block structure."
    )
    company_prompt_body: str = Field(
        description="The org-editable middle prompt body only, without a top-level company wrapper heading."
    )
    tools_policy_prompt: str = Field(
        description="Only org-specific tool preferences or usage preferences. Exclude the global hard tool contract."
    )
    review_notes: list[str] = Field(
        default_factory=list,
        description="Caveats or follow-up notes for human reviewers."
    )


def _build_llm_assist_prompt(
    *,
    base_prompt: str,
    deterministic_company_prompt_body: str,
    deterministic_tools_policy_prompt: str,
    hobbes_proprietary_section: str,
    canonical_tools_policy_section: str,
    include_video_tools: bool,
    include_slides: bool,
    include_documentation: bool,
) -> str:
    return f"""You are migrating a legacy sales-agent prompt into a new prompt architecture.

Target architecture:
1. A global Hobbes proprietary section shared by every organization
2. A company-editable middle prompt body
3. A global tools/action-policy section shared by every organization
4. Hidden runtime asset sections

Your job is to rewrite the extracted org content into two stored fields only:
- company_prompt_body
- tools_policy_prompt

Important:
- The Hobbes proprietary section and the global tools/action policy are already defined elsewhere.
- Do NOT duplicate that global content in your output.
- Keep organization-specific sales flow, positioning, discovery style, objection handling, brand voice, and coaching in company_prompt_body.
- Keep only organization-specific tool preferences in tools_policy_prompt.
- If an org has no meaningful tool-specific preferences beyond the global contract, return an empty string for tools_policy_prompt.
- Preserve intent and important organization-specific facts from the source prompt.
- Do not invent new facts, examples, or policies.
- Do not introduce new product claims, pricing, integrations, or process details that are not present in the source.

What belongs in company_prompt_body:
- company/product positioning
- opening guidance if it is org-specific
- discovery and qualification style
- conversation flow and demo strategy
- objection handling approach
- booking/CTA preferences when they reflect org selling style
- brand personality and example interactions
- org-specific integrations/pricing/FAQ/talk tracks

What belongs in tools_policy_prompt:
- org-specific tool preferences such as preferring docs before scheduling
- org-specific guidance about when to favor video vs slides vs docs
- org-specific presentation preferences such as when to use slides first, which topics should prefer slides, and how heavily this org wants to lean on deck-based storytelling
- org-specific sequencing preferences around tool usage
- org-specific preferences for scheduling tone or timing

What must NOT appear in tools_policy_prompt:
- the generic visibility rule
- generic tool definitions
- generic execution pattern rules
- hard tool semantics that are already covered by the canonical global tools section
- long few-shot examples unless they are truly org-specific and cannot fit naturally elsewhere

Capability constraints for this organization:
- Video tools enabled: {"yes" if include_video_tools else "no"}
- Slide/presentation tools enabled: {"yes" if include_slides else "no"}
- Documentation tools enabled: {"yes" if include_documentation else "no"}

Capability handling rules:
- Never preserve or introduce tool preferences for a capability that is disabled.
- If slides are disabled, remove slide-first, deck-first, pocket-slide, or slide-routing guidance instead of preserving it.
- If video is disabled, remove video-first or demo-segment routing guidance that depends on video playback.
- If documentation is disabled, remove docs-first or docs-routing guidance.
- When a disabled capability appears in the legacy prompt, either drop that preference or translate it into a supported medium only if the source clearly implies an equivalent supported preference.
- Keep tools_policy_prompt grounded in the org's actual enabled toolset.

Normalization requirements:
- company_prompt_body should NOT start with '# COMPANY CONTEXT AND COACHING SECTION'
- tools_policy_prompt should NOT start with '# TOOLS AND ACTION POLICY'
- Prefer preserving useful internal headings inside the company body.
- Keep tools_policy_prompt short when possible.

Compression requirements for company_prompt_body:
- Treat this as an editable coaching block, not a legacy prompt dump.
- Strongly prefer 5-8 sections total.
- Merge overlapping sections rather than preserving every old heading.
- Prefer this rough section order when the content exists: role/positioning/tone, opening, discovery/framework, demo or proof strategy, objections/competitors, pricing/booking/integrations, fallback or escalation.
- Keep the opening near the top of the company block.
- Keep fallback or escalation guidance near the end unless it is inseparable from another org-specific section.
- Place objections and competitor handling after the main discovery/demo guidance, not before it.
- Place pricing, booking, and integration guidance after the core call-flow coaching.
- Preserve exact opening language only when it is clearly intentional and organization-specific.
- Do not preserve standalone ICP, FAQ, or example persona sections unless they add unique coaching behavior that is not already captured elsewhere.
- If FAQs duplicate pricing, integrations, or objection guidance, collapse them into those sections instead of keeping a separate FAQ section.
- If example personas merely restate the discovery or objection guidance, omit them.
- Prefer concise bullets and short paragraphs over long scripted examples.
- Preserve distinctive sales methodology only when it changes how the org wants Hobbes to run calls.
- Eliminate duplicated product claims, repeated commercial framing, and repeated deployment/pricing statements.
- Target a company_prompt_body that is materially shorter and cleaner than the deterministic extraction while still preserving org-specific intent.

Compression requirements for tools_policy_prompt:
- Keep only the org-specific delta from the global tools section.
- Prefer compact routing or preference guidance over prose.
- Omit anything that the global tools section already says well enough.
- If the source prompt indicates that this org prefers slides or presentation-led storytelling for certain questions, preserve that explicitly.
- Preserve org-specific preferences for when pricing, integrations, implementation, or executive overview questions should go to slides before video or docs.

Canonical global Hobbes section:
<hobbes_section>
{hobbes_proprietary_section}
</hobbes_section>

Canonical global tools section:
<global_tools_section>
{canonical_tools_policy_section}
</global_tools_section>

Legacy base prompt after runtime-section stripping:
<legacy_base_prompt>
{base_prompt}
</legacy_base_prompt>

Deterministic extracted company body:
<deterministic_company_prompt_body>
{deterministic_company_prompt_body}
</deterministic_company_prompt_body>

Deterministic extracted tools policy:
<deterministic_tools_policy_prompt>
{deterministic_tools_policy_prompt}
</deterministic_tools_policy_prompt>

Return structured JSON matching the schema only.
"""


def llm_assist_prompt_block_extraction(
    *,
    base_prompt: str,
    deterministic_company_prompt_body: str,
    deterministic_tools_policy_prompt: str,
    hobbes_proprietary_section: str,
    canonical_tools_policy_section: str,
    include_video_tools: bool,
    include_slides: bool,
    include_documentation: bool,
    model: str,
    api_key: str,
) -> PromptBlockMigrationDraft:
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=api_key)
    prompt = _build_llm_assist_prompt(
        base_prompt=base_prompt,
        deterministic_company_prompt_body=deterministic_company_prompt_body,
        deterministic_tools_policy_prompt=deterministic_tools_policy_prompt,
        hobbes_proprietary_section=hobbes_proprietary_section,
        canonical_tools_policy_section=canonical_tools_policy_section,
        include_video_tools=include_video_tools,
        include_slides=include_slides,
        include_documentation=include_documentation,
    )
    config = types.GenerateContentConfig(
        response_mime_type="application/json",
        response_schema=PromptBlockMigrationDraft,
        temperature=0.2,
    )

    attempts = STRUCTURED_OUTPUT_RETRY_ATTEMPTS + 1
    last_error: Exception | None = None
    for attempt in range(attempts):
        try:
            result = client.models.generate_content(
                model=model,
                contents=prompt,
                config=config,
            )
            parsed = getattr(result, "parsed", None)
            if isinstance(parsed, PromptBlockMigrationDraft):
                draft = parsed
            elif isinstance(parsed, dict):
                draft = PromptBlockMigrationDraft.model_validate(parsed)
            else:
                response_text = getattr(result, "text", None)
                if not response_text:
                    raise ValueError("Gemini returned no structured payload text")
                draft = PromptBlockMigrationDraft.model_validate_json(response_text)

            draft.company_prompt_body = _normalize_company_prompt_body(draft.company_prompt_body)
            draft.tools_policy_prompt = _normalize_tools_policy_prompt(draft.tools_policy_prompt)
            return draft
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            if attempt < attempts - 1 and should_retry_structured_output(exc):
                import time

                time.sleep(STRUCTURED_OUTPUT_RETRY_DELAY_SECONDS)
                continue
            break

    raise RuntimeError(f"Failed to LLM-assist prompt block extraction: {last_error}") from last_error


def rebuild_prompt_from_migrated_blocks(
    hobbes_proprietary_section: str,
    company_prompt_body: str,
    tools_policy_prompt: str,
) -> str:
    return _normalize_block_spacing(
        "\n\n".join(
            part
            for part in (
                hobbes_proprietary_section,
                company_prompt_body,
                tools_policy_prompt,
            )
            if isinstance(part, str) and part.strip()
        )
    )


def build_prompt_block_migration_metadata(
    *,
    source_prompt_name: str,
    source_prompt_version: Any,
    source_label: str,
    source_kind: str,
    company_prompt_body: str,
    tools_policy_prompt: str,
    validation_passed: bool | None = None,
    llm_assist_used: bool = False,
    llm_model: str | None = None,
    llm_synthesis_summary: str | None = None,
    llm_review_notes: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "source_prompt_name": source_prompt_name,
        "source_prompt_version": str(source_prompt_version) if source_prompt_version is not None else None,
        "source_label": source_label,
        "source_kind": source_kind,
        "company_prompt_body_chars": len(company_prompt_body or ""),
        "tools_policy_prompt_chars": len(tools_policy_prompt or ""),
        "validation_passed": validation_passed,
        "llm_assist_used": llm_assist_used,
        "llm_model": llm_model,
        "llm_synthesis_summary": llm_synthesis_summary,
        "llm_review_notes": llm_review_notes or [],
    }
