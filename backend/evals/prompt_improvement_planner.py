"""
Prompt improvement planner.

Runs a conversational prompt-improvement planning step before orchestration.
The planner is LLM-backed; section-policy enforcement remains deterministic.
When the LLM is unavailable, the planner returns status="error" instead of
attempting heuristic field extraction.
"""

from __future__ import annotations

import json
import logging
import os
import re
from json import JSONDecodeError, JSONDecoder
from typing import Any, Iterable, Literal, Optional

from pydantic import BaseModel, Field
from evals.optimization_workflow_contracts import (
    OptimizationWorkflowRequest,
    PromptImprovementDraftPlan,
    TargetSectionRationale,
)
from prompt_optimizer.config import (
    generate_optimizer_text,
    get_optimizer_llm_client,
)
from services.temporary_attachment_context_service import TemporaryAttachmentBundle
from services.prompt_section_policy import (
    get_editable_section_policy_names,
    get_global_section_policy_model,
)

logger = logging.getLogger(__name__)


class PromptImprovementPlannerOutput(BaseModel):
    status: Literal["clarifying", "ready", "out_of_scope"]
    assistant_message: str
    request_summary: Optional[str] = None
    verbatim_content: Optional[str] = None
    optimization_intent: Literal["score_driven", "targeted_revision"] = "score_driven"
    focus_tags: list[str] = Field(default_factory=list)
    target_policy_prompt_names: list[str] = Field(default_factory=list)
    requested_change_style: Literal[
        "modify_existing", "add_subsection", "remove_conflict", "update_fact", "flexible"
    ] = "flexible"
    target_audience: Optional[str] = None
    constraints: list[str] = Field(default_factory=list)
    must_preserve: list[str] = Field(default_factory=list)
    out_of_scope_topics: list[str] = Field(default_factory=list)
    reasoning_summary: Optional[str] = None
    target_section_rationales: list[TargetSectionRationale] = Field(default_factory=list)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    suggestion_labels: list[str] = Field(default_factory=list)


class EditableSectionDescriptor(BaseModel):
    policy_prompt_name: str
    section_header: str
    section_name: Optional[str] = None
    section_type: Optional[str] = None
    edit_mode: Optional[str] = None
    editable_notes: Optional[str] = None
    intent: Optional[str] = None
    excerpt: Optional[str] = None


class PromptImprovementPlanner:
    """LLM-backed planner for prompt-only improvement requests."""

    FOCUS_RULES = (
        {
            "tag": "greeting",
            "label": "opening and first response",
            "target_policies": (
                "company_prompt_body",
            ),
        },
        {
            "tag": "discovery",
            "label": "discovery questions and qualification phrasing",
            "target_policies": (
                "company_prompt_body",
            ),
        },
        {
            "tag": "demo_narration",
            "label": "demo narration and transitions",
            "target_policies": (
                "company_prompt_body",
                "get_tools_action_policy_section",
            ),
        },
        {
            "tag": "objections",
            "label": "objection handling",
            "target_policies": (
                "company_prompt_body",
            ),
        },
        {
            "tag": "closing",
            "label": "closing and CTA wording",
            "target_policies": (
                "company_prompt_body",
            ),
        },
        {
            "tag": "tone",
            "label": "tone and brand voice",
            "target_policies": (
                "company_prompt_body",
            ),
        },
        {
            "tag": "faq_positioning",
            "label": "FAQ and positioning responses",
            "target_policies": (
                "company_prompt_body",
            ),
        },
    )

    DEFAULT_UNCHANGED_AREAS = (
        "core tool behavior",
        "safety and escalation rules",
        "shared system behavior",
    )

    UPDATE_VERBS = (
        "update",
        "change",
        "revise",
        "correct",
        "refresh",
        "fix",
        "set",
        "make",
        "rewrite",
        "reword",
    )

    COMPANY_CONTEXT_HINTS = (
        "pricing",
        "pricing plan",
        "tier",
        "tiers",
        "billing",
        "faq",
        "competitor",
        "competitors",
        "integration",
        "integrations",
        "connector",
        "connectors",
        "deployment",
        "security",
        "compliance",
        "customer",
        "customers",
        "case study",
        "case studies",
        "roadmap",
        "feature",
        "features",
        "use case",
        "use cases",
        "objection",
        "objections",
        "discovery",
        "qualification",
        "calendar",
        "booking",
        "sla",
        "retention",
    )

    def __init__(self):
        self.model = os.getenv(
            "PROMPT_IMPROVEMENT_PLANNER_MODEL",
            "gpt-5.4-mini",
        )
        self.temperature = 0.2
        self.timeout_seconds = max(
            5.0,
            float(
                os.getenv(
                    "PROMPT_IMPROVEMENT_PLANNER_TIMEOUT_SECONDS",
                    "20",
                )
            ),
        )
        self.reasoning_effort = os.getenv(
            "PROMPT_IMPROVEMENT_PLANNER_REASONING_EFFORT",
            "low",
        ).strip().lower() or "low"
        self._client = None
        self._json_decoder = JSONDecoder()

    async def plan(
        self,
        *,
        messages: list[dict[str, str]],
        prior_state: dict[str, Any] | None = None,
        available_policy_prompt_names: Iterable[str] | None = None,
        editable_section_catalog: list[dict[str, Any]] | None = None,
        optimization_intent: Literal["score_driven", "targeted_revision"] | None = None,
        eval_scores: list[dict[str, Any]] | None = None,
        mode: str = "batch_simulation",
        dataset_names: list[str] | None = None,
        auto_discover_datasets: bool = True,
        override_since_date: str | None = None,
        override_until_date: str | None = None,
        max_traces: int = 500,
        qualification_filter: bool = False,
        trace_quality_filter: list[str] | None = None,
        langfuse_tags: list[str] | None = None,
        score_threshold: float = 60.0,
        max_changes: int = 5,
        pause_before_apply: bool = True,
        enable_ab_test: bool = True,
        run_custom_evaluators: bool = True,
        select_criteria_keys: list[str] | None = None,
        temporary_attachments: TemporaryAttachmentBundle | None = None,
    ) -> dict[str, Any]:
        editable_section_catalog = self._normalize_editable_section_catalog(editable_section_catalog)
        catalog_policy_names = [entry.policy_prompt_name for entry in editable_section_catalog]
        if available_policy_prompt_names:
            available_policy_prompt_names = [
                name
                for name in list(available_policy_prompt_names)
                if not catalog_policy_names or name in set(catalog_policy_names)
            ]
        else:
            available_policy_prompt_names = catalog_policy_names
        user_messages = [
            m.get("content", "").strip()
            for m in messages
            if m.get("role") == "user" and m.get("content")
        ]
        latest_user_message = user_messages[-1] if user_messages else ""
        combined_user_text = "\n".join(user_messages)
        lowered_user_text = combined_user_text.lower()
        previous_state = prior_state or {}
        previous_focus_tags = [
            tag
            for tag in list(previous_state.get("focus_tags") or [])
            if tag in self._known_focus_tags()
        ]

        llm_output = await self._run_llm_planner(
            messages=messages,
            prior_state=prior_state,
            available_policy_prompt_names=available_policy_prompt_names,
            editable_section_catalog=editable_section_catalog,
            eval_scores=eval_scores,
            temporary_attachments=temporary_attachments,
        )
        if llm_output is None:
            logger.warning("Prompt improvement planner LLM unavailable; returning error")
            return {
                "status": "error",
                "assistant_message": (
                    "The planner is temporarily unavailable. Please retry in a moment."
                ),
                "state": previous_state,
                "draft_plan": None,
            }

        focus_tags = [tag for tag in llm_output.focus_tags if tag in self._known_focus_tags()]
        raw_llm_target_policies = list(llm_output.target_policy_prompt_names or [])
        explicit_llm_target_policies = self._filter_available_policies(
            raw_llm_target_policies,
            available_policy_prompt_names,
        )
        if not focus_tags and not explicit_llm_target_policies:
            focus_tags = previous_focus_tags
        target_areas = [self._label_for_focus_tag(tag) for tag in focus_tags]
        target_audience = (
            llm_output.target_audience
            or previous_state.get("target_audience")
        )
        constraints = list(
            dict.fromkeys(
                list(previous_state.get("constraints") or [])
                + list(llm_output.constraints or [])
                + list(llm_output.must_preserve or [])
            )
        )
        explicit_target_section_rationales = self._filter_target_section_rationales(
            llm_output.target_section_rationales,
            available_policy_prompt_names,
        )
        inferred_catalog_policy_prompt_names = self._filter_available_policies(
            self._infer_catalog_policy_matches(
                lowered_user_text,
                editable_section_catalog,
            ),
            available_policy_prompt_names,
        )
        explicit_target_policy_prompt_names = list(
            dict.fromkeys(
                explicit_llm_target_policies
                + [item.policy_prompt_name for item in explicit_target_section_rationales]
            )
        )
        focus_target_policy_prompt_names = self._filter_available_policies(
            self._target_policies_for_tags(focus_tags),
            available_policy_prompt_names,
        )
        target_policy_prompt_names = (
            explicit_target_policy_prompt_names
            or focus_target_policy_prompt_names
            or inferred_catalog_policy_prompt_names
        )
        if not target_areas:
            target_areas = self._target_areas_for_policies(
                target_policy_prompt_names,
                editable_section_catalog,
            )
        target_policy_source = "none"
        explicit_targets_filtered = bool(raw_llm_target_policies) and (
            explicit_target_policy_prompt_names != raw_llm_target_policies
        )
        if explicit_target_policy_prompt_names and (
            explicit_targets_filtered
            or not focus_target_policy_prompt_names
            or explicit_target_policy_prompt_names != focus_target_policy_prompt_names
        ):
            target_policy_source = (
                "target_section_rationales"
                if explicit_target_section_rationales
                else "explicit_policies"
            )
        elif focus_target_policy_prompt_names:
            target_policy_source = "focus_tags"
        elif inferred_catalog_policy_prompt_names:
            target_policy_source = "catalog_match"
        effective_intent = (
            optimization_intent
            if optimization_intent in {"score_driven", "targeted_revision"}
            else (
                llm_output.optimization_intent
                if llm_output.optimization_intent in {"score_driven", "targeted_revision"}
                else "score_driven"
            )
        )
        request_summary = (
            llm_output.request_summary
            or previous_state.get("request_summary")
            or latest_user_message
        )
        verbatim_content = (
            llm_output.verbatim_content
            or previous_state.get("verbatim_content")
        )
        requested_change_style = self._normalize_requested_change_style(
            llm_output.requested_change_style,
            request_summary=request_summary,
            combined_user_text=combined_user_text,
            previous_value=previous_state.get("requested_change_style"),
        )

        state = {
            "request_summary": request_summary,
            "verbatim_content": verbatim_content,
            "optimization_intent": effective_intent,
            "requested_change_style": requested_change_style,
            "focus_tags": focus_tags,
            "target_areas": target_areas,
            "target_audience": target_audience,
            "constraints": constraints,
            "must_preserve": constraints,
            "field_confidence": {
                "request_summary": llm_output.confidence if request_summary else 0.0,
                "focus": llm_output.confidence if focus_tags else 0.0,
                "audience": llm_output.confidence if target_audience else 0.4,
                "constraints": llm_output.confidence if constraints else 0.45,
            },
            "out_of_scope_topics": llm_output.out_of_scope_topics,
            "target_policy_prompt_names": target_policy_prompt_names,
            "target_section_rationales": [
                item.model_dump(mode="json") for item in explicit_target_section_rationales
            ],
            "planner_reasoning_summary": llm_output.reasoning_summary,
            "clarification_count": int((prior_state or {}).get("clarification_count", 0))
            + (1 if llm_output.status == "clarifying" else 0),
            "planner_confidence": llm_output.confidence,
            "planner_mode": "llm",
            "target_policy_source": target_policy_source,
        }

        company_context_override = False
        if llm_output.status == "out_of_scope":
            if target_policy_prompt_names:
                company_context_override = self._is_company_context_prompt_update_request(
                    lowered_user_text,
                    target_policy_prompt_names,
                )
            else:
                normalized_text = self._normalize_semantic_text(lowered_user_text)
                company_context_override = (
                    self._contains_any_phrase(normalized_text, self.UPDATE_VERBS)
                    and self._contains_any_phrase(normalized_text, self.COMPANY_CONTEXT_HINTS)
                )

        if llm_output.status != "ready" and not company_context_override:
            return {
                "status": llm_output.status,
                "assistant_message": llm_output.assistant_message,
                "state": state,
                "draft_plan": None,
                "suggestion_labels": llm_output.suggestion_labels or None,
            }

        if company_context_override and not target_policy_prompt_names:
            target_policy_prompt_names = self._filter_available_policies(
                list(available_policy_prompt_names or []),
                available_policy_prompt_names,
            )
            target_areas = self._target_areas_for_policies(
                target_policy_prompt_names,
                editable_section_catalog or [],
            )
            state["target_policy_prompt_names"] = target_policy_prompt_names
            state["target_areas"] = target_areas
            state["target_policy_source"] = "company_context_override"

        unchanged = constraints or list(self.DEFAULT_UNCHANGED_AREAS)
        focus_summary = self._build_focus_summary(focus_tags, target_audience)
        if not focus_summary:
            fallback_focus = ", ".join(target_areas) or "prompt behavior"
            if target_audience:
                focus_summary = f"{fallback_focus} for {target_audience}"
            else:
                focus_summary = fallback_focus
        unchanged_summary = self._build_unchanged_summary(unchanged)

        workflow_request = self._build_workflow_request_model(
            optimization_intent=effective_intent,
            mode=mode,
            dataset_names=dataset_names,
            auto_discover_datasets=auto_discover_datasets,
            override_since_date=override_since_date,
            override_until_date=override_until_date,
            max_traces=max_traces,
            qualification_filter=qualification_filter,
            trace_quality_filter=trace_quality_filter,
            langfuse_tags=langfuse_tags,
            score_threshold=score_threshold,
            max_changes=max_changes,
            pause_before_apply=pause_before_apply,
            enable_ab_test=enable_ab_test,
            run_custom_evaluators=run_custom_evaluators,
            select_criteria_keys=select_criteria_keys,
            request_summary=request_summary,
            verbatim_content=verbatim_content,
            focus_summary=focus_summary,
            unchanged_summary=unchanged_summary,
            target_policy_prompt_names=target_policy_prompt_names,
            requested_change_style=requested_change_style,
            planner_reasoning_summary=llm_output.reasoning_summary,
            must_preserve=unchanged,
            target_section_rationales=explicit_target_section_rationales,
        )

        draft_plan = PromptImprovementDraftPlan(
            request_summary=request_summary,
            verbatim_content=verbatim_content,
            focus_summary=focus_summary,
            unchanged_summary=unchanged_summary,
            target_areas=target_areas,
            reasoning_summary=llm_output.reasoning_summary,
            must_preserve=unchanged,
            target_section_rationales=explicit_target_section_rationales,
            workflow_request=workflow_request,
        )

        assistant_message = llm_output.assistant_message
        if company_context_override:
            assistant_message = (
                f"I can update the company-specific pricing context in the prompt. "
                f"I'll focus on {focus_summary.lower()} and keep {unchanged_summary.lower()}."
            )

        return {
            "status": "ready",
            "assistant_message": assistant_message,
            "state": state,
            "draft_plan": draft_plan.model_dump(mode="json"),
            "suggestion_labels": llm_output.suggestion_labels or None,
        }

    async def _run_llm_planner(
        self,
        *,
        messages: list[dict[str, str]],
        prior_state: dict[str, Any] | None,
        eval_scores: list[dict[str, Any]] | None = None,
        available_policy_prompt_names: Iterable[str] | None,
        editable_section_catalog: list[EditableSectionDescriptor] | None = None,
        temporary_attachments: TemporaryAttachmentBundle | None = None,
    ) -> Optional[PromptImprovementPlannerOutput]:
        client = self._get_client()
        if client is None:
            return None

        history_lines = []
        for message in messages:
            role = message.get("role", "user").upper()
            content = (message.get("content") or "").strip()
            if not content:
                continue
            history_lines.append(f"{role}: {content}")

        prompt = self._build_planner_prompt(
            conversation_history="\n".join(history_lines),
            prior_state=prior_state or {},
            eval_scores=eval_scores,
            available_policy_prompt_names=available_policy_prompt_names,
            editable_section_catalog=editable_section_catalog,
            temporary_attachments=temporary_attachments,
        )
        response_input = self._build_openai_response_input(prompt, temporary_attachments)

        try:
            raw_text = await generate_optimizer_text(
                client,
                model=self.model,
                prompt=prompt,
                response_input=response_input,
                temperature=self.temperature,
                timeout_seconds=self.timeout_seconds,
                reasoning_effort=self.reasoning_effort,
            )
        except Exception as exc:
            logger.warning("Prompt improvement planner LLM call failed: %s", exc)
            return None

        if not raw_text:
            return None

        try:
            return PromptImprovementPlannerOutput.model_validate(self._parse_structured_output(raw_text))
        except Exception as exc:
            logger.warning("Prompt improvement planner could not parse structured output: %s", exc)
            return None

    def _parse_structured_output(self, raw_text: str) -> dict[str, Any]:
        candidates = [raw_text.strip()]

        fenced_match = re.search(r"```(?:json)?\s*(.*?)```", raw_text, flags=re.DOTALL | re.IGNORECASE)
        if fenced_match:
            candidates.insert(0, fenced_match.group(1).strip())

        for candidate in candidates:
            if not candidate:
                continue

            try:
                parsed = json.loads(candidate)
                if isinstance(parsed, dict):
                    return parsed
            except JSONDecodeError:
                pass

            extracted = self._extract_json_object(candidate)
            if isinstance(extracted, dict):
                return extracted

        raise ValueError("No JSON object found in planner output")

    _REQUIRED_OUTPUT_KEYS = frozenset({"status", "assistant_message"})

    def _extract_json_object(self, text: str) -> Optional[dict[str, Any]]:
        best: Optional[dict[str, Any]] = None
        for idx, char in enumerate(text):
            if char != "{":
                continue
            try:
                parsed, _ = self._json_decoder.raw_decode(text[idx:])
            except JSONDecodeError:
                continue
            if not isinstance(parsed, dict):
                continue
            if self._REQUIRED_OUTPUT_KEYS.issubset(parsed):
                return parsed
            if best is None or len(parsed) > len(best):
                best = parsed
        return best

    def _build_planner_prompt(
        self,
        *,
        conversation_history: str,
        prior_state: dict[str, Any],
        eval_scores: list[dict[str, Any]] | None = None,
        available_policy_prompt_names: Iterable[str] | None,
        editable_section_catalog: list[EditableSectionDescriptor] | None = None,
        temporary_attachments: TemporaryAttachmentBundle | None = None,
    ) -> str:
        known_focus_tags = ", ".join(self._known_focus_tags())
        editable_policy_help = self._format_editable_section_catalog(
            editable_section_catalog or [],
            available_policy_prompt_names,
        )
        prompt = f"""You are a prompt improvement planning assistant.

Your job is to have a short back-and-forth conversation until you are confident about what prompt-only change the user wants to make before an optimization workflow runs.

This planner is ONLY for prompt wording/behavior improvements. It is NOT for:
- core runtime behavior
- tool-calling mechanics
- backend or widget behavior
- latency
- evaluation/scoring logic

Never mention internal prompt architecture, policy names, or words like LOCKED/HYBRID/COMPANY.

You should:
- ALWAYS ask at least one clarifying question before marking status=ready, even if the user's first message seems clear. Use this to deepen your understanding of the desired change — e.g., ask about specific scenarios, target audience, tone preferences, or what should stay the same.
- ask one concise clarifying question at a time when needed
- keep the conversation natural and direct
- when the user's request is vague, start with an open-ended coaching-style question such as
  "What would you like to teach Hobbes today?" or "What would you like Hobbes to do better in demos or sales conversations?"
  instead of forcing them to pick from internal prompt areas
- when the user's request is specific, still ask a follow-up to confirm scope — e.g., "Got it — should this apply to all conversations or just [specific scenario]?" or "Anything you want to make sure stays the same while we adjust this?"
- frame the conversation around improving how Hobbes handles demos, buyer conversations, qualification, objections, positioning, and closing
- do not frame the conversation as Hobbes "handling feedback conversations"
- never mark status=ready on your very first response — always clarify first
- only mark status=ready when you understand:
  - what part of the prompt should improve
  - who it should feel tailored for, if relevant
  - what should stay unchanged
- mark status=out_of_scope if the request is about runtime/product behavior rather than prompt wording
- set optimization_intent="targeted_revision" when the user wants a specific prompt change
  drafted even if current scores might already be healthy
- set optimization_intent="score_driven" when the user wants the system to identify and
  fix underperforming areas from evaluation evidence or traces
- classify requested_change_style as one of:
  - "modify_existing": revise wording or structure inside an existing section
  - "add_subsection": add a genuinely new subsection or heading
  - "remove_conflict": remove outdated or conflicting guidance
  - "update_fact": update factual company context such as pricing, limits, FAQs, competitors, integrations
  - "flexible": no strong structural preference yet
- choose target_policy_prompt_names from the editable sections shown below
- include target_section_rationales with the exact editable section(s) you selected, why each one owns the change, and confidence
- use the section purpose, current excerpt, and editability notes to decide which section actually owns the requested change
- prefer the most directly relevant editable section over generic neighboring sections
- if the request can be satisfied by revising an existing section, prefer that over creating a new section
- treat requests to update company-specific prompt facts that live in editable sections as IN scope
- examples of in-scope company-specific prompt facts: pricing tiers, quotas, demo/export limits, plan descriptions, FAQ answers, integration notes, deployment notes
- do NOT label those company-context updates as backend or product changes just because they mention amounts, limits, or plan structures

Allowed focus tags:
- {known_focus_tags}

Editable sections available in this org's current prompt:
{editable_policy_help}

Definitions:
- greeting: opening and first response
- discovery: discovery questions and qualification phrasing
- demo_narration: demo narration and transitions
- objections: objection handling
- closing: closing and CTA wording
- tone: tone and brand voice
- faq_positioning: FAQ, pricing, competitors, integrations, deployment positioning

Return JSON only. No markdown.

Prior planner state:
{json.dumps(prior_state, indent=2, sort_keys=True)}

Conversation history:
{conversation_history}

Temporary attachment context:
{self._format_temporary_attachment_context(temporary_attachments)}

Return a JSON object with:
- status: "clarifying" | "ready" | "out_of_scope"
- assistant_message: what you want to say next to the user
- request_summary: concise plain-English summary of the requested prompt change
- verbatim_content: if the user provided specific exact wording they want used (e.g. a specific opening line, greeting, response text, or script), copy that exact text here verbatim — preserve their wording, punctuation, and formatting exactly as written. If the user did not provide specific verbatim wording, set this to null.
- optimization_intent: "score_driven" | "targeted_revision"
- requested_change_style: "modify_existing" | "add_subsection" | "remove_conflict" | "update_fact" | "flexible"
- focus_tags: list of focus tags from the allowed set
- target_policy_prompt_names: optional list of explicit policy names chosen only from the editable target policies above
- target_section_rationales: optional list of objects with
  - policy_prompt_name
  - section_header
  - reason
  - confidence
- target_audience: optional audience/use-case
- constraints: list of plain-English things that should stay unchanged
- must_preserve: list of specific wording/behavior constraints that must not change during implementation
- out_of_scope_topics: list of plain-English out-of-scope topics if relevant
- reasoning_summary: short explanation of why the selected sections and requested_change_style are the best fit
- confidence: 0 to 1
- suggestion_labels: list of 2-4 short labels (2-4 words each) that are direct answer options to your assistant_message. Always return these when status is "clarifying". When eval scores are provided, derive them from the lowest-scoring areas (e.g. "Booking Conversion", "Discovery Flow", "Objection Handling"). Never use labels longer than 4 words, overly technical names, or vague labels like "Improve Everything" or "Other".

Important:
- If the user is answering a prior clarifying question, preserve the original improvement request rather than replacing it with the latest short answer.
- Temporary attachments are only context for this planner turn. Do not copy raw attachment text into request_summary, verbatim_content, planner state, or workflow config; distill only the prompt-change intent.
- If the user is asking to change runtime/product behavior, be explicit that this planner handles prompt behavior only.
- Only after at least one clarifying exchange, if you are confident, set status to "ready" and briefly summarize what will be improved and what will stay unchanged.
- Never include locked or deprecated policies in target_policy_prompt_names. If unsure, return an empty list there.
- Keep reasoning_summary factual and concise. Do not mention internal chain-of-thought or hidden reasoning.
"""
        if eval_scores:
            score_lines = "\n".join(
                f"- {s['name']}: {s['score']:.1f}/100" for s in eval_scores
            )
            prompt += f"""

Eval rubric scores (latest simulation run):
{score_lines}

Use these scores to inform your response. The lowest-scoring areas are the most actionable improvement targets.
"""
        return prompt

    @staticmethod
    def _format_temporary_attachment_context(
        temporary_attachments: TemporaryAttachmentBundle | None,
    ) -> str:
        if not temporary_attachments or not temporary_attachments.has_context():
            return "- None"

        parts: list[str] = []
        text_context = temporary_attachments.text_context()
        if text_context:
            parts.append(text_context)

        if temporary_attachments.images:
            parts.append(
                f"{len(temporary_attachments.images)} temporary image(s) attached."
            )

        if temporary_attachments.documents:
            parts.append(
                f"{len(temporary_attachments.documents)} temporary PDF document(s) attached."
            )

        return "\n\n".join(parts) if parts else "- None"

    @staticmethod
    def _build_openai_response_input(
        prompt: str,
        temporary_attachments: TemporaryAttachmentBundle | None,
    ) -> Any | None:
        if not temporary_attachments or not (
            temporary_attachments.images or temporary_attachments.documents
        ):
            return None

        content: list[dict[str, Any]] = [
            {"type": "input_text", "text": prompt},
        ]
        for image in temporary_attachments.images:
            content.append({
                "type": "input_image",
                "image_url": f"data:{image.media_type};base64,{image.base64_data}",
            })
        for document in temporary_attachments.documents:
            content.append({
                "type": "input_file",
                "filename": document.filename,
                "file_data": f"data:{document.media_type};base64,{document.base64_data}",
            })

        return [{"role": "user", "content": content}]

    def _get_client(self):
        if self._client is not None:
            return self._client

        self._client = get_optimizer_llm_client()
        if self._client is None:
            logger.warning("OPENAI_API_KEY not set; prompt improvement planner will return errors")
        return self._client

    def _known_focus_tags(self) -> set[str]:
        return {rule["tag"] for rule in self.FOCUS_RULES}

    def _normalize_editable_section_catalog(
        self,
        editable_section_catalog: list[dict[str, Any]] | None,
    ) -> list[EditableSectionDescriptor]:
        valid_policy_names = set(get_editable_section_policy_names())
        normalized: list[EditableSectionDescriptor] = []
        seen: set[str] = set()

        for raw_entry in editable_section_catalog or []:
            try:
                entry = EditableSectionDescriptor.model_validate(raw_entry)
            except Exception:
                continue
            if entry.policy_prompt_name not in valid_policy_names:
                continue
            if entry.policy_prompt_name in seen:
                continue
            seen.add(entry.policy_prompt_name)
            normalized.append(entry)

        return normalized

    def _format_editable_section_catalog(
        self,
        editable_section_catalog: list[EditableSectionDescriptor],
        available_policy_prompt_names: Iterable[str] | None,
    ) -> str:
        if editable_section_catalog:
            lines: list[str] = []
            for entry in editable_section_catalog:
                lines.append(f"- {entry.policy_prompt_name}")
                lines.append(f"  Header: {entry.section_header}")
                if entry.intent:
                    lines.append(f"  Purpose: {entry.intent}")
                if entry.edit_mode:
                    lines.append(f"  Edit mode: {entry.edit_mode}")
                if entry.editable_notes:
                    lines.append(f"  Notes: {entry.editable_notes}")
                if entry.excerpt:
                    lines.append(f"  Current excerpt: {entry.excerpt}")
            return "\n".join(lines)

        editable_policy_names = self._filter_available_policies(
            get_editable_section_policy_names(),
            available_policy_prompt_names,
        )
        return "\n".join(
            f"- {policy.prompt_name}: {policy.locked_intent or 'Editable prompt section'}"
            for policy in get_global_section_policy_model()
            if policy.prompt_name in set(editable_policy_names)
        )

    def _target_policies_for_tags(self, focus_tags: list[str]) -> list[str]:
        target_policies: list[str] = []
        for tag in focus_tags:
            for rule in self.FOCUS_RULES:
                if rule["tag"] == tag:
                    target_policies.extend(rule["target_policies"])
        return list(dict.fromkeys(target_policies))

    def _filter_available_policies(
        self,
        policy_prompt_names: list[str],
        available_policy_prompt_names: Iterable[str] | None,
    ) -> list[str]:
        requested = [
            name for name in dict.fromkeys(policy_prompt_names)
            if name in set(get_editable_section_policy_names())
        ]
        if not available_policy_prompt_names:
            return requested
        available = set(available_policy_prompt_names)
        return [name for name in requested if name in available]

    def _filter_target_section_rationales(
        self,
        rationales: list[TargetSectionRationale],
        available_policy_prompt_names: Iterable[str] | None,
    ) -> list[TargetSectionRationale]:
        allowed = set(self._filter_available_policies(
            [item.policy_prompt_name for item in rationales or []],
            available_policy_prompt_names,
        ))
        filtered: list[TargetSectionRationale] = []
        seen: set[str] = set()
        for item in rationales or []:
            if item.policy_prompt_name not in allowed or item.policy_prompt_name in seen:
                continue
            seen.add(item.policy_prompt_name)
            filtered.append(item)
        return filtered

    def _normalize_semantic_text(self, text: str) -> str:
        chars: list[str] = []
        previous_was_space = True
        for char in (text or "").lower():
            if char.isalnum():
                chars.append(char)
                previous_was_space = False
            else:
                if not previous_was_space:
                    chars.append(" ")
                previous_was_space = True
        return "".join(chars).strip()

    def _semantic_tokens(self, text: str) -> set[str]:
        return {
            token
            for token in self._normalize_semantic_text(text).split()
            if token
        }

    def _contains_phrase(self, normalized_text: str, phrase: str) -> bool:
        normalized_phrase = self._normalize_semantic_text(phrase)
        if not normalized_phrase:
            return False
        padded_text = f" {normalized_text} "
        return f" {normalized_phrase} " in padded_text

    def _contains_any_phrase(self, normalized_text: str, phrases: Iterable[str]) -> bool:
        return any(self._contains_phrase(normalized_text, phrase) for phrase in phrases)

    def _tokenize_for_match(self, text: str) -> set[str]:
        stopwords = {
            "the", "and", "for", "with", "that", "this", "from", "into", "when",
            "what", "where", "how", "our", "your", "their", "agent", "prompt",
            "update", "change", "revise", "make", "set", "current", "section",
            "sections", "specific", "company", "context", "details", "detail",
        }
        tokens = {
            token
            for token in self._semantic_tokens(text)
            if token not in stopwords
            and len(token) >= 3
        }
        return tokens

    def _infer_catalog_policy_matches(
        self,
        text: str,
        editable_section_catalog: list[EditableSectionDescriptor],
    ) -> list[str]:
        request_tokens = self._tokenize_for_match(text)
        if not request_tokens:
            return []

        scored: list[tuple[int, int, str]] = []
        for index, entry in enumerate(editable_section_catalog):
            catalog_text = " ".join(
                part for part in [
                    entry.policy_prompt_name.replace("get_", "").replace("_", " "),
                    entry.section_name or "",
                    entry.section_header or "",
                    entry.intent or "",
                    entry.excerpt or "",
                ] if part
            )
            catalog_tokens = self._tokenize_for_match(catalog_text)
            overlap = request_tokens & catalog_tokens
            if not overlap:
                continue
            score = len(overlap)
            if entry.policy_prompt_name == "company_prompt_body" and any(
                token in request_tokens for token in {"pricing", "plan", "plans", "tier", "tiers", "billing", "quota", "export", "exports", "credit", "credits", "seat", "seats", "faq"}
            ):
                score += 1
            scored.append((score, -index, entry.policy_prompt_name))

        scored.sort(reverse=True)
        return list(dict.fromkeys(policy_name for _, _, policy_name in scored[:3]))

    def _is_company_context_prompt_update_request(
        self,
        text: str,
        target_policy_prompt_names: list[str],
    ) -> bool:
        if not target_policy_prompt_names:
            return False

        normalized_text = self._normalize_semantic_text(text)
        ignored_policy_tokens = {
            "get",
            "company",
            "context",
            "instructions",
            "instruction",
            "framework",
            "policy",
            "prompt",
            "response",
            "responses",
        }
        policy_tokens = {
            token
            for policy_name in target_policy_prompt_names
            for token in self._semantic_tokens(policy_name)
            if len(token) > 3 and token not in ignored_policy_tokens
        }
        text_tokens = self._semantic_tokens(text)
        has_update_intent = self._contains_any_phrase(normalized_text, self.UPDATE_VERBS)
        has_company_fact_reference = self._contains_any_phrase(normalized_text, self.COMPANY_CONTEXT_HINTS)
        has_policy_overlap = bool(policy_tokens & text_tokens)

        return has_update_intent and (has_company_fact_reference or has_policy_overlap)

    def _target_areas_for_policies(
        self,
        policy_prompt_names: list[str],
        editable_section_catalog: list[EditableSectionDescriptor],
    ) -> list[str]:
        catalog_by_policy = {
            entry.policy_prompt_name: entry
            for entry in editable_section_catalog
        }
        areas: list[str] = []
        for policy_name in policy_prompt_names:
            entry = catalog_by_policy.get(policy_name)
            if entry:
                raw_label = entry.section_name or entry.section_header
            else:
                raw_label = policy_name.replace("get_", "").replace("_", " ")
            cleaned = (raw_label or "").replace("_", " ").lstrip("# -.\t0123456789").strip()
            if cleaned:
                areas.append(cleaned.lower())
        return list(dict.fromkeys(areas))

    def _label_for_focus_tag(self, focus_tag: str) -> str:
        for rule in self.FOCUS_RULES:
            if rule["tag"] == focus_tag:
                return rule["label"]
        return focus_tag.replace("_", " ")

    def _build_focus_summary(self, focus_tags: list[str], target_audience: str | None) -> str:
        areas = ", ".join(self._label_for_focus_tag(tag) for tag in focus_tags)
        if not areas:
            return ""
        if target_audience:
            return f"{areas} for {target_audience}"
        return areas

    def _build_unchanged_summary(self, unchanged_areas: list[str]) -> str:
        cleaned = [area.strip().rstrip(".") for area in unchanged_areas if area]
        if not cleaned:
            cleaned = list(self.DEFAULT_UNCHANGED_AREAS)
        if len(cleaned) == 1:
            return cleaned[0]
        if len(cleaned) == 2:
            return f"{cleaned[0]} and {cleaned[1]}"
        return f"{', '.join(cleaned[:-1])}, and {cleaned[-1]}"

    def _build_workflow_request_model(
        self,
        *,
        optimization_intent: Literal["score_driven", "targeted_revision"],
        mode: str,
        dataset_names: list[str] | None,
        auto_discover_datasets: bool,
        override_since_date: str | None,
        override_until_date: str | None,
        max_traces: int,
        qualification_filter: bool,
        trace_quality_filter: list[str] | None,
        langfuse_tags: list[str] | None,
        score_threshold: float,
        max_changes: int,
        pause_before_apply: bool,
        enable_ab_test: bool,
        run_custom_evaluators: bool,
        select_criteria_keys: list[str] | None,
        request_summary: str,
        verbatim_content: str | None,
        focus_summary: str,
        unchanged_summary: str,
        target_policy_prompt_names: list[str],
        requested_change_style: str,
        planner_reasoning_summary: str | None,
        must_preserve: list[str],
        target_section_rationales: list[TargetSectionRationale],
    ) -> OptimizationWorkflowRequest:
        return OptimizationWorkflowRequest(
            optimization_intent=optimization_intent,
            mode=mode,
            dataset_names=dataset_names or None,
            auto_discover_datasets=(
                bool(auto_discover_datasets)
                if mode == "batch_simulation" and not dataset_names
                else False
            ),
            override_since_date=override_since_date,
            override_until_date=override_until_date,
            max_traces=max_traces,
            qualification_filter=qualification_filter,
            trace_quality_filter=trace_quality_filter,
            langfuse_tags=langfuse_tags,
            score_threshold=score_threshold,
            max_changes=max_changes,
            pause_before_apply=pause_before_apply,
            enable_ab_test=enable_ab_test,
            run_custom_evaluators=run_custom_evaluators,
            select_criteria_keys=select_criteria_keys,
            improvement_request=request_summary,
            verbatim_content=verbatim_content,
            improvement_focus_summary=focus_summary,
            unchanged_areas_summary=unchanged_summary,
            target_policy_prompt_names=target_policy_prompt_names,
            requested_change_style=requested_change_style,
            planner_reasoning_summary=planner_reasoning_summary,
            must_preserve=must_preserve or None,
            target_section_rationales=target_section_rationales or None,
        )

    def _normalize_requested_change_style(
        self,
        value: str | None,
        *,
        request_summary: str | None,
        combined_user_text: str,
        previous_value: str | None,
    ) -> Literal["modify_existing", "add_subsection", "remove_conflict", "update_fact", "flexible"]:
        allowed = {
            "modify_existing",
            "add_subsection",
            "remove_conflict",
            "update_fact",
            "flexible",
        }
        if value in allowed:
            return value
        if previous_value in allowed:
            return previous_value
        return "flexible"


