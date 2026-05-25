"""
EvaluatorBuilderAgent – LLM-powered evaluator rubric generator.

Takes a user's plain-English description of what they want to evaluate
and generates a structured judge prompt/rubric using Gemini.  The rubric
follows the standard template format with {{transcript}} placeholder and
0-100 scoring scale.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from dataclasses import dataclass, field
from typing import Any, Optional

import google.genai as genai

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Output dataclass
# ---------------------------------------------------------------------------

@dataclass
class BuilderOutput:
    """Structured output from the builder agent."""

    suggested_name: str
    suggested_slug: str
    suggested_description: str
    rubric: str
    key_checkpoints: list[str] = field(default_factory=list)
    diagnostic_tags: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Constant: appended to every generated rubric
# ---------------------------------------------------------------------------

OUTPUT_INSTRUCTIONS_BLOCK = """
OUTPUT INSTRUCTIONS
Output exactly TWO lines and nothing else:

Line 1: Score: <integer between 0 and 100>
Line 2: Reason: <one clear sentence explaining why this score was assigned>
""".strip()


# ---------------------------------------------------------------------------
# Meta-prompt for the builder
# ---------------------------------------------------------------------------

META_PROMPT = """You are an expert at designing LLM-as-a-Judge evaluation rubrics for AI sales agent conversations.

A user wants to create a custom evaluator for their AI sales agent. Based on their description, generate a comprehensive evaluation rubric that will be used as a judge prompt template.

**User's Description:**
{user_description}

{name_hint_section}

{goal_context_section}

{training_context_section}

**Your Task:**
Generate a complete evaluation rubric following the EXACT structure below. The rubric will be used as a prompt template where {{{{transcript}}}} is replaced with the actual conversation at runtime.

**REQUIRED STRUCTURE (follow this order exactly):**

1. **OBJECTIVE** – 1-3 sentences describing what is being evaluated. Be specific about the evaluation dimension. If there are nuances or context that apply (e.g., "This is a demo-first experience"), state them here.

2. **Transcript context line** – Always include exactly:
   ```
   Conversation Transcript (alternating Agent/User):
   {{{{transcript}}}}
   ```

3. **EVALUATION CRITERIA** – 3-7 numbered criteria the judge should check. Use second person ("The Agent should…"). Include both what to look for and what behavior is expected. Group related points under sub-headings if the evaluation has multiple dimensions.

4. **WHAT COUNTS AS WEAK OR FAILED [brief label]** – 4-7 bullet points of specific anti-patterns or failure modes. Be concrete with examples of bad behavior (e.g., "Asking 'What brings you here today?' without follow-up on the answer").

5. **SCORING GUIDELINES (0–100)** – Exactly four score ranges with descriptions. Use this layout:
   - 90-100: Excellent — [describe ideal behavior]
   - 70-89: Strong/Good — [describe mostly-good behavior with minor gaps]
   - 40-69: Partial/Acceptable — [describe mediocre behavior with notable issues]
   - 0-39: Poor/Failed — [describe absent or critically flawed behavior]

   After the ranges, optionally include a one-line note clarifying what this eval focuses on and what it does NOT score.

6. **ADDITIONAL GUIDANCE** – 3-5 bullet points of extra tips for the judge. Clarify edge cases, scoring nuances, and what should NOT affect the score.

**IMPORTANT RULES**
- Do NOT include output instructions or output format section — they are appended automatically.
- Use {{{{transcript}}}} exactly once, in the transcript context line after the OBJECTIVE section.
- Keep the rubric focused on ONE evaluation dimension.
- Prefer customer/business outcome criteria tied to the user's stated goal over generic sales categories.
- Use training context as grounding for what the customer cares about, who the agent serves, and what behavior should be optimized. Do not create broad categories like "knowledge accuracy" unless they directly support the stated goal.
- Diagnostic concepts such as discovery, objection handling, tone, asset grounding, or qualification should appear as pass/fail signals only when they explain the goal-level criterion.
- Score ranges use an en-dash (–) not a hyphen.
- Be specific enough to produce consistent scores across different transcripts.
- All criteria should relate to sales/demo conversations between an AI agent and a prospect/user.
- Use clear, professional language. Avoid filler.

**Output Format:**
Return a JSON object with these fields:
{{
  "suggested_name": "3-5 word professional evaluator name",
  "suggested_slug": "lowercase_with_underscores (max 128 chars, no special chars)",
  "suggested_description": "1-2 sentence description of what this evaluator measures",
  "rubric": "The complete rubric text following the structure above (without output instructions)",
  "key_checkpoints": ["3-7 specific behaviors/qualities the judge checks"],
  "diagnostic_tags": ["2-5 short snake_case tags for diagnostic concepts this criterion touches"]
}}

Return ONLY the JSON object, no markdown fences, no extra text."""


# ---------------------------------------------------------------------------
# Agent class
# ---------------------------------------------------------------------------

class EvaluatorBuilderAgent:
    """Generates judge prompt rubrics from plain-English descriptions."""

    def __init__(self) -> None:
        self._client: Optional[genai.Client] = None

    def _get_client(self) -> genai.Client:
        if self._client:
            return self._client
        api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
        if not api_key:
            raise ValueError("GEMINI_API_KEY or GOOGLE_API_KEY not configured")
        self._client = genai.Client(api_key=api_key)
        return self._client

    @staticmethod
    def _coerce_string_list(value: Any, *, max_items: int) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            values = [value]
        elif isinstance(value, list):
            values = value
        else:
            return []

        result: list[str] = []
        for item in values:
            if item is None:
                continue
            text = str(item).strip()
            if text:
                result.append(text)
            if len(result) >= max_items:
                break
        return result

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def generate(
        self,
        description: str,
        name_hint: Optional[str] = None,
        *,
        training_context: Optional[dict[str, Any]] = None,
        optimization_goal: Optional[str] = None,
        desired_outcome: Optional[str] = None,
        target_audience: Optional[str] = None,
        model: str = "gemini-2.5-flash",
        temperature: float = 0.4,
    ) -> BuilderOutput:
        """Generate a judge rubric from a plain-English description.

        Args:
            description: The user's natural-language description of what to evaluate.
            name_hint: Optional name or topic hint to guide naming.
            training_context: Optional compact onboarding/interviewer context.
            optimization_goal: Optional customer goal this evaluator should optimize around.
            desired_outcome: Optional visitor/customer outcome.
            target_audience: Optional persona or audience segment.
            model: Gemini model to use for generation.
            temperature: Sampling temperature.

        Returns:
            BuilderOutput with suggested metadata and the full rubric text
            (including appended OUTPUT INSTRUCTIONS block).
        """
        prompt = self._build_meta_prompt(
            description,
            name_hint,
            training_context=training_context,
            optimization_goal=optimization_goal,
            desired_outcome=desired_outcome,
            target_audience=target_audience,
        )
        client = self._get_client()

        max_attempts = 3
        last_error = ""
        for attempt in range(1, max_attempts + 1):
            current_prompt = prompt
            if attempt > 1:
                # On retry, add explicit reminder about structure
                current_prompt = (
                    prompt
                    + f"\n\n⚠️ RETRY (attempt {attempt}/{max_attempts}): "
                    + "Your previous response did NOT follow the required structure. "
                    + "You MUST include ALL of these sections in order: "
                    + "1) OBJECTIVE, 2) Conversation Transcript with {{transcript}}, "
                    + "3) EVALUATION CRITERIA, 4) WHAT COUNTS AS WEAK OR FAILED, "
                    + "5) SCORING GUIDELINES (0–100), 6) ADDITIONAL GUIDANCE. "
                    + f"Previous error: {last_error}"
                )

            response = await asyncio.to_thread(
                client.models.generate_content,
                model=model,
                contents=current_prompt,
                config={
                    "temperature": temperature,
                    "response_mime_type": "application/json",
                },
            )
            text = (getattr(response, "text", "") or "").strip()
            payload = self._extract_json(text)
            if not payload:
                last_error = "Did not return valid JSON"
                logger.warning(
                    "Builder agent attempt %d/%d: %s. Raw: %s",
                    attempt, max_attempts, last_error, text[:300],
                )
                if attempt >= max_attempts:
                    raise ValueError(
                        f"Builder agent did not return valid JSON after {max_attempts} attempts. "
                        f"Raw response:\n{text[:1000]}"
                    )
                continue

            rubric_body = (payload.get("rubric") or "").strip()
            if not rubric_body:
                last_error = "Empty rubric"
                logger.warning(
                    "Builder agent attempt %d/%d: %s",
                    attempt, max_attempts, last_error,
                )
                if attempt >= max_attempts:
                    raise ValueError("Builder agent returned empty rubric")
                continue

            # Validate the rubric follows the required structure
            validation_errors = self._validate_rubric_structure(rubric_body)
            if validation_errors:
                last_error = "; ".join(validation_errors)
                logger.warning(
                    "Builder agent attempt %d/%d: structure validation failed: %s",
                    attempt, max_attempts, last_error,
                )
                if attempt >= max_attempts:
                    # On final attempt, fix what we can and proceed
                    rubric_body = self._fix_rubric_structure(rubric_body)
                    logger.info("Builder agent: applied structural fixes on final attempt")
                else:
                    continue

            # Append the fixed output-instructions block
            full_rubric = rubric_body + "\n\n" + OUTPUT_INSTRUCTIONS_BLOCK

            slug = self._sanitize_slug(payload.get("suggested_slug", ""))
            if not slug:
                slug = self._sanitize_slug(payload.get("suggested_name", "evaluator"))

            return BuilderOutput(
                suggested_name=payload.get("suggested_name", "Custom Evaluator"),
                suggested_slug=slug,
                suggested_description=payload.get("suggested_description", ""),
                rubric=full_rubric,
                key_checkpoints=self._coerce_string_list(
                    payload.get("key_checkpoints"),
                    max_items=7,
                ),
                diagnostic_tags=self._coerce_string_list(
                    payload.get("diagnostic_tags"),
                    max_items=5,
                ),
            )

        # Should not reach here, but safety net
        raise ValueError(f"Builder agent failed after {max_attempts} attempts: {last_error}")

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    @staticmethod
    def _build_meta_prompt(
        description: str,
        name_hint: Optional[str],
        *,
        training_context: Optional[dict[str, Any]] = None,
        optimization_goal: Optional[str] = None,
        desired_outcome: Optional[str] = None,
        target_audience: Optional[str] = None,
    ) -> str:
        name_section = ""
        if name_hint:
            name_section = f"**Name/Topic Hint:** {name_hint}"
        goal_lines = []
        if optimization_goal:
            goal_lines.append(f"- Optimization goal: {optimization_goal}")
        if desired_outcome:
            goal_lines.append(f"- Desired visitor/customer outcome: {desired_outcome}")
        if target_audience:
            goal_lines.append(f"- Target audience/persona: {target_audience}")
        goal_context_section = ""
        if goal_lines:
            goal_context_section = (
                "**Goal Context:**\n"
                + "\n".join(goal_lines)
                + "\n\nDesign the evaluator around this goal first. The rubric should score whether the conversation moved the visitor toward this outcome appropriately."
            )

        training_context_section = ""
        if training_context:
            training_context_section = (
                "**Onboarding / Training Context (compact JSON):**\n"
                "Use this as grounding for company-specific goals, audiences, content, and constraints. "
                "Do not copy it verbatim into the rubric unless directly useful.\n"
                "```json\n"
                f"{json.dumps(training_context, indent=2, default=str)[:6000]}\n"
                "```"
            )
        return META_PROMPT.format(
            user_description=description,
            name_hint_section=name_section,
            goal_context_section=goal_context_section,
            training_context_section=training_context_section,
        )

    @staticmethod
    def _sanitize_slug(raw: str) -> str:
        slug = re.sub(r"[^a-z0-9]+", "_", raw.strip().lower()).strip("_")
        return slug[:128] if slug else ""

    @staticmethod
    def _extract_json(text: str) -> Optional[dict[str, Any]]:
        """Extract the first JSON object from free-form LLM output."""
        if not text:
            return None

        # Strip markdown fences if present
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.MULTILINE)
        text = re.sub(r"```\s*$", "", text, flags=re.MULTILINE)
        text = text.strip()

        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass

        # Scan for first '{' and try raw_decode
        decoder = json.JSONDecoder()
        for i, ch in enumerate(text):
            if ch != "{":
                continue
            try:
                parsed, _ = decoder.raw_decode(text[i:])
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                continue

        return None

    # ------------------------------------------------------------------
    # Rubric structure validation & fixing
    # ------------------------------------------------------------------

    # Required sections in order. Each tuple: (section_label, regex_pattern)
    _REQUIRED_SECTIONS = [
        ("OBJECTIVE", r"(?:^|\n)\s*(?:\*\*)?OBJECTIVE(?:\*\*)?"),
        ("{{transcript}}", r"\{\{transcript\}\}"),
        ("EVALUATION CRITERIA", r"(?:^|\n)\s*(?:\*\*)?EVALUATION CRITERIA(?:\*\*)?"),
        (
            "WHAT COUNTS AS WEAK OR FAILED",
            r"(?:^|\n)\s*(?:\*\*)?WHAT COUNTS AS WEAK",
        ),
        (
            "SCORING GUIDELINES",
            r"(?:^|\n)\s*(?:\*\*)?SCORING GUIDELINES\s*\(?0[\u2013\-–]100\)?(?:\*\*)?",
        ),
        ("ADDITIONAL GUIDANCE", r"(?:^|\n)\s*(?:\*\*)?ADDITIONAL GUIDANCE(?:\*\*)?"),
    ]

    @classmethod
    def _validate_rubric_structure(cls, rubric: str) -> list[str]:
        """Check that the rubric contains all required sections.

        Returns a list of error strings (empty == valid).
        """
        errors: list[str] = []
        for label, pattern in cls._REQUIRED_SECTIONS:
            if not re.search(pattern, rubric, re.IGNORECASE):
                errors.append(f"Missing section: {label}")
        # Check no OUTPUT INSTRUCTIONS — we append that ourselves
        if re.search(r"OUTPUT INSTRUCTIONS", rubric, re.IGNORECASE):
            errors.append("Contains OUTPUT INSTRUCTIONS (should be omitted)")
        return errors

    @staticmethod
    def _fix_rubric_structure(rubric: str) -> str:
        """Best-effort fixes for common structural issues."""
        # Remove any OUTPUT INSTRUCTIONS the LLM may have included
        rubric = re.sub(
            r"\n*OUTPUT INSTRUCTIONS.*",
            "",
            rubric,
            flags=re.IGNORECASE | re.DOTALL,
        )

        # If {{transcript}} is missing, insert it after OBJECTIVE
        if "{{transcript}}" not in rubric:
            # Try to insert after OBJECTIVE section
            obj_match = re.search(
                r"(OBJECTIVE.*?)(\n\s*(?:EVALUATION|WHAT COUNTS))",
                rubric,
                re.IGNORECASE | re.DOTALL,
            )
            if obj_match:
                insert_point = obj_match.end(1)
                transcript_block = (
                    "\n\nConversation Transcript (alternating Agent/User):\n"
                    "{{transcript}}\n"
                )
                rubric = rubric[:insert_point] + transcript_block + rubric[insert_point:]
            else:
                # Fallback: prepend transcript block after first paragraph
                rubric = rubric + (
                    "\n\nConversation Transcript (alternating Agent/User):\n"
                    "{{transcript}}\n"
                )

        return rubric.strip()
