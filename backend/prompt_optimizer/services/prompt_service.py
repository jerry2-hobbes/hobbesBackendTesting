"""
Prompt Service.

Retrieves and parses organization-specific prompts from Langfuse.
"""

import re
import logging
from typing import Optional, Any
from dataclasses import dataclass

from services.prompt_section_policy import (
    SECTION_COMPANY,
    SECTION_HYBRID,
    SECTION_LOCKED,
    get_section_policy,
)

logger = logging.getLogger(__name__)


@dataclass
class PromptSection:
    """A parsed section of a prompt."""
    name: str
    header: str
    content: str
    line_start: int
    line_end: int
    heading_level: int = 0
    policy_prompt_name: Optional[str] = None
    section_type: Optional[str] = None
    company_field: Optional[str] = None
    policy_anchor_name: Optional[str] = None
    policy_anchor_header: Optional[str] = None
    policy_anchor_line_start: Optional[int] = None
    policy_anchor_line_end: Optional[int] = None
    edit_mode: str = "none"
    editable_line_start: Optional[int] = None
    editable_line_end: Optional[int] = None
    editable_notes: Optional[str] = None


class PromptService:
    """
    Service for retrieving and parsing prompts from Langfuse.
    
    Features:
    - Build org-specific prompt names using existing naming convention
    - Fetch prompts from Langfuse
    - Parse prompts into identifiable sections
    - Map evaluator names to prompt sections
    """
    
    # Known section headers in sales agent prompts.
    # Patterns are checked in order; first match wins.
    # Numbered variants (e.g. "## 7. OBJECTION HANDLING") are listed first
    # so the more specific pattern matches before a generic fallback.
    SECTION_PATTERNS = [
        (r"^#+\s*SCOPE\s+BOUNDARIES\s*$", "SCOPE_BOUNDARIES"),
        (r"^#+\s*HOBBES\s+PROPRIETARY\s+SECTION\s*$", "HOBBES_PROPRIETARY_SECTION"),
        (r"^#+\s*COMPANY\s+CONTEXT\s+AND\s+COACHING\s+SECTION\s*$", "COMPANY_CONTEXT_AND_COACHING_SECTION"),
        (r"^#+\s*TOOLS\s+AND\s+ACTION\s+POLICY\s*$", "TOOLS_AND_ACTION_POLICY"),
        (r"^#+\s*TOOL\s+CONTRACT\s*$", "TOOL_CONTRACT"),
        (r"^#+\s*ORGANIZATION\s+TOOL\s+PREFERENCES\s*$", "ORGANIZATION_TOOL_PREFERENCES"),
        (r"^#+\s*DOCUMENTATION\s+USAGE\s+PREFERENCES\s*$", "DOCUMENTATION_USAGE_PREFERENCES"),
        # ── Numbered header variants ("## N. SECTION NAME") ──────────────
        (r"^#+\s*\d+\.?\s+VOICE\s+FUNDAMENTALS", "VOICE_CONVERSATION_RULES"),
        (r"^#+\s*\d+\.?\s+YOUR\s+ROLE", "BASE_INSTRUCTION"),
        (r"^#+\s*\d+\.?\s+HARD\s+BOUNDARIES", "GUARDRAILS"),
        (r"^#+\s*\d+\.?\s+CUSTOM\s+INSTRUCTIONS", "CUSTOM_INSTRUCTIONS"),
        (r"^#+\s*\d+\.?\s+CONVERSATION\s+FLOW", "CONVERSATION_FLOW"),
        (r"^#+\s*\d+\.?\s+TOOL\s+SYSTEM", "TOOL_USAGE"),
        (r"^#+\s*\d+\.?\s+PERSONALITY\s+AND\s+STYLE", "BRAND_PERSONALITY"),
        (r"^#+\s*\d+\.?\s+OBJECTION\s+HANDLING", "OBJECTION_HANDLING"),
        (r"^#+\s*\d+\.?\s+BOOKING\s+GUIDANCE", "BOOKING"),
        (r"^#+\s*\d+\.?\s+FREQUENTLY\s+ASKED\s+QUESTIONS", "FAQ"),
        (r"^#+\s*\d+\.?\s+VOICE\s+EDGE\s+CASES", "VOICE_EDGE_CASES"),
        (r"^#+\s*\d+\.?\s+ERROR\s+RECOVERY", "ERROR_RECOVERY"),
        # ── Alternative header text variants ─────────────────────────────
        (r"^#+\s*KNOWLEDGE\s+AND\s+ASSETS", "EXAMPLE_INTERACTIONS"),
        (r"^#+\s*SLIDE\s+REFERENCE\s+GUIDE", "SLIDE_TALK_TRACKS"),
        # ── Original unnumbered patterns ─────────────────────────────────
        (r"^#+\s*VOICE\s+FUNDAMENTALS", "VOICE_CONVERSATION_RULES"),
        (r"^#+\s*VOICE\s+CONVERSATION\s+RULES", "VOICE_CONVERSATION_RULES"),
        (r"^#+\s*BASE\s+INSTRUCTION", "BASE_INSTRUCTION"),
        (r"^#+\s*CUSTOM\s+INSTRUCTIONS", "CUSTOM_INSTRUCTIONS"),
        (r"^#+\s*YOUR\s+IDENTITY", "IDENTITY"),
        (r"^#+\s*YOUR\s+ROLE", "IDENTITY"),
        (r"^#+\s*HARD\s+BOUNDARIES\s+AND\s+TRUTH", "GUARDRAILS"),
        (r"^#+\s*GUARDRAILS\s+AND\s+BOUNDARIES", "GUARDRAILS"),
        (r"^#+\s*GUARDRAILS", "GUARDRAILS"),
        (r"^#+\s*BOUNDARIES", "BOUNDARIES"),
        (r"^#+\s*STRUCTURED\s+CONVERSATION\s+FLOW", "CONVERSATION_FLOW"),
        (r"^#+\s*CONVERSATION\s+FLOW", "CONVERSATION_FLOW"),
        (r"^#+\s*QUALIFICATION\s+PRINCIPLES", "QUALIFICATION"),
        (r"^#+\s*QUALIFICATION", "QUALIFICATION"),
        (r"^#+\s*DISCOVERY\s+FRAMEWORK\s*$", "DISCOVERY_FRAMEWORK"),
        (r"^#+\s*DISCOVERY\s*$", "DISCOVERY"),
        (r"^#+\s*DEMO\s+SELECTION", "DEMO_SELECTION"),
        (r"^#+\s*TRANSITION\s+PHRASES", "TRANSITIONS"),
        (r"^#+\s*TOOL\s+SYSTEM", "TOOL_USAGE"),
        (r"^#+\s*TOOL\s+DISAMBIGUATION", "TOOL_DISAMBIGUATION"),
        (r"^#+\s*TOOL\s+TRIGGER", "TOOL_TRIGGER"),
        (r"^#+\s*TOOL\s+USAGE", "TOOL_USAGE"),
        (r"^#+\s*FEW[- ]?SHOT\s+EXAMPLES", "FEW_SHOT_EXAMPLES"),
        (r"^#+\s*EXAMPLE\s+INTERACTIONS", "EXAMPLE_INTERACTIONS"),
        (r"^#+\s*BRAND\s+PERSONALITY", "BRAND_PERSONALITY"),
        (r"^#+\s*PERSONALITY\s+AND\s+STYLE", "BRAND_PERSONALITY"),
        (r"^#+\s*OBJECTION\s+HANDLING", "OBJECTION_HANDLING"),
        (r"^#+\s*BOOKING\s+GUIDANCE", "BOOKING"),
        (r"^#+\s*BOOKING\s+INSTRUCTIONS", "BOOKING"),
        (r"^#+\s*BOOKING", "BOOKING"),
        (r"^#+\s*CALL[- ]?TO[- ]?ACTION", "CALL_TO_ACTION"),
        (r"^#+\s*CTA", "CALL_TO_ACTION"),
        (r"^#+\s*PRICING", "PRICING"),
        (r"^#+\s*COMPETITORS", "COMPETITORS"),
        (r"^#+\s*FREQUENTLY\s+ASKED\s+QUESTIONS", "FAQ"),
        (r"^#+\s*FAQ", "FAQ"),
        (r"^#+\s*INTEGRATIONS", "INTEGRATIONS"),
        (r"^#+\s*DEPLOYMENT", "DEPLOYMENT"),
        (r"^#+\s*VOICE\s+EDGE\s+CASES", "VOICE_EDGE_CASES"),
        (r"^#+\s*ERROR\s+RECOVERY", "ERROR_RECOVERY"),
        (r"^#+\s*SLIDE\s+USAGE", "SLIDE_USAGE"),
        (r"^#+\s*SLIDE\s+TALK\s+TRACKS", "SLIDE_TALK_TRACKS"),
        (r"^#+\s*DYNAMIC\s+ADAPTATION", "DYNAMIC_ADAPTATION"),
    ]
    MARKDOWN_HEADER_RE = re.compile(r"^\s*(#{1,6})\s+(.+?)\s*$")
    HEADING_NUMBER_PREFIX_RE = re.compile(r"^\s*\d+(?:\.\d+)*[\)\].:-]?\s*")
    CODE_BLOCK_RE = re.compile(r"^\s*```")
    SECTION_TO_POLICY_PROMPT = {
        "SCOPE_BOUNDARIES": "get_hobbes_proprietary_section",
        "HOBBES_PROPRIETARY_SECTION": "get_hobbes_proprietary_section",
        "COMPANY_CONTEXT_AND_COACHING_SECTION": "company_prompt_body",
        "TOOLS_AND_ACTION_POLICY": "get_tools_action_policy_section",
        "ORGANIZATION_TOOL_PREFERENCES": "get_tools_action_policy_section",
        "DOCUMENTATION_USAGE_PREFERENCES": "get_tools_action_policy_section",
    }
    
    # Mapping from evaluator names to likely prompt sections
    EVALUATOR_TO_SECTION_MAP = {
        "call_to_action": ["COMPANY_CONTEXT_AND_COACHING_SECTION"],
        "discovery": ["COMPANY_CONTEXT_AND_COACHING_SECTION"],
        "guardrail": ["HOBBES_PROPRIETARY_SECTION", "COMPANY_CONTEXT_AND_COACHING_SECTION"],
        "dynamic_adaptation": ["COMPANY_CONTEXT_AND_COACHING_SECTION"],
        "objection_handling": ["COMPANY_CONTEXT_AND_COACHING_SECTION"],
        "booking": ["COMPANY_CONTEXT_AND_COACHING_SECTION"],
        "tool_usage": ["TOOLS_AND_ACTION_POLICY"],
        "conversation_quality": [
            "HOBBES_PROPRIETARY_SECTION",
            "COMPANY_CONTEXT_AND_COACHING_SECTION",
        ],
        "demo_selection": ["COMPANY_CONTEXT_AND_COACHING_SECTION", "TOOLS_AND_ACTION_POLICY"],
        "qualification": ["COMPANY_CONTEXT_AND_COACHING_SECTION"],
    }
    
    def __init__(self):
        """Initialize the prompt service."""
        self._compiled_patterns = [
            (re.compile(pattern, re.IGNORECASE), name)
            for pattern, name in self.SECTION_PATTERNS
        ]

    def _normalize_heading_text(self, header_line: str) -> str:
        """Normalize markdown header text for matching and naming."""
        match = self.MARKDOWN_HEADER_RE.match(header_line)
        heading = match.group(2) if match else header_line
        heading = re.sub(r"\s+", " ", heading or "").strip()
        return self.HEADING_NUMBER_PREFIX_RE.sub("", heading).strip()

    def _heading_to_section_name(self, header_line: str) -> str:
        """Map a header line to a canonical section name."""
        normalized_heading = self._normalize_heading_text(header_line)
        if not normalized_heading:
            return "SECTION"

        normalized_markdown_header = f"## {normalized_heading}"
        for pattern, section_name in self._compiled_patterns:
            if pattern.search(normalized_markdown_header):
                return section_name

        fallback_name = re.sub(r"[^a-zA-Z0-9]+", "_", normalized_heading).strip("_").upper()
        return fallback_name or "SECTION"

    def _policy_prompt_name_for_section(self, section_name: str) -> Optional[str]:
        """Resolve a parsed section name to the canonical section-policy prompt name."""
        if not section_name:
            return None

        normalized = section_name.upper().replace("-", "_").replace(" ", "_")
        return self.SECTION_TO_POLICY_PROMPT.get(normalized)

    def _resolve_hybrid_edit_window(
        self,
        anchor_section: PromptSection,
        anchor_line_end: int,
        sections: list[PromptSection],
    ) -> tuple[str, Optional[int], Optional[int], str]:
        """
        Determine the editable window for a hybrid section.

        Hybrid sections keep a locked base and allow edits only inside the
        organization preference block. If the block does not exist yet, the
        only allowed operation is appending a new preference block at the end.
        """
        editable_child_names = {
            "ORGANIZATION_TOOL_PREFERENCES",
            "DOCUMENTATION_USAGE_PREFERENCES",
        }
        for section in sections:
            if (
                anchor_section.line_start <= section.line_start <= anchor_line_end
                and section.name in editable_child_names
            ):
                line_no = section.line_start
                return (
                    "organization_preferences_block",
                    line_no,
                    anchor_line_end,
                    (
                        "Hybrid section: only edit the organization preferences "
                        f"block on lines {line_no}-{anchor_line_end}."
                    ),
                )

        return (
            "append_preferences_block",
            anchor_line_end,
            anchor_line_end,
            (
                "Hybrid section: the locked base is immutable. Only add new "
                "organization preferences at the end of the anchor section."
            ),
        )

    def _annotate_section_policies(self, sections: list[PromptSection]) -> list[PromptSection]:
        """Annotate parsed sections with canonical policy/editability metadata."""
        anchors: list[tuple[PromptSection, int, object]] = []
        document_end = max((section.line_end for section in sections), default=0)

        for idx, section in enumerate(sections):
            if section.heading_level > 2:
                continue

            policy_prompt_name = self._policy_prompt_name_for_section(section.name)
            policy = get_section_policy(policy_prompt_name) if policy_prompt_name else None
            if not policy:
                continue

            anchor_end = document_end
            for later in sections[idx + 1:]:
                if later.heading_level <= section.heading_level:
                    anchor_end = later.line_start - 1
                    break

            anchors.append((section, anchor_end, policy))

        for section in sections:
            matching_anchor = None
            for anchor_section, anchor_end, policy in anchors:
                if anchor_section.line_start <= section.line_start <= anchor_end:
                    matching_anchor = (anchor_section, anchor_end, policy)

            if matching_anchor is None:
                continue

            anchor_section, anchor_line_end, policy = matching_anchor
            policy_prompt_name = policy.prompt_name

            section.policy_prompt_name = policy_prompt_name
            section.section_type = policy.section_type
            section.company_field = policy.company_field
            section.policy_anchor_name = anchor_section.name
            section.policy_anchor_header = anchor_section.header
            section.policy_anchor_line_start = anchor_section.line_start
            section.policy_anchor_line_end = anchor_line_end

            if policy.section_type == SECTION_LOCKED:
                section.edit_mode = "none"
                section.editable_notes = "Locked section: optimizer may reference it for diagnosis, but may not edit it."
                continue

            if policy.section_type == SECTION_COMPANY:
                section.edit_mode = "full_section"
                section.editable_line_start = anchor_section.line_start
                section.editable_line_end = anchor_line_end
                section.editable_notes = (
                    "Company-owned section: edits must stay within "
                    f"lines {anchor_section.line_start}-{anchor_line_end}."
                )
                continue

            if policy.section_type == SECTION_HYBRID:
                (
                    section.edit_mode,
                    section.editable_line_start,
                    section.editable_line_end,
                    section.editable_notes,
                ) = self._resolve_hybrid_edit_window(anchor_section, anchor_line_end, sections)

        return sections

    @staticmethod
    def get_org_prompt_name(
        organization_id: str,
        company_name: Optional[str] = None,
    ) -> str:
        """
        Build a deterministic Langfuse prompt name for an organization.
        
        Uses the same naming convention as langfuse_service.py.
        
        Args:
            organization_id: Organization UUID string
            company_name: Optional company name for readability
            
        Returns:
            Prompt name like: sales_agent_full_acme_corp_org_aaca0efd...
        """
        # Normalize organization ID
        normalized_org = re.sub(
            r"[^a-z0-9_]", "", 
            (organization_id or "").lower().replace("-", "_")
        )
        if not normalized_org:
            normalized_org = "unknown"
        
        # Create company slug
        if company_name:
            company_slug = re.sub(
                r"[^a-z0-9]+", "_", 
                company_name.strip().lower()
            ).strip("_")
        else:
            company_slug = "unknown_company"
        
        if not company_slug:
            company_slug = "unknown_company"
        
        return f"sales_agent_full_{company_slug}_org_{normalized_org}"
    
    def find_org_prompt_name(
        self,
        organization_id: str,
    ) -> Optional[str]:
        """
        Find the actual prompt name for an organization by searching Langfuse.
        
        Uses the Langfuse typed API client (prompts.list) to search prompts
        for one containing the org_id pattern.
        
        Args:
            organization_id: Organization UUID string
            
        Returns:
            Actual prompt name if found, None otherwise
        """
        import os
        
        try:
            from langfuse import Langfuse
            
            public_key = os.environ.get("LANGFUSE_PUBLIC_KEY", "")
            secret_key = os.environ.get("LANGFUSE_SECRET_KEY", "")
            base_url = os.environ.get("LANGFUSE_BASE_URL") or os.environ.get("LANGFUSE_HOST") or "https://cloud.langfuse.com"
            
            if not public_key or not secret_key:
                logger.warning("Langfuse credentials not configured")
                return None
            
            client = Langfuse(
                public_key=public_key,
                secret_key=secret_key,
                host=base_url,
            )
            
            # Normalize org_id for matching (with underscores)
            org_pattern = organization_id.replace("-", "_").lower()
            
            # Paginate through prompts list via the Langfuse typed API client
            page = 1
            page_size = 100
            while True:
                response = client.api.prompts.list(limit=page_size, page=page)
                items = response.data or []
                for p in items:
                    name = getattr(p, "name", "")
                    if org_pattern in name.lower():
                        logger.info(f"Found prompt '{name}' for org {organization_id}")
                        return name
                if len(items) < page_size:
                    break
                page += 1
            
            logger.warning(f"No prompt found for org {organization_id}")
            return None
            
        except Exception as e:
            logger.error(f"Failed to search for org prompt: {e}")
            return None
    
    def get_prompt_from_langfuse(
        self,
        prompt_name: str,
        label: str = "production",
        cache_ttl_seconds: int = 0,
        version: Optional[int] = None,
    ) -> tuple[Optional[str], Optional[Any]]:
        """
        Fetch a prompt from Langfuse.
        
        Args:
            prompt_name: Name of the prompt in Langfuse
            label: Prompt label (production, staging, etc.)
            cache_ttl_seconds: Cache TTL (0 = no cache)
            version: Optional specific version number to fetch. When provided,
                     the label parameter is ignored.
            
        Returns:
            Tuple of (prompt_text, prompt_object)
        """
        try:
            from services.langfuse_service import get_prompt

            if version is not None:
                return self._get_prompt_by_version(prompt_name, version)
            
            prompt = get_prompt(prompt_name, label=label, cache_ttl_seconds=cache_ttl_seconds)
            if not prompt:
                logger.warning(f"Prompt '{prompt_name}' not found with label '{label}'")
                return None, None
            
            prompt_text = self._extract_prompt_text(prompt)
            
            logger.info(
                f"Fetched prompt '{prompt_name}' (version={getattr(prompt, 'version', 'unknown')})"
            )
            return prompt_text, prompt
            
        except Exception as e:
            logger.error(f"Failed to fetch prompt '{prompt_name}': {e}")
            return None, None
    
    @staticmethod
    def _extract_prompt_text(prompt: Any) -> str:
        """Extract the text content from a Langfuse prompt object.

        Langfuse text prompts expose a ``.prompt`` string attribute.
        Chat prompts instead provide ``get_langchain_prompt()`` (a Langfuse
        SDK helper, *not* a LangChain dependency) which returns message
        objects whose content we join into a single string.

        Args:
            prompt: A Langfuse prompt object (text or chat type).

        Returns:
            The prompt content as a plain string.
        """
        if hasattr(prompt, "prompt"):
            return prompt.prompt
        if hasattr(prompt, "get_langchain_prompt"):
            messages = prompt.get_langchain_prompt().messages
            return "\n\n".join([str(m.content) for m in messages])
        return str(prompt)

    def _get_prompt_by_version(
        self,
        prompt_name: str,
        version: int,
    ) -> tuple[Optional[str], Optional[Any]]:
        """
        Fetch a specific version of a prompt from Langfuse.

        Args:
            prompt_name: Name of the prompt in Langfuse
            version: The version number to fetch

        Returns:
            Tuple of (prompt_text, prompt_object)
        """
        try:
            from services.langfuse_service import get_prompt

            prompt = get_prompt(prompt_name, version=version, cache_ttl_seconds=0)
            if not prompt:
                logger.warning(
                    f"Prompt '{prompt_name}' version {version} not found"
                )
                return None, None

            prompt_text = self._extract_prompt_text(prompt)

            logger.info(
                f"Fetched prompt '{prompt_name}' version {version}"
            )
            return prompt_text, prompt

        except Exception as e:
            logger.error(
                f"Failed to fetch prompt '{prompt_name}' version {version}: {e}"
            )
            return None, None

    def parse_sections(self, prompt_text: str) -> list[PromptSection]:
        """
        Parse a prompt into identifiable sections.
        
        Args:
            prompt_text: The full prompt text
            
        Returns:
            List of PromptSection objects
        """
        lines = prompt_text.split("\n")
        sections: list[PromptSection] = []
        headers: list[tuple[int, str, str, int]] = []

        in_code_block = False
        for i, line in enumerate(lines):
            if self.CODE_BLOCK_RE.match(line):
                in_code_block = not in_code_block
                continue
            if in_code_block:
                continue

            header_match = self.MARKDOWN_HEADER_RE.match(line)
            if not header_match:
                continue

            header_line = line.strip()
            section_name = self._heading_to_section_name(header_line)
            headers.append((i + 1, header_line, section_name, len(header_match.group(1))))

        # Fallback for legacy prompts that may not use markdown headings.
        if not headers:
            for i, line in enumerate(lines):
                stripped_line = line.strip()
                if not stripped_line:
                    continue
                for pattern, section_name in self._compiled_patterns:
                    if pattern.search(line) or pattern.search(f"# {stripped_line}"):
                        headers.append((i + 1, stripped_line, section_name, 2))
                        break

        if not headers:
            sections.append(PromptSection(
                name="FULL_PROMPT",
                header="",
                content=prompt_text,
                line_start=1,
                line_end=len(lines),
            ))
            logger.info("Parsed 1 section from prompt (full prompt fallback)")
            return sections

        first_header_line = headers[0][0]
        if first_header_line > 1:
            preamble_end = first_header_line - 1
            preamble_content = "\n".join(lines[0:preamble_end])
            if preamble_content.strip():
                sections.append(PromptSection(
                    name="PREAMBLE",
                    header="(preamble)",
                    content=preamble_content,
                    line_start=1,
                    line_end=preamble_end,
                ))

        for idx, (line_start, header, section_name, heading_level) in enumerate(headers):
            line_end = headers[idx + 1][0] - 1 if idx + 1 < len(headers) else len(lines)
            section_content = "\n".join(lines[line_start - 1:line_end])
            sections.append(PromptSection(
                name=section_name,
                header=header,
                content=section_content,
                line_start=line_start,
                line_end=line_end,
                heading_level=heading_level,
            ))

        sections = self._annotate_section_policies(sections)
        logger.info("Parsed %s sections from prompt", len(sections))
        return sections
    
    def get_sections_for_evaluator(self, evaluator_name: str) -> list[str]:
        """
        Get likely prompt sections related to an evaluator.
        
        Args:
            evaluator_name: Name of the evaluator
            
        Returns:
            List of section names that may be related
        """
        # Normalize evaluator name
        normalized = evaluator_name.lower().replace("-", "_").replace(" ", "_")
        
        # Check direct mapping
        for key, sections in self.EVALUATOR_TO_SECTION_MAP.items():
            if key in normalized or normalized in key:
                return sections
        
        # Fuzzy match
        for key, sections in self.EVALUATOR_TO_SECTION_MAP.items():
            if any(word in normalized for word in key.split("_")):
                return sections
        
        # Default to the editable company block
        return ["COMPANY_CONTEXT_AND_COACHING_SECTION"]
    
    def find_section_by_name(
        self,
        sections: list[PromptSection],
        name: str,
    ) -> Optional[PromptSection]:
        """Find a section by name (case-insensitive)."""
        normalized = name.upper().replace("-", "_").replace(" ", "_")
        for section in sections:
            if section.name == normalized:
                return section
            if section.name.startswith(f"{normalized}_"):
                return section
            if normalized.startswith(f"{section.name}_"):
                return section
        return None
    
    def get_section_context(
        self,
        prompt_text: str,
        line_start: int,
        line_end: int,
        context_lines: int = 3,
    ) -> str:
        """
        Get a section of the prompt with surrounding context.
        
        Args:
            prompt_text: Full prompt text
            line_start: Starting line (1-indexed)
            line_end: Ending line (1-indexed)
            context_lines: Number of context lines before/after
            
        Returns:
            Section text with context
        """
        lines = prompt_text.split("\n")
        
        start = max(0, line_start - 1 - context_lines)
        end = min(len(lines), line_end + context_lines)
        
        return "\n".join(lines[start:end])
