"""
Correction Agent.

Takes feedback analysis and produces structured change directives (add/remove/modify).
"""

import json
import logging
import asyncio
import random
import re
from typing import Literal, Optional
from uuid import uuid4

from prompt_optimizer.schemas.models import (
    FeedbackOutput,
    PromptChange,
    CorrectionOutput,
    ChangeAction,
)
from prompt_optimizer.services.prompt_service import PromptSection
from prompt_optimizer.config import (
    DEFAULT_LLM_CONFIG,
    generate_optimizer_text,
    get_optimizer_llm_client,
)

logger = logging.getLogger(__name__)

_GREETING_FOCUS_RE = re.compile(
    r"\b(greeting|opening|intro|first response|first message|welcome|first turn)\b",
    re.IGNORECASE,
)


CORRECTION_AGENT_PROMPT = """You are an expert prompt engineer creating targeted modifications to fix identified issues.

## TASK
Based on the failure analysis, produce specific, surgical changes to the prompt. Changes must be minimal and targeted.

## INPUT

### Failure Analysis
{feedback_summary}

### Failure Patterns (ranked by severity)
{failure_patterns}

### Responsible Sections
{responsible_sections}

### Current Prompt Section Inventory
{prompt_section_inventory}

{run_specific_guidance}### Original Prompt
```
{original_prompt}
```

## CONSTRAINTS
- Maximum {max_changes} changes allowed
- Maximum {max_scope_percent}% of the prompt can be modified
- Changes must directly address the identified failure patterns
- Preserve the overall structure and formatting of the prompt
- Be conservative - only change what's necessary
- LOCKED sections are diagnostic only and may not be edited
- HYBRID sections may only edit the company-owned range described in the section metadata
- COMPANY sections may only be edited within their section boundaries

## INSTRUCTIONS

1. For each responsible section, determine the minimum changes needed
2. Choose the appropriate action:
   - **MODIFY**: Default choice. Use this when an existing editable section already covers the topic and just needs better wording, stronger guidance, updated facts, or a fuller version of placeholder text.
   - **ADD**: Use this only when the needed guidance does not fit cleanly into any existing editable section, or when the section metadata explicitly requires appending a new organization-preferences block.
   - **REMOVE**: Use this only to delete outdated or conflicting guidance. If you are rewriting or improving existing content, use MODIFY instead.
3. Do not create duplicate headings or parallel sections when a matching editable section already exists. If "## OPENING", "## DISCOVERY FRAMEWORK", "## FAQ", etc. already exists, improve that section with MODIFY instead of adding another copy.
4. If a section exists but is thin, vague, or placeholder-like, treat that as a MODIFY target, not a reason to ADD a second section with the same purpose.
5. When you use ADD for a genuinely new subsection, include the full heading in `new_text` and place it adjacent to the most relevant existing section.
6. Prioritize high-severity issues
7. Ensure changes don't introduce new problems

## OUTPUT FORMAT

Return a JSON object with this exact structure:
```json
{{
  "changes": [
    {{
      "change_id": "C1",
      "action": "add|remove|modify",
      "section_name": "GUARDRAILS",
      "section_header": "## GUARDRAILS AND BOUNDARIES",
      "anchor_header": "## GUARDRAILS AND BOUNDARIES",
      "anchor_text": "If the prospect asks about unsupported tools, be transparent and offer the closest supported workflow.",
      "insertion_position": "after",
      "line_start": 105,
      "line_end": 110,
      "original_text": "Text being replaced (for modify/remove)",
      "new_text": "New text to insert (for add/modify)",
      "rationale": "Customer-friendly explanation of what this change improves — e.g. 'This helps your agent ask deeper discovery questions before jumping into the demo.'",
      "related_patterns": ["P1", "P2"],
      "priority": 1
    }}
  ],
  "summary": "Brief conversational summary of all changes, written for a non-technical user",
  "total_lines_affected": 15,
  "change_scope_percent": 5.2,
  "warnings": ["Any warnings about the changes"]
}}
```

IMPORTANT:
- Prefer anchor_header and/or anchor_text to describe where the change belongs in the freeform prompt
- line_start and line_end are optional hints when you know the exact location; include them when helpful, but do not invent them
- For MODIFY and REMOVE, anchor_text should match the current prompt EXACTLY when possible
- For ADD, include insertion_position (`before`, `after`, or `append`) whenever you use anchor_header or anchor_text
- new_text should be complete and properly formatted
- Each change must have a clear rationale linking to failure patterns
- Priority 1 is highest, 5 is lowest
- Write rationales in plain, customer-friendly language — explain how the change will improve agent behavior in conversations
- Frame rationales as benefits (e.g. "This will help your agent...") rather than referencing internal pattern IDs
- If a user improvement request was provided in the run-specific guidance, reference it in the summary and relevant rationales
- Write the summary as if you are talking to the user: "I made 3 changes to improve how your agent handles..." not "3 modifications were applied to sections..."
"""


class CorrectionAgent:
    """
    Produces structured change directives based on feedback analysis.
    
    Uses the shared optimizer LLM to:
    - Generate specific add/remove/modify instructions
    - Validate changes against the original prompt
    - Ensure changes are minimal and targeted
    """
    
    def __init__(
        self,
        model: Optional[str] = None,
        temperature: Optional[float] = None,
    ):
        """
        Initialize the correction agent.
        
        Args:
            model: Model to use (defaults to shared config)
            temperature: Model temperature (defaults to shared config)
        """
        self.model = model or DEFAULT_LLM_CONFIG.model
        self.temperature = temperature if temperature is not None else DEFAULT_LLM_CONFIG.temperature
        self._client = None
    
    def _get_client(self):
        """Get or initialize the optimizer LLM client using shared configuration."""
        if self._client is not None:
            return self._client
        
        self._client = get_optimizer_llm_client()
        return self._client
    
    def _format_failure_patterns(self, feedback: FeedbackOutput) -> str:
        """Format failure patterns for the prompt."""
        patterns = []
        
        for pattern in feedback.failure_patterns:
            patterns.append(
                f"### {pattern.pattern_id}: {pattern.pattern_name} (Severity: {pattern.severity})\n"
                f"- Description: {pattern.description}\n"
                f"- Evaluators: {', '.join(pattern.evaluators_affected)}"
            )
        
        return "\n\n".join(patterns) if patterns else "No patterns identified"
    
    def _format_responsible_sections(self, feedback: FeedbackOutput) -> str:
        """Format responsible sections for the prompt."""
        sections = []

        for section in feedback.responsible_sections:
            policy_lines = []
            if section.section_type:
                policy_lines.append(f"Policy: {section.section_type}")
            if section.policy_prompt_name:
                policy_lines.append(f"Canonical section: `{section.policy_prompt_name}`")
            if section.policy_anchor_name:
                policy_lines.append(f"Policy anchor: {section.policy_anchor_name}")
            if section.editable_notes:
                policy_lines.append(f"Editability: {section.editable_notes}")
            if section.recommended_action:
                policy_lines.append(f"Recommended action: {section.recommended_action}")
            if section.change_strategy:
                policy_lines.append(f"Change strategy: {section.change_strategy}")

            policy_block = "\n".join(policy_lines)
            if policy_block:
                policy_block = policy_block + "\n"

            issues = "\n".join(f"  - {issue}" for issue in section.issues)
            sections.append(
                f"### {section.section_name} (Lines {section.line_start}-{section.line_end})\n"
                f"Header: `{section.section_header}`\n"
                f"{policy_block}"
                f"Issues:\n{issues}\n"
                f"Related patterns: {', '.join(section.related_patterns)}\n"
                f"Confidence: {section.confidence:.0%}"
            )

        return "\n\n".join(sections) if sections else "No sections identified"

    def _format_prompt_section_inventory(self, prompt_sections: list[PromptSection]) -> str:
        """Summarize the editable structure so action selection can be grounded."""
        inventory: list[str] = []
        for section in prompt_sections:
            metadata = []
            if section.policy_prompt_name:
                metadata.append(f"Canonical section: `{section.policy_prompt_name}`")
            if section.section_type:
                metadata.append(f"Policy: {section.section_type}")
            if section.edit_mode:
                metadata.append(f"Edit mode: {section.edit_mode}")
            if section.editable_notes:
                metadata.append(f"Notes: {section.editable_notes}")

            metadata_block = "\n".join(metadata)
            if metadata_block:
                metadata_block = metadata_block + "\n"

            inventory.append(
                f"### {section.name} (Lines {section.line_start}-{section.line_end})\n"
                f"Header: `{section.header}`\n"
                f"{metadata_block}"
            )

        return "\n\n".join(inventory) if inventory else "No prompt sections available"

    @staticmethod
    def _normalize_section_label(value: str | None) -> str:
        return (value or "").upper().replace("-", "_").replace(" ", "_").strip("_")

    def _extract_markdown_headers(self, text: str | None) -> list[str]:
        """Return normalized markdown headings found in text."""
        if not text:
            return []

        headers: list[str] = []
        for raw_line in text.splitlines():
            stripped = raw_line.strip()
            if not stripped.startswith("#"):
                continue
            normalized = self._normalize_section_label(
                re.sub(r"^#+\s*", "", stripped)
            )
            if normalized:
                headers.append(normalized)
        return headers

    def _existing_headers_for_anchor(
        self,
        *,
        prompt_sections: list[PromptSection],
        section: PromptSection,
    ) -> set[str]:
        """Collect normalized headings that already exist in the target anchor."""
        anchor_name = section.policy_anchor_name or section.name
        headers = set()
        for candidate in prompt_sections:
            if (candidate.policy_anchor_name or candidate.name) != anchor_name:
                continue
            for normalized_header in self._extract_markdown_headers(candidate.header):
                headers.add(normalized_header)
        return headers

    @staticmethod
    def _change_overlaps_section(change: PromptChange, section: PromptSection) -> bool:
        if change.line_start is None:
            return False
        change_end = change.line_end or change.line_start
        return not (change_end < section.line_start or change.line_start > section.line_end)

    @staticmethod
    def _line_hint(change: PromptChange) -> int:
        return change.line_start or 1

    @staticmethod
    def _line_hint_end(change: PromptChange) -> int:
        return change.line_end or change.line_start or 1

    def _same_anchor_family(self, left: PromptSection, right: PromptSection) -> bool:
        return (
            left.policy_anchor_name or left.name
        ) == (
            right.policy_anchor_name or right.name
        )

    def _find_section_by_header(
        self,
        *,
        prompt_sections: list[PromptSection],
        base_section: PromptSection,
        header: str | None,
    ) -> Optional[PromptSection]:
        normalized_header = self._normalize_section_label(header)
        if not normalized_header:
            return None

        same_anchor_matches = [
            section
            for section in prompt_sections
            if self._same_anchor_family(section, base_section)
            and self._normalize_section_label(section.header) == normalized_header
        ]
        if len(same_anchor_matches) == 1:
            return same_anchor_matches[0]
        if same_anchor_matches:
            return min(same_anchor_matches, key=lambda section: section.line_start)

        global_matches = [
            section
            for section in prompt_sections
            if self._normalize_section_label(section.header) == normalized_header
        ]
        if len(global_matches) == 1:
            return global_matches[0]
        if global_matches:
            return min(global_matches, key=lambda section: section.line_start)

        return None

    def _find_text_location(
        self,
        *,
        lines: list[str],
        text: str | None,
        search_start: int,
        search_end: int,
        hint_start: int | None = None,
    ) -> Optional[tuple[int, int]]:
        if not text:
            return None

        text_normalized = text.strip()
        if not text_normalized:
            return None

        text_lines = text_normalized.split("\n")
        search_start_idx = max(0, search_start - 1)
        search_end_idx = min(len(lines), search_end)
        hint_idx = max(search_start_idx, min(search_end_idx - 1, (hint_start or search_start) - 1))

        candidate_indices: list[int] = []
        if search_start_idx <= hint_idx < search_end_idx:
            candidate_indices.append(hint_idx)

        for idx in range(search_start_idx, search_end_idx):
            if idx not in candidate_indices:
                candidate_indices.append(idx)

        for start_idx in candidate_indices:
            end_idx = start_idx + len(text_lines)
            if end_idx > search_end_idx:
                continue
            window = [line.strip() for line in lines[start_idx:end_idx]]
            if window == [line.strip() for line in text_lines]:
                return start_idx + 1, end_idx

        return None

    def _resolve_change_bounds(
        self,
        *,
        change: PromptChange,
        section: PromptSection,
        prompt_sections: list[PromptSection],
        lines: list[str],
    ) -> Optional[tuple[int, int]]:
        search_start = section.line_start
        search_end = section.line_end

        anchor_match = self._find_text_location(
            lines=lines,
            text=change.anchor_text,
            search_start=search_start,
            search_end=search_end,
            hint_start=change.line_start,
        )
        if anchor_match:
            return anchor_match

        original_match = self._find_text_location(
            lines=lines,
            text=change.original_text,
            search_start=search_start,
            search_end=search_end,
            hint_start=change.line_start,
        )
        if original_match:
            return original_match

        anchor_section = self._find_section_by_header(
            prompt_sections=prompt_sections,
            base_section=section,
            header=change.anchor_header,
        )
        if anchor_section:
            return anchor_section.line_start, anchor_section.line_end

        if change.line_start is not None:
            return change.line_start, change.line_end or change.line_start

        return None

    def _resolve_add_insertion_line(
        self,
        *,
        change: PromptChange,
        section: PromptSection,
        prompt_sections: list[PromptSection],
        lines: list[str],
    ) -> Optional[int]:
        position = (change.insertion_position or "").lower()

        anchor_match = self._find_text_location(
            lines=lines,
            text=change.anchor_text,
            search_start=section.line_start,
            search_end=section.line_end,
            hint_start=change.line_start,
        )
        if anchor_match:
            start_line, end_line = anchor_match
            if position == "before":
                return start_line
            if position in {"after", "append", ""}:
                return end_line + 1

        anchor_section = self._find_section_by_header(
            prompt_sections=prompt_sections,
            base_section=section,
            header=change.anchor_header or section.header,
        )
        if anchor_section:
            if position == "before":
                return anchor_section.line_start
            if position in {"after", "append", ""}:
                return anchor_section.line_end + 1

        if position == "append":
            return (section.editable_line_end or section.line_end) + 1

        return change.line_start

    def _find_matching_section(
        self,
        prompt_sections: list[PromptSection],
        change: PromptChange,
    ) -> Optional[PromptSection]:
        """Resolve a proposed change to the authoritative parsed prompt section."""
        normalized_name = self._normalize_section_label(change.section_name)
        normalized_header = self._normalize_section_label(change.section_header)

        exact_header_matches = [
            section
            for section in prompt_sections
            if normalized_header and self._normalize_section_label(section.header) == normalized_header
        ]
        exact_name_matches = [
            section
            for section in prompt_sections
            if normalized_name and self._normalize_section_label(section.name) == normalized_name
        ]
        prefix_name_matches = [
            section
            for section in prompt_sections
            if normalized_name and (
                self._normalize_section_label(section.name).startswith(f"{normalized_name}_")
                or normalized_name.startswith(f"{self._normalize_section_label(section.name)}_")
            )
        ]
        overlapping_matches = [
            section
            for section in prompt_sections
            if self._change_overlaps_section(change, section)
        ]

        for candidates in (
            exact_header_matches,
            exact_name_matches,
            prefix_name_matches,
            overlapping_matches,
        ):
            if not candidates:
                continue
            if len(candidates) == 1:
                return candidates[0]

            overlapping_candidates = [
                section for section in candidates if self._change_overlaps_section(change, section)
            ]
            if len(overlapping_candidates) == 1:
                return overlapping_candidates[0]
            if overlapping_candidates:
                candidates = overlapping_candidates

            # Generic subsection labels such as COMPANY_SPECIFIC_INSTRUCTIONS can
            # appear multiple times. When that happens, prefer the closest match
            # to the proposed line numbers rather than the first section in the file.
            return min(
                candidates,
                key=lambda section: (
                    0 if self._change_overlaps_section(change, section) else 1,
                    abs(section.line_start - self._line_hint(change)),
                    abs(section.line_end - self._line_hint_end(change)),
                ),
            )

        return None

    def _build_target_policy_guidance(
        self,
        *,
        feedback: FeedbackOutput,
        target_policy_prompt_names: list[str] | None,
        prompt_sections: list[PromptSection],
    ) -> str:
        allowed_policy_order = list(target_policy_prompt_names or [])
        if not allowed_policy_order:
            return ""

        section_by_policy: dict[str, list[PromptSection]] = {}
        for section in prompt_sections:
            if section.policy_prompt_name:
                section_by_policy.setdefault(section.policy_prompt_name, []).append(section)

        requested_pattern_present = any(
            pattern.pattern_id == "requested_change" for pattern in feedback.failure_patterns
        )

        guidance_lines = ["- Primary editable target sections for this run, in priority order:"]
        for policy_name in allowed_policy_order:
            matching_sections = section_by_policy.get(policy_name) or []
            if matching_sections:
                section_names = ", ".join(section.name for section in matching_sections)
                guidance_lines.append(f"  - `{policy_name}` via section(s): {section_names}")
            else:
                guidance_lines.append(f"  - `{policy_name}`")

        if requested_pattern_present:
            guidance_lines.extend(
                [
                    "- Treat the `requested_change` pattern as the primary objective for this run.",
                    "- Use score/evidence-derived patterns to sharpen or validate the requested rewrite, not to redirect edits into unrelated sections.",
                    "- If multiple allowed target sections are available, propose changes in the same priority order listed above.",
                ]
            )

        return "\n".join(guidance_lines)

    def _sort_changes_by_policy_priority(
        self,
        *,
        changes: list[PromptChange],
        prompt_sections: list[PromptSection],
        target_policy_prompt_names: list[str] | None,
    ) -> list[PromptChange]:
        allowed_policy_order = list(target_policy_prompt_names or [])
        if not allowed_policy_order:
            return sorted(
                changes,
                key=lambda change: (change.priority, self._line_hint(change), change.change_id),
            )

        policy_order = {name: index for index, name in enumerate(allowed_policy_order)}

        def _sort_key(change: PromptChange) -> tuple[int, int, int, str]:
            section = self._find_matching_section(prompt_sections, change)
            policy_name = section.policy_prompt_name if section else None
            return (
                policy_order.get(policy_name, len(policy_order)),
                self._line_hint(change),
                change.priority,
                change.change_id,
            )

        return sorted(changes, key=_sort_key)

    def _required_policy_targets(
        self,
        *,
        feedback: FeedbackOutput,
        prompt_sections: list[PromptSection],
        optimization_intent: Literal["score_driven", "targeted_revision"],
        improvement_request: Optional[str],
        improvement_focus_summary: Optional[str],
        target_policy_prompt_names: Optional[list[str]],
    ) -> list[str]:
        if optimization_intent != "targeted_revision":
            return []

        relevant_text = " ".join(
            part for part in [improvement_request or "", improvement_focus_summary or ""] if part
        )
        if not _GREETING_FOCUS_RE.search(relevant_text):
            return []

        return [
            policy_name
            for policy_name in list(target_policy_prompt_names or [])
            if policy_name == "company_prompt_body"
        ]

    def _changes_cover_required_policies(
        self,
        *,
        changes: list[PromptChange],
        prompt_sections: list[PromptSection],
        required_policy_names: list[str],
    ) -> list[str]:
        if not required_policy_names:
            return []

        covered_policy_names: set[str] = set()
        for change in changes:
            section = self._find_matching_section(prompt_sections, change)
            if section and section.policy_prompt_name:
                covered_policy_names.add(section.policy_prompt_name)

        return [
            policy_name for policy_name in required_policy_names
            if policy_name not in covered_policy_names
        ]

    def _build_required_policy_guidance(
        self,
        *,
        required_policy_names: list[str],
        prompt_sections: list[PromptSection],
        missing_policy_names: Optional[list[str]] = None,
    ) -> str:
        policies = missing_policy_names or required_policy_names
        if not policies:
            return ""

        section_by_policy: dict[str, list[str]] = {}
        for section in prompt_sections:
            if section.policy_prompt_name:
                section_by_policy.setdefault(section.policy_prompt_name, []).append(section.name)

        guidance_lines = [
            "- Mandatory target coverage for this run:",
        ]
        for policy_name in policies:
            section_names = ", ".join(section_by_policy.get(policy_name) or [])
            if section_names:
                guidance_lines.append(
                    f"  - `{policy_name}` via section(s): {section_names}"
                )
            else:
                guidance_lines.append(f"  - `{policy_name}`")
        guidance_lines.extend(
            [
                "- You must return at least one valid change in every mandatory target section listed above.",
                "- If a mandatory section is thin or placeholder-like, replace it with concrete section text instead of skipping it.",
            ]
        )
        return "\n".join(guidance_lines)

    def _requires_opening_section_change(
        self,
        *,
        optimization_intent: Literal["score_driven", "targeted_revision"],
        improvement_request: Optional[str],
        improvement_focus_summary: Optional[str],
    ) -> bool:
        if optimization_intent != "targeted_revision":
            return False
        relevant_text = " ".join(
            part for part in [improvement_request or "", improvement_focus_summary or ""] if part
        )
        return bool(_GREETING_FOCUS_RE.search(relevant_text))

    def _changes_cover_opening_section(
        self,
        *,
        changes: list[PromptChange],
        prompt_sections: list[PromptSection],
    ) -> bool:
        for change in changes:
            section = self._find_matching_section(prompt_sections, change)
            if not section:
                continue
            normalized_name = self._normalize_section_label(section.name)
            normalized_header = self._normalize_section_label(section.header)
            if "OPENING" in normalized_name or "OPENING" in normalized_header:
                return True
        return False

    def _is_transient_llm_error(self, exc: Exception) -> bool:
        """Return True for retryable model/backend failures."""
        if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
            return True
        text = str(exc or "").lower()
        transient_markers = (
            "503",
            "unavailable",
            "service unavailable",
            "temporarily",
            "timeout",
            "timed out",
            "deadline exceeded",
            "resource_exhausted",
            "429",
            "internal",
            "connection",
        )
        return any(marker in text for marker in transient_markers)

    def _normalize_result_payload(self, parsed: object) -> dict:
        """Coerce provider JSON into the expected top-level object shape."""
        if isinstance(parsed, dict):
            return parsed

        if isinstance(parsed, list):
            if len(parsed) == 1 and isinstance(parsed[0], dict):
                first = parsed[0]
                if any(key in first for key in ("changes", "summary", "warnings")):
                    return first

            if all(isinstance(item, dict) for item in parsed):
                return {
                    "changes": parsed,
                    "summary": "Changes generated",
                    "warnings": [
                        "Model returned a top-level JSON array; normalized to the expected object shape."
                    ],
                }

        return {}

    async def _generate_corrections_json(self, client: object, prompt: str) -> dict:
        """Generate correction JSON with retry handling for transient failures."""
        max_retries = max(1, int(DEFAULT_LLM_CONFIG.max_retries))
        base_delay = max(0.2, float(DEFAULT_LLM_CONFIG.retry_delay))
        timeout_seconds = max(5.0, float(DEFAULT_LLM_CONFIG.timeout_seconds))
        last_error: Exception | None = None

        for attempt in range(max_retries):
            current_error: Exception | None = None
            try:
                raw_text = await generate_optimizer_text(
                    client,
                    model=self.model,
                    prompt=prompt,
                    temperature=self.temperature,
                    timeout_seconds=timeout_seconds,
                )
                parsed = self._normalize_result_payload(
                    self._parse_json_response(raw_text)
                )
                if parsed.get("changes"):
                    return parsed

                # Empty response can be transient for long outputs; retry if possible.
                if attempt < max_retries - 1:
                    delay = base_delay * (2 ** attempt) + random.uniform(0, 0.5)
                    logger.warning(
                        "Correction agent returned no changes (attempt %s/%s). Retrying in %.1fs...",
                        attempt + 1,
                        max_retries,
                        delay,
                    )
                    await asyncio.sleep(delay)
                    continue
                return parsed
            except Exception as exc:
                current_error = exc

            last_error = current_error
            should_retry = attempt < max_retries - 1 and self._is_transient_llm_error(current_error)
            if not should_retry:
                raise current_error
            delay = base_delay * (2 ** attempt) + random.uniform(0, 0.5)
            logger.warning(
                "Correction agent transient failure (attempt %s/%s): %s. Retrying in %.1fs...",
                attempt + 1,
                max_retries,
                current_error,
                delay,
            )
            await asyncio.sleep(delay)

        raise RuntimeError(str(last_error or "unknown correction generation error"))

    async def _generate_corrections_json_with_options(
        self,
        client: object,
        prompt: str,
        *,
        timeout_seconds: float,
        reasoning_effort: str,
        max_retries: int,
    ) -> dict:
        """Generate correction JSON with caller-provided runtime options."""
        base_delay = max(0.2, float(DEFAULT_LLM_CONFIG.retry_delay))
        timeout_seconds = max(5.0, float(timeout_seconds))
        max_retries = max(1, int(max_retries))
        last_error: Exception | None = None

        for attempt in range(max_retries):
            current_error: Exception | None = None
            try:
                raw_text = await generate_optimizer_text(
                    client,
                    model=self.model,
                    prompt=prompt,
                    temperature=self.temperature,
                    timeout_seconds=timeout_seconds,
                    reasoning_effort=reasoning_effort,
                )
                parsed = self._normalize_result_payload(
                    self._parse_json_response(raw_text)
                )
                if parsed.get("changes"):
                    return parsed

                if attempt < max_retries - 1:
                    delay = base_delay * (2 ** attempt) + random.uniform(0, 0.5)
                    logger.warning(
                        "Correction agent returned no changes (attempt %s/%s). Retrying in %.1fs...",
                        attempt + 1,
                        max_retries,
                        delay,
                    )
                    await asyncio.sleep(delay)
                    continue
                return parsed
            except Exception as exc:
                current_error = exc

            last_error = current_error
            should_retry = attempt < max_retries - 1 and self._is_transient_llm_error(current_error)
            if not should_retry:
                raise current_error
            delay = base_delay * (2 ** attempt) + random.uniform(0, 0.5)
            logger.warning(
                "Correction agent transient failure (attempt %s/%s): %s. Retrying in %.1fs...",
                attempt + 1,
                max_retries,
                current_error,
                delay,
            )
            await asyncio.sleep(delay)

        raise RuntimeError(str(last_error or "unknown correction generation error"))
    
    async def generate_corrections(
        self,
        feedback: FeedbackOutput,
        original_prompt: str,
        prompt_sections: list[PromptSection],
        max_changes: int = 5,
        max_scope_percent: float = 20.0,
        optimization_intent: Literal["score_driven", "targeted_revision"] = "score_driven",
        improvement_request: Optional[str] = None,
        verbatim_content: Optional[str] = None,
        improvement_focus_summary: Optional[str] = None,
        unchanged_areas_summary: Optional[str] = None,
        target_policy_prompt_names: Optional[list[str]] = None,
        requested_change_style: Optional[str] = None,
        planner_reasoning_summary: Optional[str] = None,
        must_preserve: Optional[list[str]] = None,
        target_section_rationales: Optional[list[dict] | list] = None,
        lightweight_mode: bool = False,
    ) -> CorrectionOutput:
        """
        Generate correction directives based on feedback analysis.
        
        Args:
            feedback: Output from the feedback agent
            original_prompt: The original prompt text
            max_changes: Maximum number of changes to propose
            max_scope_percent: Maximum percentage of prompt to modify
            
        Returns:
            CorrectionOutput with structured changes
        """
        client = self._get_client()
        if not client:
            return CorrectionOutput(
                changes=[],
                summary="Failed to initialize optimizer LLM client",
                warnings=["Optimizer LLM client initialization failed"],
            )
        
        planning_guidance = ""
        if (
            optimization_intent == "targeted_revision"
            or improvement_request
            or verbatim_content
            or improvement_focus_summary
            or unchanged_areas_summary
        ):
            planning_lines = ["## RUN-SPECIFIC GUIDANCE"]
            if optimization_intent == "targeted_revision":
                planning_lines.extend(
                    [
                        "- Run intent: targeted revision",
                        "- The user explicitly wants a concrete prompt change drafted for this run.",
                        "- Prefer returning at least one scoped change when the request can be satisfied within the allowed editable sections.",
                        "- Only return zero changes if the request is out of scope, conflicts with locked content, or cannot be safely implemented in the prompt.",
                    ]
                )
            if improvement_request:
                planning_lines.append(f"- Requested improvement: {improvement_request}")
            if verbatim_content:
                planning_lines.extend(
                    [
                        "",
                        "## VERBATIM CONTENT FROM USER",
                        "The user provided the following exact wording. You MUST use this text verbatim in the new_text of your change — do not paraphrase, summarize, or reword it:",
                        f'"""\n{verbatim_content}\n"""',
                    ]
                )
            if improvement_focus_summary:
                planning_lines.append(f"- Focus this run on: {improvement_focus_summary}")
            if unchanged_areas_summary:
                planning_lines.append(f"- Keep unchanged: {unchanged_areas_summary}")
            if must_preserve:
                planning_lines.append(
                    "- Must preserve: " + "; ".join(item for item in must_preserve if item)
                )
            if requested_change_style:
                planning_lines.append(f"- Preferred change style: {requested_change_style}")
                if requested_change_style == "modify_existing":
                    planning_lines.append(
                        "- Prefer MODIFY against existing matching sections. Do not add a parallel heading unless no existing editable section fits."
                    )
                elif requested_change_style == "add_subsection":
                    planning_lines.append(
                        "- Prefer ADD only for a genuinely new subsection with a unique heading. If the topic already has a section, extend that section with MODIFY instead."
                    )
                elif requested_change_style == "remove_conflict":
                    planning_lines.append(
                        "- Prefer REMOVE or MODIFY only where guidance is stale, conflicting, or duplicated."
                    )
                elif requested_change_style == "update_fact":
                    planning_lines.append(
                        "- Prefer MODIFY to update the existing factual section in place. Avoid appending duplicate pricing, FAQ, competitor, or integration headings."
                    )
            if target_policy_prompt_names:
                planning_lines.append(
                    "- Allowed internal target sections: "
                    + ", ".join(f"`{name}`" for name in target_policy_prompt_names)
                )
            if planner_reasoning_summary:
                planning_lines.append(f"- Planner rationale: {planner_reasoning_summary}")
            if target_section_rationales:
                planning_lines.append("- Planner-selected section rationale:")
                for item in target_section_rationales:
                    policy_name = getattr(item, "policy_prompt_name", None) or item.get("policy_prompt_name")
                    section_header = getattr(item, "section_header", None) or item.get("section_header")
                    reason = getattr(item, "reason", None) or item.get("reason")
                    if policy_name and reason:
                        header_text = f" ({section_header})" if section_header else ""
                        planning_lines.append(f"  - {policy_name}{header_text}: {reason}")
            target_policy_guidance = self._build_target_policy_guidance(
                feedback=feedback,
                target_policy_prompt_names=target_policy_prompt_names,
                prompt_sections=prompt_sections,
            )
            if target_policy_guidance:
                planning_lines.append(target_policy_guidance)
            planning_guidance = "\n".join(planning_lines) + "\n\n"

        required_policy_names = self._required_policy_targets(
            feedback=feedback,
            prompt_sections=prompt_sections,
            optimization_intent=optimization_intent,
            improvement_request=improvement_request,
            improvement_focus_summary=improvement_focus_summary,
            target_policy_prompt_names=target_policy_prompt_names,
        )
        required_policy_guidance = self._build_required_policy_guidance(
            required_policy_names=required_policy_names,
            prompt_sections=prompt_sections,
        )
        generation_timeout_seconds = 120.0 if lightweight_mode else max(
            5.0, float(DEFAULT_LLM_CONFIG.timeout_seconds)
        )
        generation_reasoning_effort = "low" if lightweight_mode else "high"
        generation_max_retries = 2 if lightweight_mode else max(1, int(DEFAULT_LLM_CONFIG.max_retries))

        def _format_generation_prompt(extra_guidance: str = "") -> str:
            run_guidance_parts = [planning_guidance.strip(), required_policy_guidance.strip(), extra_guidance.strip()]
            run_guidance = "\n\n".join(part for part in run_guidance_parts if part)
            return CORRECTION_AGENT_PROMPT.format(
                feedback_summary=feedback.summary,
                failure_patterns=self._format_failure_patterns(feedback),
                responsible_sections=self._format_responsible_sections(feedback),
                prompt_section_inventory=self._format_prompt_section_inventory(prompt_sections),
                run_specific_guidance=f"{run_guidance}\n\n" if run_guidance else "",
                original_prompt=original_prompt,
                max_changes=max_changes,
                max_scope_percent=max_scope_percent,
            )

        try:
            best_attempt: Optional[tuple[int, int, CorrectionOutput]] = None
            missing_required: list[str] = []
            opening_change_required = self._requires_opening_section_change(
                optimization_intent=optimization_intent,
                improvement_request=improvement_request,
                improvement_focus_summary=improvement_focus_summary,
            )
            max_attempts = 1 if lightweight_mode else 2

            for attempt_index in range(max_attempts):
                extra_guidance = ""
                if attempt_index > 0 and missing_required:
                    extra_guidance = (
                        "## RETRY REQUIREMENT\n"
                        "The previous draft failed to cover every mandatory target section. "
                        "Regenerate the changes and make sure the mandatory sections below each receive at least one valid edit.\n"
                        f"{self._build_required_policy_guidance(required_policy_names=required_policy_names, prompt_sections=prompt_sections, missing_policy_names=missing_required)}"
                    )
                prompt = _format_generation_prompt(extra_guidance)

                result = await self._generate_corrections_json_with_options(
                    client,
                    prompt,
                    timeout_seconds=generation_timeout_seconds,
                    reasoning_effort=generation_reasoning_effort,
                    max_retries=generation_max_retries,
                )

                changes = []
                for c in result.get("changes", []):
                    try:
                        action = ChangeAction(c.get("action", "modify"))
                    except ValueError:
                        action = ChangeAction.MODIFY

                    changes.append(PromptChange(
                        change_id=c.get("change_id", f"C{len(changes) + 1}"),
                        action=action,
                        section_name=c.get("section_name", "UNKNOWN"),
                        section_header=c.get("section_header"),
                        line_start=c.get("line_start"),
                        line_end=c.get("line_end"),
                        anchor_text=c.get("anchor_text"),
                        anchor_header=c.get("anchor_header"),
                        insertion_position=c.get("insertion_position"),
                        original_text=c.get("original_text"),
                        new_text=c.get("new_text"),
                        rationale=c.get("rationale", ""),
                        related_patterns=c.get("related_patterns", []),
                        priority=c.get("priority", 3),
                    ))

                validated_changes, warnings = self._validate_changes(
                    changes,
                    original_prompt,
                    prompt_sections,
                    target_policy_prompt_names=target_policy_prompt_names,
                )
                validated_changes = self._sort_changes_by_policy_priority(
                    changes=validated_changes,
                    prompt_sections=prompt_sections,
                    target_policy_prompt_names=target_policy_prompt_names,
                )

                for change in validated_changes[:max_changes]:
                    matched_section = self._find_matching_section(prompt_sections, change)
                    logger.info(
                        "Accepted optimizer change %s: section=%s policy=%s anchor=%s edit_mode=%s lines=%s-%s",
                        change.change_id,
                        change.section_name,
                        matched_section.section_type if matched_section else "unknown",
                        matched_section.policy_anchor_name if matched_section else "unknown",
                        matched_section.edit_mode if matched_section else "unknown",
                        self._line_hint(change),
                        self._line_hint_end(change),
                    )

                total_lines = len(original_prompt.split("\n"))
                lines_affected = result.get("total_lines_affected", 0)
                scope_percent = (lines_affected / total_lines) * 100 if total_lines > 0 else 0
                missing_required = self._changes_cover_required_policies(
                    changes=validated_changes[:max_changes],
                    prompt_sections=prompt_sections,
                    required_policy_names=required_policy_names,
                )
                opening_change_missing = opening_change_required and not self._changes_cover_opening_section(
                    changes=validated_changes[:max_changes],
                    prompt_sections=prompt_sections,
                )
                attempt_warnings = warnings + result.get("warnings", [])
                if opening_change_missing:
                    attempt_warnings.append(
                        "Run requested an opening/greeting revision, but the proposed changes did not modify an opening section."
                    )
                attempt_output = CorrectionOutput(
                    changes=validated_changes[:max_changes],
                    summary=result.get("summary", "Changes generated"),
                    total_lines_affected=lines_affected,
                    change_scope_percent=scope_percent,
                    warnings=attempt_warnings,
                )

                coverage_score = len(required_policy_names) - len(missing_required)
                attempt_score = (coverage_score, len(validated_changes))
                if best_attempt is None or attempt_score > (best_attempt[0], best_attempt[1]):
                    best_attempt = (coverage_score, len(validated_changes), attempt_output)

                if not missing_required and not opening_change_missing:
                    return attempt_output

                logger.info(
                    "Correction attempt %d missing mandatory policy coverage for: %s",
                    attempt_index + 1,
                    ", ".join(missing_required),
                )

            assert best_attempt is not None
            best_output = best_attempt[2]
            best_output.warnings.append(
                "Mandatory greeting section coverage was requested, but no valid change for "
                + ", ".join(f"`{policy_name}`" for policy_name in missing_required)
                + " was generated."
            )
            return best_output
            
        except Exception as e:
            logger.error(f"Correction agent failed: {e}")
            return CorrectionOutput(
                changes=[],
                summary=f"Generation failed: {str(e)}",
                warnings=[str(e)],
            )
    
    def _parse_json_response(self, text: str) -> object:
        """Parse JSON response with repair for common issues."""
        import re
        
        # Try direct parsing first
        try:
            return json.loads(text)
        except json.JSONDecodeError as e:
            logger.warning("Direct JSON parse failed: %s (first 100 chars repr: %r)", e, text[:100])
        
        # Clean common issues
        cleaned = text.strip()
        
        # Remove markdown code blocks
        if cleaned.startswith("```json"):
            cleaned = cleaned[7:]
        if cleaned.startswith("```"):
            cleaned = cleaned[3:]
        if cleaned.endswith("```"):
            cleaned = cleaned[:-3]
        cleaned = cleaned.strip()
        
        # Try parsing cleaned version
        try:
            return json.loads(cleaned)
        except json.JSONDecodeError:
            pass
        
        # Try to repair truncated JSON by closing open structures
        # This handles cases where model output was truncated mid-JSON
        repaired = cleaned
        
        # Count unmatched braces/brackets (skip those inside strings)
        in_string = False
        escape = False
        open_braces = 0
        open_brackets = 0
        for ch in repaired:
            if escape:
                escape = False
                continue
            if ch == '\\':
                escape = True
                continue
            if ch == '"':
                in_string = not in_string
                continue
            if in_string:
                continue
            if ch == '{':
                open_braces += 1
            elif ch == '}':
                open_braces -= 1
            elif ch == '[':
                open_brackets += 1
            elif ch == ']':
                open_brackets -= 1
        
        # If there are unclosed structures, try to close them
        if open_braces > 0 or open_brackets > 0:
            # Strip any trailing incomplete key-value (after last comma)
            # Find last complete value by looking for last comma outside strings
            in_string = False
            escape = False
            last_comma = -1
            for i, ch in enumerate(repaired):
                if escape:
                    escape = False
                    continue
                if ch == '\\':
                    escape = True
                    continue
                if ch == '"':
                    in_string = not in_string
                    continue
                if in_string:
                    continue
                if ch == ',':
                    last_comma = i
            
            if last_comma > 0:
                repaired = repaired[:last_comma]
            
            # Append closing brackets/braces
            repaired += ']' * max(0, open_brackets) + '}' * max(0, open_braces)
            
            try:
                return json.loads(repaired)
            except json.JSONDecodeError:
                pass
        
        # Try to find the outermost complete JSON object
        brace_count = 0
        last_valid_pos = 0
        in_string = False
        escape = False
        
        for i, char in enumerate(cleaned):
            if escape:
                escape = False
                continue
            if char == '\\':
                escape = True
                continue
            if char == '"':
                in_string = not in_string
                continue
            if in_string:
                continue
            if char == '{':
                brace_count += 1
            elif char == '}':
                brace_count -= 1
                if brace_count == 0:
                    last_valid_pos = i + 1
        
        if last_valid_pos > 0:
            try:
                return json.loads(cleaned[:last_valid_pos])
            except json.JSONDecodeError:
                pass
        
        # Return empty dict if all fails
        logger.warning(f"Could not parse JSON response: {text[:500]}...")
        return {}

    def _validate_changes(
        self,
        changes: list[PromptChange],
        original_prompt: str,
        prompt_sections: list[PromptSection],
        target_policy_prompt_names: Optional[list[str]] = None,
    ) -> tuple[list[PromptChange], list[str]]:
        """
        Validate proposed changes against the original prompt.
        
        Args:
            changes: Proposed changes
            original_prompt: Original prompt text
            
        Returns:
            Tuple of (validated_changes, warnings)
        """
        validated = []
        warnings = []
        lines = original_prompt.split("\n")
        total_lines = len(lines)
        allowed_policy_names = set(target_policy_prompt_names or [])

        for change in changes:
            section = self._find_matching_section(prompt_sections, change)
            if section is None:
                warnings.append(f"Change {change.change_id}: Could not resolve target section '{change.section_name}'")
                continue

            if allowed_policy_names and section.policy_prompt_name not in allowed_policy_names:
                warnings.append(
                    f"Change {change.change_id}: Section '{section.name}' is outside the allowed scope for this run"
                )
                continue

            if section.section_type == "LOCKED":
                warnings.append(
                    f"Change {change.change_id}: Section '{section.name}' is LOCKED and cannot be edited"
                )
                continue

            resolved_start: Optional[int] = None
            resolved_end: Optional[int] = None

            if change.action == ChangeAction.ADD:
                resolved_start = self._resolve_add_insertion_line(
                    change=change,
                    section=section,
                    prompt_sections=prompt_sections,
                    lines=lines,
                )
                if resolved_start is not None:
                    resolved_end = resolved_start
            else:
                resolved_bounds = self._resolve_change_bounds(
                    change=change,
                    section=section,
                    prompt_sections=prompt_sections,
                    lines=lines,
                )
                if resolved_bounds:
                    resolved_start, resolved_end = resolved_bounds

            if resolved_start is None:
                warnings.append(
                    f"Change {change.change_id}: Could not resolve an anchor or line range inside section '{section.name}'"
                )
                continue

            if resolved_start < 1 or resolved_start > total_lines + 1:
                warnings.append(f"Change {change.change_id}: Invalid resolved line_start {resolved_start}")
                continue

            if resolved_end is not None and resolved_end > total_lines + 1:
                warnings.append(
                    f"Change {change.change_id}: resolved line_end {resolved_end} exceeds prompt length"
                )
                resolved_end = total_lines + 1

            change.line_start = resolved_start
            if resolved_end is not None:
                change.line_end = resolved_end

            # For add/modify, ensure new_text is provided
            if change.action in (ChangeAction.ADD, ChangeAction.MODIFY):
                if not change.new_text:
                    warnings.append(f"Change {change.change_id}: Missing new_text for {change.action.value}")
                    continue

            if change.action == ChangeAction.ADD:
                proposed_headers = self._extract_markdown_headers(change.new_text)
                if proposed_headers:
                    existing_headers = self._existing_headers_for_anchor(
                        prompt_sections=prompt_sections,
                        section=section,
                    )
                    duplicate_headers = sorted(existing_headers.intersection(proposed_headers))
                    if duplicate_headers:
                        warnings.append(
                            f"Change {change.change_id}: ADD would create duplicate heading(s) {', '.join(duplicate_headers)} in section '{section.name}'. Use MODIFY instead."
                        )
                        continue

            if section.section_type == "COMPANY":
                edit_start = section.editable_line_start or section.line_start
                edit_end = section.editable_line_end or section.line_end
                change_end = change.line_end or change.line_start or edit_start
                allowed_end = edit_end + (1 if change.action == ChangeAction.ADD else 0)
                if (change.line_start or edit_start) < edit_start or change_end > allowed_end:
                    warnings.append(
                        f"Change {change.change_id}: COMPANY section edits must stay within lines {edit_start}-{edit_end}"
                    )
                    continue

            if section.section_type == "HYBRID":
                if section.edit_mode == "organization_preferences_block":
                    edit_start = section.editable_line_start or section.line_start
                    edit_end = section.editable_line_end or section.line_end
                    change_end = change.line_end or change.line_start or edit_start
                    allowed_end = edit_end + (1 if change.action == ChangeAction.ADD else 0)
                    if (change.line_start or edit_start) < edit_start or change_end > allowed_end:
                        warnings.append(
                            f"Change {change.change_id}: HYBRID section edits must stay within the organization preferences block on lines {edit_start}-{edit_end}"
                        )
                        continue
                elif section.edit_mode == "append_preferences_block":
                    if change.action != ChangeAction.ADD:
                        warnings.append(
                            f"Change {change.change_id}: HYBRID section '{section.name}' only allows ADD operations into a new organization preferences block"
                        )
                        continue
                    allowed_lines = {section.editable_line_start or section.line_end, section.line_end + 1}
                    if (change.line_start or 0) not in allowed_lines:
                        warnings.append(
                            f"Change {change.change_id}: HYBRID section additions must be appended at the end of the anchor section"
                        )
                        continue
                    if change.new_text and "ORGANIZATION TOOL PREFERENCES" not in change.new_text.upper():
                        warnings.append(
                            f"Change {change.change_id}: HYBRID section additions must create an ORGANIZATION TOOL PREFERENCES block"
                        )
                        continue

            validated.append(change)
        
        return validated, warnings
