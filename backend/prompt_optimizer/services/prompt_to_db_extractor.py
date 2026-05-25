"""
Prompt-to-DB Extractor.

After the prompt optimizer produces an approved prompt, this module extracts
the modified editable prompt blocks and maps them back to the corresponding
``sales_agents`` / ``sales_agent_prompt_configs`` DB fields.

This makes the DB the single source of truth so that subsequent calls to
``sync_sales_agent_prompt_snapshot()`` will include the optimizer's changes
instead of silently overwriting them.
"""

from __future__ import annotations

import logging
import re
from typing import Optional

from services.prompt_section_policy import (
    SECTION_COMPANY,
    SECTION_HYBRID,
    SECTION_LOCKED,
    SectionPolicy,
    get_section_policy,
)

logger = logging.getLogger(__name__)

# Matches the org-preferences appendix inside the tools block.
_TOOLS_PREFERENCES_RE = re.compile(
    r"^##\s+ORGANIZATION\s+TOOL\s+PREFERENCES\s*$",
    re.IGNORECASE | re.MULTILINE,
)

# Header patterns that should be stripped when extracting raw company content
# from a COMPANY-owned section (the markdown header itself is not stored in
# the DB field).
_SECTION_HEADER_RE = re.compile(r"^\s*#{1,6}\s+.*$", re.MULTILINE)


def _strip_leading_header(section_content: str) -> str:
    """Remove the first markdown heading line from *section_content*.

    COMPANY sections store only the body in the DB field — the markdown
    heading (e.g. ``## 4. CONVERSATION FLOW``) is added at assembly time.
    """
    lines = section_content.split("\n")
    # Skip leading blank lines, then drop the first heading line.
    idx = 0
    while idx < len(lines) and not lines[idx].strip():
        idx += 1
    if idx < len(lines) and re.match(r"^\s*#{1,6}\s+", lines[idx]):
        idx += 1
    # Also skip a single blank line after the header.
    if idx < len(lines) and not lines[idx].strip():
        idx += 1
    return "\n".join(lines[idx:]).strip()


def _extract_company_portion_from_hybrid(section_content: str) -> Optional[str]:
    """Extract the organization-owned portion of a HYBRID tools section."""
    match = _TOOLS_PREFERENCES_RE.search(section_content)
    if match:
        company_text = section_content[match.end():].strip()
        return company_text if company_text else None

    return None


def _sections_differ(original_content: str, updated_content: str) -> bool:
    """Return True when two section bodies differ meaningfully."""
    def _normalize(text: str) -> str:
        text = re.sub(r"\r\n", "\n", text)
        text = re.sub(r"[ \t]+", " ", text)
        text = re.sub(r"\n{2,}", "\n", text)
        return text.strip()

    return _normalize(original_content) != _normalize(updated_content)


def extract_db_field_updates(
    updated_prompt: str,
    original_prompt: str,
    *,
    restrict_to_fields: Optional[set[str]] = None,
) -> dict[str, str]:
    """Extract DB field updates from an optimizer-modified prompt.

    Compares *updated_prompt* against *original_prompt* block-by-block.
    For each editable block that has changed, extracts the company-owned
    content and returns a
    mapping of ``{company_field: new_value}``.

    Args:
        updated_prompt: The optimizer's approved/rewritten prompt text.
        original_prompt: The original prompt text before optimization.
        restrict_to_fields: When provided, only return updates for these
            DB field names.  This allows the caller to restrict writes to
            only the fields that correspond to sections the optimizer
            actually targeted (via ``impacted_db_fields``).

    Returns:
        Dict mapping editable block field names to their new text values.
    """
    from prompt_optimizer.services.prompt_service import PromptService

    svc = PromptService()

    original_sections = svc.parse_sections(original_prompt)
    updated_sections = svc.parse_sections(updated_prompt)

    # Build lookup: policy_prompt_name → full anchor span text.
    # parse_sections() splits sub-headers (e.g. ### COMPANY-SPECIFIC
    # INSTRUCTIONS) into separate PromptSection objects.  To correctly
    # extract HYBRID company content we need the *full* text span from
    # the anchor's line_start to its policy_anchor_line_end.
    def _build_anchor_map(
        sections: list,
        prompt_text: str,
    ) -> dict[str, str]:
        """Map each top-level anchor to its full text span."""
        prompt_lines = prompt_text.split("\n")
        anchor_map: dict[str, str] = {}
        for section in sections:
            ppn = section.policy_prompt_name
            if ppn and section.heading_level <= 2:
                if ppn in anchor_map:
                    continue
                # Use policy_anchor_line_end to capture child sections
                # (like ## ORGANIZATION TOOL PREFERENCES).
                start = section.line_start - 1  # 1-indexed → 0-indexed
                end = getattr(section, "policy_anchor_line_end", None)
                if end is None:
                    end = section.line_end
                full_text = "\n".join(prompt_lines[start:end])
                anchor_map[ppn] = full_text
        return anchor_map

    original_map = _build_anchor_map(original_sections, original_prompt)
    updated_map = _build_anchor_map(updated_sections, updated_prompt)

    field_updates: dict[str, str] = {}

    for policy_prompt_name, updated_text in updated_map.items():
        policy: Optional[SectionPolicy] = get_section_policy(policy_prompt_name)
        if not policy:
            continue

        # Only write back COMPANY and HYBRID sections.
        if policy.section_type == SECTION_LOCKED:
            continue

        if not policy.company_field:
            continue

        if restrict_to_fields is not None and policy.company_field not in restrict_to_fields:
            continue

        original_text = original_map.get(policy_prompt_name)
        if original_text is not None and not _sections_differ(
            original_text, updated_text
        ):
            continue

        # Extract the company-owned content depending on section type.
        new_value: Optional[str] = None

        if policy.section_type == SECTION_COMPANY:
            new_value = _strip_leading_header(updated_text)

        elif policy.section_type == SECTION_HYBRID:
            new_value = _extract_company_portion_from_hybrid(
                updated_text
            )
            # If no org-preferences appendix exists, skip so we do not
            # overwrite the locked global tool contract into DB.
            if new_value is None:
                logger.debug(
                    "Skipping HYBRID section '%s': no organization tool "
                    "preferences block found in updated prompt",
                    policy_prompt_name,
                )
                continue

        if new_value is not None:
            field_updates[policy.company_field] = new_value
            logger.info(
                "Extracted DB field update: %s (from section '%s')",
                policy.company_field,
                policy_prompt_name,
            )

    return field_updates


def build_impacted_db_fields(
    proposed_changes: list[dict],
) -> dict[str, str]:
    """Map each proposed change to the DB field it would affect.

    Used by ``_build_review_artifacts()`` to annotate the review payload so
    the apply step knows exactly which DB fields to update.

    Args:
        proposed_changes: List of ``PromptChange.model_dump()`` dicts from
            the correction output.

    Returns:
        Dict mapping ``change_id`` → ``company_field`` for changes that
        target a writable DB field.  Changes targeting LOCKED sections or
        sections without a ``company_field`` are omitted.
    """
    from prompt_optimizer.services.prompt_service import PromptService

    svc = PromptService()
    impacted: dict[str, str] = {}

    for change in proposed_changes:
        change_id = change.get("change_id", "")
        section_name = change.get("section_name", "")
        if not change_id or not section_name:
            continue

        policy_prompt_name = svc._policy_prompt_name_for_section(section_name)
        if not policy_prompt_name:
            continue

        policy = get_section_policy(policy_prompt_name)
        if not policy or not policy.company_field:
            continue

        if policy.section_type in (SECTION_COMPANY, SECTION_HYBRID):
            impacted[change_id] = policy.company_field

    return impacted
