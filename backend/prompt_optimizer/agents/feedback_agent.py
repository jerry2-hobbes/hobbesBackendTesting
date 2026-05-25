"""
Feedback Agent.

Analyzes low-scoring traces to identify failure patterns and responsible prompt sections.
"""

import json
import logging
import asyncio
import random
from typing import Optional
from uuid import uuid4

from prompt_optimizer.schemas.models import (
    LowScoreTrace,
    FailurePattern,
    ResponsibleSection,
    FeedbackOutput,
)
from prompt_optimizer.services.prompt_service import PromptSection, PromptService
from prompt_optimizer.config import (
    DEFAULT_LLM_CONFIG,
    generate_optimizer_text,
    get_optimizer_llm_client,
)

logger = logging.getLogger(__name__)


FEEDBACK_AGENT_PROMPT = """You are an expert prompt engineer analyzing evaluation failures for a sales agent AI.

## TASK
Analyze the failure patterns from evaluator scores and identify which sections of the prompt need improvement.
{user_context}
## INPUT

### Low-Scoring Traces
The following traces scored below {threshold}% on at least one evaluator:

{trace_summaries}

### Original Prompt Sections
The prompt is organized into these sections:

{prompt_sections}

## INSTRUCTIONS

1. **Identify Failure Patterns**: Look for common themes across the low-scoring traces. Group similar issues together.

2. **Map to Prompt Sections**: For each failure pattern, identify which prompt section(s) are likely responsible.

3. **Prioritize by Severity**: Rank patterns by how critical they are to fix (frequency × impact). If the user requested a specific improvement, patterns related to that request should be ranked highest.

4. **Provide Actionable Insights**: Be specific about what's missing or incorrect in each section.
5. **Recommend Change Shape**: For each responsible section, indicate whether the fix should mainly modify existing guidance, add a new subsection, remove conflicting guidance, or update factual content.

## WRITING STYLE
- Write the summary in a conversational, customer-friendly tone — as if you are explaining findings to a non-technical user.
- Use plain language: say "Hobbes isn't asking deep enough discovery questions" instead of "qualification_score evaluator scored below threshold."
- If a user improvement request was provided, reference it directly in the summary (e.g., "Based on your request to improve pricing objection handling, here's what I found...").
- Write pattern names as clear, readable descriptions (e.g., "Discovery questions need more depth") rather than evaluator-internal names (e.g., "Low performance: qualification_score").
- Write pattern descriptions from the perspective of what the agent is doing wrong in conversations, not from the perspective of evaluator metrics.

## OUTPUT FORMAT

Return a JSON object with this exact structure:
```json
{{
  "failure_patterns": [
    {{
      "pattern_id": "P1",
      "pattern_name": "Short descriptive name in plain language",
      "description": "Customer-friendly description of what the agent is doing wrong and how it affects conversations",
      "evaluators_affected": ["evaluator_name_1", "evaluator_name_2"],
      "example_reasoning": ["Plain-language example of the issue from a real conversation"],
      "severity": "high|medium|low"
    }}
  ],
  "responsible_sections": [
    {{
      "section_name": "GUARDRAILS",
      "section_header": "## GUARDRAILS AND BOUNDARIES",
      "line_start": 100,
      "line_end": 150,
      "issues": ["Issue 1", "Issue 2"],
      "related_patterns": ["P1", "P2"],
      "confidence": 0.85,
      "recommended_action": "add|modify|remove",
      "change_strategy": "modify_existing|add_subsection|remove_conflict|update_fact|flexible"
    }}
  ],
  "severity_ranking": ["P1", "P3", "P2"],
  "summary": "Conversational 2-4 sentence summary that references the user's request (if any) and explains findings in plain language. Address the user directly."
}}
```

IMPORTANT:
- Use ONLY the section names from the provided prompt sections
- Be specific and actionable in your analysis
- Focus on issues that can be fixed by modifying the prompt
- Include actual line numbers from the prompt sections
- Default to `modify` / `modify_existing` when the section already covers the topic and just needs stronger wording, fuller guidance, or updated facts
- Use `add` / `add_subsection` only when a genuinely new subsection is needed
- Use `remove` / `remove_conflict` only when conflicting or stale guidance should be deleted
"""


class FeedbackAgent:
    """
    Analyzes failure patterns from low-scoring traces.
    
    Uses the shared optimizer LLM to:
    - Identify common failure themes
    - Map failures to prompt sections
    - Rank issues by severity
    """
    
    def __init__(
        self,
        model: Optional[str] = None,
        temperature: Optional[float] = None,
    ):
        """
        Initialize the feedback agent.
        
        Args:
            model: Model to use (defaults to shared config)
            temperature: Model temperature (defaults to shared config)
        """
        self.model = model or DEFAULT_LLM_CONFIG.model
        self.temperature = temperature if temperature is not None else DEFAULT_LLM_CONFIG.temperature
        self._client = None
        self._prompt_service = PromptService()
    
    def _get_client(self):
        """Get or initialize the optimizer LLM client using shared configuration."""
        if self._client is not None:
            return self._client
        
        self._client = get_optimizer_llm_client()
        return self._client
    
    def _format_trace_summaries(
        self,
        traces: list[LowScoreTrace],
        max_traces: int = 20,
        max_reasoning_length: int = 500,
    ) -> str:
        """Format trace summaries for the prompt."""
        summaries = []
        
        for i, trace in enumerate(traces[:max_traces]):
            summary_parts = [f"### Trace {i + 1} (ID: {trace.trace_id[:12]}...)"]
            
            for score in trace.low_score_evaluators:
                reasoning = score.reasoning or "No reasoning provided"
                if len(reasoning) > max_reasoning_length:
                    reasoning = reasoning[:max_reasoning_length] + "..."
                
                summary_parts.append(
                    f"- **{score.evaluator_name}**: Score {score.score:.2f} ({score.score * 100:.0f}%)\n"
                    f"  Reasoning: {reasoning}"
                )
            
            summaries.append("\n".join(summary_parts))
        
        if len(traces) > max_traces:
            summaries.append(f"\n... and {len(traces) - max_traces} more traces")
        
        return "\n\n".join(summaries)
    
    def _format_prompt_sections(self, sections: list[PromptSection]) -> str:
        """Format prompt sections for the agent."""
        formatted = []
        
        for section in sections:
            # Show first few lines of content
            content_preview = section.content[:500]
            if len(section.content) > 500:
                content_preview += "..."
            
            policy_bits = []
            if section.section_type:
                policy_bits.append(f"Policy: {section.section_type}")
            if section.policy_prompt_name:
                policy_bits.append(f"Policy section: `{section.policy_prompt_name}`")
            if section.editable_notes:
                policy_bits.append(f"Editability: {section.editable_notes}")

            policy_block = f"\n{' | '.join(policy_bits)}" if policy_bits else ""

            formatted.append(
                f"### {section.name}\n"
                f"Header: `{section.header}`\n"
                f"Lines: {section.line_start}-{section.line_end}\n"
                f"{policy_block}\n"
                f"Content preview:\n```\n{content_preview}\n```"
            )

        return "\n\n".join(formatted)

    def _enrich_responsible_section(
        self,
        responsible_section: ResponsibleSection,
        prompt_sections: list[PromptSection],
    ) -> ResponsibleSection:
        """Attach canonical section-policy metadata to a responsible section."""
        matched = self._prompt_service.find_section_by_name(prompt_sections, responsible_section.section_name)

        if matched is None:
            for section in prompt_sections:
                if section.line_start <= responsible_section.line_start <= section.line_end:
                    matched = section
                    break

        if matched is None:
            return responsible_section

        responsible_section.section_header = matched.header or responsible_section.section_header
        responsible_section.line_start = matched.line_start
        responsible_section.line_end = matched.line_end
        responsible_section.policy_prompt_name = matched.policy_prompt_name
        responsible_section.section_type = matched.section_type
        responsible_section.policy_anchor_name = matched.policy_anchor_name
        responsible_section.editable_line_start = matched.editable_line_start
        responsible_section.editable_line_end = matched.editable_line_end
        responsible_section.edit_mode = matched.edit_mode
        responsible_section.editable_notes = matched.editable_notes
        return responsible_section

    def _is_transient_llm_error(self, exc: Exception) -> bool:
        """Return True for retryable model/backend errors."""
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

    async def _generate_analysis_json(self, client: object, prompt: str) -> dict:
        """Generate JSON analysis with retries for transient model failures."""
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
                return self._parse_json_response(raw_text)
            except Exception as exc:
                current_error = exc

            last_error = current_error
            should_retry = attempt < max_retries - 1 and self._is_transient_llm_error(current_error)
            if not should_retry:
                raise current_error

            delay = base_delay * (2 ** attempt) + random.uniform(0, 0.5)
            logger.warning(
                "Feedback agent transient failure (attempt %s/%s): %s. Retrying in %.1fs...",
                attempt + 1,
                max_retries,
                current_error,
                delay,
            )
            await asyncio.sleep(delay)

        # Defensive fallback; loop should either return or raise.
        raise RuntimeError(str(last_error or "unknown feedback generation error"))

    def _build_fallback_feedback(
        self,
        low_score_traces: list[LowScoreTrace],
        prompt_sections: list[PromptSection],
        score_threshold: float,
        reason: str,
    ) -> FeedbackOutput:
        """
        Build deterministic feedback from evaluator score reasons when LLM analysis fails.
        """
        if not low_score_traces:
            return FeedbackOutput(
                failure_patterns=[],
                responsible_sections=[],
                severity_ranking=[],
                summary=f"Fallback analysis unavailable: {reason}",
                total_traces_analyzed=0,
                total_low_scores=0,
            )

        buckets: dict[str, dict] = {}
        for trace in low_score_traces:
            for score in trace.low_score_evaluators:
                evaluator = score.evaluator_name or "unknown_evaluator"
                bucket = buckets.setdefault(
                    evaluator,
                    {"count": 0, "worst": 1.0, "reasons": []},
                )
                bucket["count"] += 1
                bucket["worst"] = min(bucket["worst"], float(score.score))
                reason_text = (score.reasoning or "").strip()
                if reason_text and reason_text not in bucket["reasons"]:
                    bucket["reasons"].append(reason_text)

        ranked = sorted(
            buckets.items(),
            key=lambda item: (-item[1]["count"], item[1]["worst"], item[0].lower()),
        )

        max_patterns = min(5, len(ranked))
        failure_patterns: list[FailurePattern] = []
        responsible_sections: list[ResponsibleSection] = []
        severity_ranking: list[str] = []

        trace_count = max(1, len(low_score_traces))
        for idx, (evaluator, data) in enumerate(ranked[:max_patterns], start=1):
            pid = f"P{idx}"
            severity = "low"
            coverage = data["count"] / trace_count
            if coverage >= 0.5 or data["worst"] < max(0.4, score_threshold - 0.2):
                severity = "high"
            elif coverage >= 0.25 or data["worst"] < score_threshold:
                severity = "medium"

            example_reasoning = data["reasons"][:3] or [
                "Evaluator flagged this area as underperforming."
            ]

            failure_patterns.append(
                FailurePattern(
                    pattern_id=pid,
                    pattern_name=f"Low performance: {evaluator}",
                    description=(
                        f"{evaluator} scored below threshold on {data['count']} of {trace_count} "
                        "low-score traces."
                    ),
                    evaluators_affected=[evaluator],
                    example_reasoning=example_reasoning,
                    severity=severity,
                )
            )
            severity_ranking.append(pid)

            candidate_names = self._prompt_service.get_sections_for_evaluator(evaluator)
            section = None
            for section_name in candidate_names:
                section = self._prompt_service.find_section_by_name(prompt_sections, section_name)
                if section:
                    break
            if section is None and prompt_sections:
                section = prompt_sections[0]

            if section is None:
                continue

            issues = []
            for reason_text in example_reasoning[:2]:
                issues.append(f"Evaluator reason: {reason_text}")

            responsible_sections.append(
                self._enrich_responsible_section(ResponsibleSection(
                    section_name=section.name,
                    section_header=section.header,
                    line_start=section.line_start,
                    line_end=section.line_end,
                    issues=issues or [f"Improve guidance for evaluator: {evaluator}"],
                    related_patterns=[pid],
                    confidence=0.6,
                    recommended_action="modify",
                    change_strategy="flexible",
                ), prompt_sections)
            )

        summary = (
            "Fallback analysis generated from evaluator score reasons because model-based "
            f"feedback failed ({reason})."
        )
        return FeedbackOutput(
            failure_patterns=failure_patterns,
            responsible_sections=responsible_sections,
            severity_ranking=severity_ranking,
            summary=summary,
            total_traces_analyzed=len(low_score_traces),
            total_low_scores=sum(len(t.low_score_evaluators) for t in low_score_traces),
        )
    
    async def analyze(
        self,
        low_score_traces: list[LowScoreTrace],
        prompt_sections: list[PromptSection],
        score_threshold: float = 0.6,
        improvement_request: Optional[str] = None,
        improvement_focus_summary: Optional[str] = None,
        unchanged_areas_summary: Optional[str] = None,
        optimization_intent: str = "score_driven",
        requested_change_style: Optional[str] = None,
        planner_reasoning_summary: Optional[str] = None,
        must_preserve: Optional[list[str]] = None,
        target_section_rationales: Optional[list[dict] | list] = None,
    ) -> FeedbackOutput:
        """
        Analyze low-scoring traces and identify failure patterns.
        
        Args:
            low_score_traces: List of traces with low scores
            prompt_sections: Parsed sections of the original prompt
            score_threshold: Score threshold used
            improvement_request: User-facing summary of the requested improvement
            improvement_focus_summary: Areas the user wants to focus on
            unchanged_areas_summary: Areas the user wants to keep unchanged
            optimization_intent: Whether this is score_driven or targeted_revision
            
        Returns:
            FeedbackOutput with failure patterns and responsible sections
        """
        client = self._get_client()
        if not client:
            return FeedbackOutput(
                failure_patterns=[],
                responsible_sections=[],
                severity_ranking=[],
                summary="Failed to initialize optimizer LLM client",
                total_traces_analyzed=len(low_score_traces),
                total_low_scores=sum(len(t.low_score_evaluators) for t in low_score_traces),
            )
        
        # Build user context section for the prompt
        user_context_parts: list[str] = []
        if improvement_request or improvement_focus_summary or unchanged_areas_summary:
            user_context_parts.append("\n## USER CONTEXT")
            if optimization_intent == "targeted_revision":
                user_context_parts.append(
                    "The user explicitly requested a specific prompt change. "
                    "Prioritize patterns that relate to their request."
                )
            if improvement_request:
                user_context_parts.append(f"User's request: {improvement_request}")
            if improvement_focus_summary:
                user_context_parts.append(f"Focus areas: {improvement_focus_summary}")
            if unchanged_areas_summary:
                user_context_parts.append(f"Should stay unchanged: {unchanged_areas_summary}")
            if must_preserve:
                user_context_parts.append(
                    "Must preserve: " + "; ".join(item for item in must_preserve if item)
                )
            if requested_change_style:
                user_context_parts.append(f"Preferred change style: {requested_change_style}")
            if planner_reasoning_summary:
                user_context_parts.append(f"Planner rationale: {planner_reasoning_summary}")
            if target_section_rationales:
                user_context_parts.append("Planner-selected target sections:")
                for item in target_section_rationales:
                    policy_name = getattr(item, "policy_prompt_name", None) or item.get("policy_prompt_name")
                    section_header = getattr(item, "section_header", None) or item.get("section_header")
                    reason = getattr(item, "reason", None) or item.get("reason")
                    if policy_name and reason:
                        header_text = f" ({section_header})" if section_header else ""
                        user_context_parts.append(f"- {policy_name}{header_text}: {reason}")
            user_context_parts.append("")  # trailing newline
        user_context = "\n".join(user_context_parts) + "\n" if user_context_parts else "\n"

        # Format the prompt
        prompt = FEEDBACK_AGENT_PROMPT.format(
            threshold=int(score_threshold * 100),
            trace_summaries=self._format_trace_summaries(low_score_traces),
            prompt_sections=self._format_prompt_sections(prompt_sections),
            user_context=user_context,
        )
        
        try:
            # Generate content with transient retry support.
            result = await self._generate_analysis_json(client, prompt)

            if not result or not isinstance(result, dict):
                logger.warning("Feedback agent returned empty/invalid JSON; using fallback analysis")
                return self._build_fallback_feedback(
                    low_score_traces=low_score_traces,
                    prompt_sections=prompt_sections,
                    score_threshold=score_threshold,
                    reason="empty or invalid JSON response",
                )
            
            # Parse failure patterns
            failure_patterns = []
            for p in result.get("failure_patterns", []):
                failure_patterns.append(FailurePattern(
                    pattern_id=p.get("pattern_id", f"P{len(failure_patterns) + 1}"),
                    pattern_name=p.get("pattern_name", "Unknown"),
                    description=p.get("description", ""),
                    evaluators_affected=p.get("evaluators_affected", []),
                    example_reasoning=p.get("example_reasoning", []),
                    severity=p.get("severity", "medium"),
                ))
            
            # Parse responsible sections
            responsible_sections = []
            for s in result.get("responsible_sections", []):
                responsible_sections.append(self._enrich_responsible_section(ResponsibleSection(
                    section_name=s.get("section_name", "UNKNOWN"),
                    section_header=s.get("section_header", ""),
                    line_start=s.get("line_start", 1),
                    line_end=s.get("line_end", 1),
                    issues=s.get("issues", []),
                    related_patterns=s.get("related_patterns", []),
                    confidence=s.get("confidence", 0.8),
                    recommended_action=s.get("recommended_action"),
                    change_strategy=s.get("change_strategy"),
                ), prompt_sections))
            
            return FeedbackOutput(
                failure_patterns=failure_patterns,
                responsible_sections=responsible_sections,
                severity_ranking=result.get("severity_ranking", []),
                summary=result.get("summary", "Analysis completed"),
                total_traces_analyzed=len(low_score_traces),
                total_low_scores=sum(len(t.low_score_evaluators) for t in low_score_traces),
            )
            
        except Exception as e:
            logger.error(f"Feedback agent analysis failed: {e}")
            return self._build_fallback_feedback(
                low_score_traces=low_score_traces,
                prompt_sections=prompt_sections,
                score_threshold=score_threshold,
                reason=str(e),
            )
    
    def _parse_json_response(self, text: str) -> dict:
        """Parse JSON response with repair for common issues including truncation."""
        import re
        
        # Try direct parsing first
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            pass
        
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
        
        # Try to repair truncated JSON
        # This handles cases where the response was cut off mid-object or mid-array
        repaired = self._repair_truncated_json(cleaned)
        if repaired:
            try:
                return json.loads(repaired)
            except json.JSONDecodeError:
                pass
        
        # Try to extract any valid JSON object from the text
        # Look for the main structure pattern
        pattern = r'\{\s*"failure_patterns"\s*:'
        match = re.search(pattern, cleaned)
        if match:
            start = match.start()
            subset = cleaned[start:]
            repaired = self._repair_truncated_json(subset)
            if repaired:
                try:
                    return json.loads(repaired)
                except json.JSONDecodeError:
                    pass
        
        # Return empty dict if all fails
        logger.warning(f"Could not parse JSON response: {text[:500]}...")
        return {}
    
    def _repair_truncated_json(self, text: str) -> str:
        """Attempt to repair truncated JSON by closing unclosed brackets/braces."""
        if not text:
            return ""
        
        # Track open brackets and braces
        stack = []
        in_string = False
        escape_next = False
        
        for i, char in enumerate(text):
            if escape_next:
                escape_next = False
                continue
            
            if char == '\\':
                escape_next = True
                continue
            
            if char == '"' and not escape_next:
                in_string = not in_string
                continue
            
            if in_string:
                continue
            
            if char == '{':
                stack.append('}')
            elif char == '[':
                stack.append(']')
            elif char in '}]':
                if stack and stack[-1] == char:
                    stack.pop()
        
        # If we're still in a string, close it
        if in_string:
            text += '"'
        
        # Close any unclosed brackets/braces
        closing = ''.join(reversed(stack))
        
        return text + closing
