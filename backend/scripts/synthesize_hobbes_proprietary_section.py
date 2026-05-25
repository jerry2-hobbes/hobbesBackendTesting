#!/usr/bin/env python3
"""
Generate a reviewable draft for the canonical Hobbes proprietary prompt section.

This is a review-first synthesis tool:
- fetches the latest Langfuse section prompts
- summarizes them into a single Hobbes-owned top section using Gemini
- writes markdown + JSON artifacts for human review

It does NOT automatically sync the generated draft back to Langfuse.

Usage:
  python -m scripts.synthesize_hobbes_proprietary_section
  python -m scripts.synthesize_hobbes_proprietary_section --label production --scope all
  python -m scripts.synthesize_hobbes_proprietary_section --output reports/prompt_reviews/hobbes_core.md
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from pydantic import BaseModel, Field

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services.langfuse_service import compile_prompt, get_prompt, is_langfuse_available
from services.prompt_section_policy import (
    SECTION_COMPANY,
    SECTION_HYBRID,
    SECTION_LOCKED,
    SectionPolicy,
)
from voice_pipeline.services.evaluation.gemini_retry_utils import (
    STRUCTURED_OUTPUT_RETRY_ATTEMPTS,
    STRUCTURED_OUTPUT_RETRY_DELAY_SECONDS,
    should_retry_structured_output,
)

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "gemini-3.1-pro-preview"
DEFAULT_SCOPE = "curated"
DEFAULT_CURATED_SOURCE_PROMPTS = frozenset(
    {
        "get_voice_conversation_rules",
        "get_guardrails_and_boundaries",
        "get_voice_edge_cases",
        "get_error_recovery",
    }
)
DEFAULT_EXCLUDED_SOURCE_PROMPTS = frozenset(
    {
        "get_custom_instructions",
    }
)
CURRENT_HOBBES_PROMPT_NAME = "get_hobbes_proprietary_section"
SOURCE_PROMPT_POLICY_OVERRIDES: tuple[SectionPolicy, ...] = (
    SectionPolicy("get_voice_conversation_rules", SECTION_LOCKED, locked_intent="Voice-first conversation mechanics."),
    SectionPolicy("get_base_instruction", SECTION_HYBRID, locked_intent="Base product and identity instruction scaffold."),
    SectionPolicy("get_guardrails_and_boundaries", SECTION_HYBRID, locked_intent="Truthfulness, boundaries, and safety guardrails."),
    SectionPolicy("get_structured_conversation_flow", SECTION_COMPANY, company_field="company_prompt_body"),
    SectionPolicy("get_qualification_principles", SECTION_COMPANY, company_field="company_prompt_body"),
    SectionPolicy("get_transition_phrases", SECTION_LOCKED, locked_intent="Universal transition language and pacing."),
    SectionPolicy("get_tool_disambiguation_rules", SECTION_LOCKED, locked_intent="Tool-selection semantics."),
    SectionPolicy("get_tool_trigger_conditions", SECTION_LOCKED, locked_intent="Tool trigger conditions."),
    SectionPolicy("get_tool_usage_instructions", SECTION_LOCKED, locked_intent="Tool usage mechanics."),
    SectionPolicy("get_complete_few_shot_examples", SECTION_LOCKED, locked_intent="Few-shot tool calling patterns."),
    SectionPolicy("get_discovery_driven_demo_selection", SECTION_HYBRID, company_field="company_prompt_body"),
    SectionPolicy("get_brand_personality", SECTION_HYBRID, company_field="company_prompt_body"),
    SectionPolicy("get_objection_handling_framework", SECTION_COMPANY, company_field="company_prompt_body"),
    SectionPolicy("get_booking_instructions", SECTION_COMPANY, company_field="company_prompt_body"),
    SectionPolicy("get_example_interactions", SECTION_COMPANY, company_field="company_prompt_body"),
    SectionPolicy("get_integrations_deployment", SECTION_COMPANY, company_field="company_prompt_body"),
    SectionPolicy("get_pricing_competitors", SECTION_COMPANY, company_field="company_prompt_body"),
    SectionPolicy("get_faq_instructions", SECTION_COMPANY, company_field="company_prompt_body"),
    SectionPolicy("get_voice_edge_cases", SECTION_LOCKED, locked_intent="Voice interruption, silence, and edge-case handling."),
    SectionPolicy("get_error_recovery", SECTION_LOCKED, locked_intent="Error recovery and fallback behavior."),
    SectionPolicy("get_slide_usage_instructions", SECTION_LOCKED, locked_intent="Slide tool semantics."),
    SectionPolicy("get_slide_talk_tracks", SECTION_COMPANY, company_field="tools_policy_prompt"),
    SectionPolicy("get_slide_vs_video_guidance", SECTION_LOCKED, locked_intent="Slide versus video medium selection guidance."),
    SectionPolicy("get_custom_instructions", SECTION_COMPANY, company_field="company_prompt_body"),
)


try:
    from dotenv import load_dotenv

    script_dir = Path(__file__).resolve().parent
    backend_dir = script_dir.parent
    project_root = backend_dir.parent
    env_file = project_root / ".env"
    if env_file.exists():
        load_dotenv(env_file)
except ImportError:
    pass


@dataclass(frozen=True)
class SourcePromptSection:
    prompt_name: str
    section_type: str
    locked_intent: Optional[str]
    company_field: Optional[str]
    required: bool
    version: Optional[str]
    prompt_text: str


class HobbesSectionDraft(BaseModel):
    synthesis_summary: str = Field(
        description="Short explanation of what global Hobbes rules were preserved."
    )
    retained_source_sections: list[str] = Field(
        description="Prompt names whose intent meaningfully survives in the proposed Hobbes section."
    )
    excluded_source_sections: list[str] = Field(
        description="Prompt names intentionally excluded because they are company-specific, tool-specific, or runtime-specific."
    )
    global_principles_preserved: list[str] = Field(
        description="Flat list of high-level principles preserved in the final section."
    )
    review_notes: list[str] = Field(
        default_factory=list,
        description="Any caveats or review notes for a human reviewer."
    )
    proposed_prompt_markdown: str = Field(
        description="The proposed canonical prompt, starting with '# HOBBES PROPRIETARY SECTION'."
    )


def _compile_variables() -> dict[str, str]:
    return {
        "agent_name": "Hobbes",
        "company_name": "Hobbes",
        "contact_email": "team@hihobbes.com",
        "base_instruction_block": "[base_instruction_block]",
        "guardrails_block": "[guardrails_block]",
        "conversation_flow_block": "[conversation_flow_block]",
        "qualification_block": "[qualification_block]",
        "objection_block": "[objection_block]",
        "booking_block": "[booking_block]",
        "example_interactions_block": "[example_interactions_block]",
        "integrations_block": "[integrations_block]",
        "pricing_competitors_block": "[pricing_competitors_block]",
        "faq_block": "[faq_block]",
        "slide_talk_tracks_block": "[slide_talk_tracks_block]",
    }


def _normalize_prompt_text(text: str) -> str:
    normalized = (text or "").replace("\r\n", "\n")
    normalized = "\n".join(line.rstrip() for line in normalized.split("\n"))
    normalized = re.sub(r"\n{3,}", "\n\n", normalized)
    return normalized.strip()


def _normalize_proposed_prompt(text: str) -> str:
    normalized = _normalize_prompt_text(text)
    if not normalized:
        return "# HOBBES PROPRIETARY SECTION"
    if not normalized.startswith("# HOBBES PROPRIETARY SECTION"):
        normalized = "# HOBBES PROPRIETARY SECTION\n\n" + normalized
    return normalized


def _scope_matches(policy: SectionPolicy, scope: str) -> bool:
    if scope == "curated":
        return policy.prompt_name in DEFAULT_CURATED_SOURCE_PROMPTS
    if scope == "all":
        return policy.section_type in {SECTION_LOCKED, SECTION_HYBRID, SECTION_COMPANY}
    if scope == "locked_hybrid":
        return policy.section_type in {SECTION_LOCKED, SECTION_HYBRID}
    if scope == "locked_only":
        return policy.section_type == SECTION_LOCKED
    raise ValueError(f"Unsupported scope '{scope}'")


def _selected_policy_sections(
    scope: str,
    excluded_prompt_names: set[str] | None = None,
) -> list[SectionPolicy]:
    excluded = excluded_prompt_names or set()
    return [
        policy
        for policy in SOURCE_PROMPT_POLICY_OVERRIDES
        if policy.prompt_name not in excluded and _scope_matches(policy, scope)
    ]


def _fetch_source_sections(
    *,
    label: str,
    scope: str,
    excluded_prompt_names: set[str],
) -> tuple[list[SourcePromptSection], list[str]]:
    sections: list[SourcePromptSection] = []
    missing: list[str] = []

    for policy in _selected_policy_sections(scope, excluded_prompt_names):
        prompt_obj = get_prompt(policy.prompt_name, label=label, cache_ttl_seconds=0)
        if not prompt_obj:
            missing.append(policy.prompt_name)
            continue

        compiled_text = compile_prompt(prompt_obj, **_compile_variables())
        raw_text = getattr(prompt_obj, "prompt", "") or ""
        prompt_text = _normalize_prompt_text(compiled_text or raw_text)
        if not prompt_text:
            missing.append(policy.prompt_name)
            continue

        sections.append(
            SourcePromptSection(
                prompt_name=policy.prompt_name,
                section_type=policy.section_type,
                locked_intent=policy.locked_intent,
                company_field=policy.company_field,
                required=policy.required,
                version=str(getattr(prompt_obj, "version", None) or ""),
                prompt_text=prompt_text,
            )
        )

    return sections, missing


def _fetch_current_hobbes_prompt(label: str) -> tuple[str, Optional[str]]:
    prompt_obj = get_prompt(CURRENT_HOBBES_PROMPT_NAME, label=label, cache_ttl_seconds=0)
    if not prompt_obj:
        return "", None
    compiled = compile_prompt(prompt_obj, **_compile_variables())
    version = str(getattr(prompt_obj, "version", None) or "")
    return _normalize_prompt_text(compiled or getattr(prompt_obj, "prompt", "") or ""), version or None


def _render_source_context(sections: list[SourcePromptSection]) -> str:
    parts: list[str] = []
    for section in sections:
        parts.append(
            "\n".join(
                [
                    f"<source_section name=\"{section.prompt_name}\" type=\"{section.section_type}\" required=\"{str(section.required).lower()}\" version=\"{section.version or 'unknown'}\">",
                    f"<locked_intent>{section.locked_intent or ''}</locked_intent>",
                    f"<company_field>{section.company_field or ''}</company_field>",
                    section.prompt_text,
                    "</source_section>",
                ]
            ).strip()
        )
    return "\n\n".join(parts)


def _build_synthesis_prompt(sections: list[SourcePromptSection]) -> str:
    source_names = ", ".join(section.prompt_name for section in sections)
    return f"""You are consolidating a legacy sales-agent prompt into one canonical top section.

Your task is to synthesize a single reusable prompt block named exactly:
# HOBBES PROPRIETARY SECTION

This section must be identical across organizations. It is Hobbes-owned and not customer-editable.

Use the source sections below to infer the global Hobbes operating rules and runtime behavior.

This is NOT the place for sales methodology, company strategy, qualification flow, objection handling strategy, or demo sequencing.
Think of this section as the Hobbes operating system layer for every org.

Hard requirements:
- Preserve cross-org behavior and guardrails.
- Remove duplication and tighten the organization.
- Keep the output in system-instruction voice.
- Keep the result concise but complete enough to replace the current top-of-prompt core.
- Favor lightweight runtime mechanics over persuasive playbooks.
- Prefer principles over brittle thresholds. Avoid exact numeric limits unless truly universal.
- Do not encode a fixed sales methodology.

What belongs in the final section:
- instruction hierarchy and what this block is responsible for
- voice-first conversation rules
- truthfulness and safety/guardrail behavior
- generic interaction mechanics and instruction precedence
- cross-org edge-case handling
- recovery behavior when the model or tools go off path

What must NOT appear in the final section:
- discovery frameworks
- qualification criteria or sales stages
- objection-handling frameworks
- demo sequencing or pitch strategy
- closing, booking, CTA, or handoff playbooks
- company-specific product facts
- pricing, competitors, integrations, FAQ answers, ICP definitions, use cases
- booking or CTA policy that varies by customer
- tool trigger rules, few-shot examples, or tool-specific action semantics
- runtime asset catalogs, slides, documents, videos, segments
- customer-editable customization language

Important separation rule:
- Tools/action policy lives in a separate tools block.
- Company context and coaching live in a separate editable middle block.
- The proposed Hobbes section should only keep rules that should stay global across every org.
- Org/company sections are allowed to define sales flow and usage style.
- Runtime asset sections provide factual content catalogs.
- Truthfulness, safety, and non-fabrication rules remain non-overridable.

Source prompt names included in this synthesis:
{source_names}

Return structured JSON matching the schema. In proposed_prompt_markdown:
- begin exactly with '# HOBBES PROPRIETARY SECTION'
- use 4-6 '##' subsections
- include one subsection that makes the instruction hierarchy explicit
- avoid organization-specific placeholders
- do not include code fences
- prefer short imperative prose; only use bullets when they improve precision
- do not include exact escalation destinations like specific teams or departments
- do not include reset questions like "what's your main goal today?"

<source_sections>
{_render_source_context(sections)}
</source_sections>
"""


def _parse_draft_response(result: Any) -> HobbesSectionDraft:
    parsed = getattr(result, "parsed", None)
    if isinstance(parsed, HobbesSectionDraft):
        draft = parsed
    elif isinstance(parsed, dict):
        draft = HobbesSectionDraft.model_validate(parsed)
    else:
        response_text = getattr(result, "text", None)
        if not response_text:
            raise ValueError("Gemini returned no structured payload text")
        draft = HobbesSectionDraft.model_validate_json(response_text)

    draft.proposed_prompt_markdown = _normalize_proposed_prompt(draft.proposed_prompt_markdown)
    return draft


def _generate_draft(
    *,
    sections: list[SourcePromptSection],
    model: str,
    api_key: str,
) -> HobbesSectionDraft:
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=api_key)
    prompt = _build_synthesis_prompt(sections)
    config = types.GenerateContentConfig(
        response_mime_type="application/json",
        response_schema=HobbesSectionDraft,
        temperature=0.2,
        max_output_tokens=8192,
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
            return _parse_draft_response(result)
        except Exception as exc:  # noqa: BLE001 - surface failures in report
            last_error = exc
            if attempt < attempts - 1 and should_retry_structured_output(exc):
                logger.warning(
                    "Structured synthesis response was invalid, retrying once: %s",
                    exc,
                )
                import time

                time.sleep(STRUCTURED_OUTPUT_RETRY_DELAY_SECONDS)
                continue
            break

    raise RuntimeError(f"Failed to synthesize Hobbes section draft: {last_error}") from last_error


def _default_output_path(label: str) -> Path:
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return Path("reports/prompt_reviews") / f"hobbes_proprietary_section_draft_{label}_{ts}.md"


def _json_output_path(markdown_path: Path) -> Path:
    return markdown_path.with_suffix(".json")


def _render_report(
    *,
    label: str,
    scope: str,
    model: str,
    sections: list[SourcePromptSection],
    missing_sections: list[str],
    current_hobbes_prompt: str,
    current_hobbes_version: Optional[str],
    draft: HobbesSectionDraft,
) -> str:
    lines: list[str] = []
    lines.append("# Hobbes Proprietary Section Draft")
    lines.append("")
    lines.append(f"- Generated (UTC): `{datetime.now(timezone.utc).isoformat()}`")
    lines.append(f"- Langfuse label: `{label}`")
    lines.append(f"- Synthesis scope: `{scope}`")
    lines.append(f"- Model: `{model}`")
    lines.append(f"- Source sections loaded: {len(sections)}")
    lines.append(f"- Missing source sections: {len(missing_sections)}")
    lines.append("")

    if missing_sections:
        lines.append("## Missing Source Sections")
        for name in missing_sections:
            lines.append(f"- `{name}`")
        lines.append("")

    lines.append("## Source Sections")
    for section in sections:
        lines.append(
            "- `{}` type=`{}` version=`{}` required={} {}".format(
                section.prompt_name,
                section.section_type,
                section.version or "unknown",
                section.required,
                f"locked_intent={section.locked_intent!r}" if section.locked_intent else "",
            ).rstrip()
        )
    lines.append("")

    lines.append("## Synthesis Summary")
    lines.append(draft.synthesis_summary)
    lines.append("")

    lines.append("## Preserved Principles")
    for item in draft.global_principles_preserved:
        lines.append(f"- {item}")
    lines.append("")

    lines.append("## Retained Source Sections")
    for name in draft.retained_source_sections:
        lines.append(f"- `{name}`")
    lines.append("")

    lines.append("## Excluded Source Sections")
    for name in draft.excluded_source_sections:
        lines.append(f"- `{name}`")
    lines.append("")

    if draft.review_notes:
        lines.append("## Review Notes")
        for note in draft.review_notes:
            lines.append(f"- {note}")
        lines.append("")

    if current_hobbes_prompt:
        lines.append("## Current Langfuse Hobbes Section")
        lines.append(f"- Version: `{current_hobbes_version or 'unknown'}`")
        lines.append("")
        lines.append("```md")
        lines.append(current_hobbes_prompt)
        lines.append("```")
        lines.append("")

    lines.append("## Proposed Hobbes Section")
    lines.append("```md")
    lines.append(draft.proposed_prompt_markdown)
    lines.append("```")
    lines.append("")

    return "\n".join(lines)


def _write_outputs(
    *,
    markdown_path: Path,
    report_text: str,
    draft: HobbesSectionDraft,
    sections: list[SourcePromptSection],
    missing_sections: list[str],
    label: str,
    scope: str,
    model: str,
) -> tuple[Path, Path]:
    markdown_path.parent.mkdir(parents=True, exist_ok=True)
    markdown_path.write_text(report_text, encoding="utf-8")

    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "langfuse_label": label,
        "scope": scope,
        "model": model,
        "source_sections": [
            {
                "prompt_name": section.prompt_name,
                "section_type": section.section_type,
                "locked_intent": section.locked_intent,
                "company_field": section.company_field,
                "required": section.required,
                "version": section.version,
            }
            for section in sections
        ],
        "missing_sections": missing_sections,
        "draft": draft.model_dump(mode="json"),
    }
    json_path = _json_output_path(markdown_path)
    json_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return markdown_path, json_path


def main() -> int:
    parser = argparse.ArgumentParser(description="Synthesize a draft Hobbes proprietary section from live Langfuse prompts")
    parser.add_argument("--label", default="production", help="Langfuse label to read from")
    parser.add_argument(
        "--scope",
        choices=["curated", "all", "locked_hybrid", "locked_only"],
        default=DEFAULT_SCOPE,
        help="Which active section types to use as synthesis source",
    )
    parser.add_argument("--model", default=DEFAULT_MODEL, help="Gemini model to use")
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Markdown report output path (defaults to reports/prompt_reviews/...)",
    )
    parser.add_argument(
        "--exclude-prompt",
        action="append",
        default=[],
        help="Prompt name to exclude from source synthesis input (repeatable)",
    )
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")

    if not is_langfuse_available():
        logger.error("Langfuse is not available. Check LANGFUSE credentials/config.")
        return 2

    api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    if not api_key:
        logger.error("Missing GEMINI_API_KEY / GOOGLE_API_KEY for synthesis")
        return 2

    excluded_prompt_names = set(DEFAULT_EXCLUDED_SOURCE_PROMPTS)
    excluded_prompt_names.update(args.exclude_prompt)

    sections, missing_sections = _fetch_source_sections(
        label=args.label,
        scope=args.scope,
        excluded_prompt_names=excluded_prompt_names,
    )
    if not sections:
        logger.error("No source sections were loaded from Langfuse.")
        return 2

    draft = _generate_draft(
        sections=sections,
        model=args.model,
        api_key=api_key,
    )
    current_hobbes_prompt, current_hobbes_version = _fetch_current_hobbes_prompt(args.label)

    output_path = args.output or _default_output_path(args.label)
    report_text = _render_report(
        label=args.label,
        scope=args.scope,
        model=args.model,
        sections=sections,
        missing_sections=missing_sections,
        current_hobbes_prompt=current_hobbes_prompt,
        current_hobbes_version=current_hobbes_version,
        draft=draft,
    )
    markdown_path, json_path = _write_outputs(
        markdown_path=output_path,
        report_text=report_text,
        draft=draft,
        sections=sections,
        missing_sections=missing_sections,
        label=args.label,
        scope=args.scope,
        model=args.model,
    )

    print(markdown_path)
    print(json_path)
    print(
        "summary:",
        f"sections={len(sections)}",
        f"missing={len(missing_sections)}",
        f"retained={len(draft.retained_source_sections)}",
        f"excluded={len(draft.excluded_source_sections)}",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
