import pytest

from evals.optimization_workflow_contracts import TargetSectionRationale
from evals.prompt_improvement_planner import (
    PromptImprovementPlanner,
    PromptImprovementPlannerOutput,
)


def _editable_catalog(*policy_names: str):
    catalog = []
    for policy_name in policy_names:
        section_label = policy_name.replace("get_", "").replace("_", " ").upper()
        catalog.append(
            {
                "policy_prompt_name": policy_name,
                "section_header": f"## {section_label}",
                "section_name": section_label,
                "section_type": "COMPANY",
                "edit_mode": "full_section",
                "editable_notes": "Editable within section bounds.",
                "intent": f"Handle {section_label.lower()} changes.",
                "excerpt": f"Current {section_label.lower()} guidance.",
            }
        )
    return catalog


def test_planner_uses_fast_defaults(monkeypatch):
    monkeypatch.delenv("PROMPT_IMPROVEMENT_PLANNER_MODEL", raising=False)
    monkeypatch.delenv("PROMPT_IMPROVEMENT_PLANNER_TIMEOUT_SECONDS", raising=False)
    monkeypatch.delenv("PROMPT_IMPROVEMENT_PLANNER_REASONING_EFFORT", raising=False)

    planner = PromptImprovementPlanner()

    assert planner.model == "gpt-5.4-mini"
    assert planner.timeout_seconds == 20.0
    assert planner.reasoning_effort == "low"


@pytest.mark.asyncio
async def test_planner_returns_error_when_llm_is_unavailable(monkeypatch):
    planner = PromptImprovementPlanner()

    async def _no_llm(**_kwargs):
        return None

    monkeypatch.setattr(planner, "_run_llm_planner", _no_llm)

    result = await planner.plan(
        messages=[{"role": "user", "content": "Make it better"}],
        available_policy_prompt_names=[
            "company_prompt_body",
            "get_tools_action_policy_section",
        ],
    )

    assert result["status"] == "error"
    assert "unavailable" in result["assistant_message"].lower()
    assert result["draft_plan"] is None


@pytest.mark.asyncio
async def test_planner_respects_explicit_optimization_intent_override(monkeypatch):
    planner = PromptImprovementPlanner()

    async def _fake_llm(**_kwargs):
        return PromptImprovementPlannerOutput(
            status="ready",
            assistant_message="I can draft that.",
            request_summary="Rewrite the opening greeting for outbound buyers",
            optimization_intent="targeted_revision",
            focus_tags=["greeting"],
            target_policy_prompt_names=["company_prompt_body"],
            constraints=["Keep tool behavior unchanged"],
            confidence=0.9,
        )

    monkeypatch.setattr(planner, "_run_llm_planner", _fake_llm)

    result = await planner.plan(
        messages=[
            {
                "role": "user",
                "content": "Rewrite the opening greeting for outbound buyers",
            }
        ],
        optimization_intent="score_driven",
        available_policy_prompt_names=[
            "company_prompt_body",
            "get_tools_action_policy_section",
        ],
    )

    assert result["status"] == "ready"
    workflow_request = result["draft_plan"]["workflow_request"]
    assert workflow_request["optimization_intent"] == "score_driven"


@pytest.mark.asyncio
async def test_planner_handles_one_shot_available_policy_iterables(monkeypatch):
    planner = PromptImprovementPlanner()

    async def _fake_llm(**_kwargs):
        return PromptImprovementPlannerOutput(
            status="ready",
            assistant_message="Ready to draft the run.",
            request_summary="Improve objection handling for enterprise buyers",
            focus_tags=["objections"],
            target_policy_prompt_names=["company_prompt_body"],
            confidence=0.9,
        )

    monkeypatch.setattr(planner, "_run_llm_planner", _fake_llm)

    result = await planner.plan(
        messages=[{"role": "user", "content": "Make objection handling stronger for enterprise buyers"}],
        available_policy_prompt_names=(
            policy_name
            for policy_name in ["company_prompt_body", "get_tools_action_policy_section"]
        ),
    )

    workflow_request = result["draft_plan"]["workflow_request"]
    assert workflow_request["target_policy_prompt_names"] == ["company_prompt_body"]


def test_company_context_override_requires_company_fact_signal():
    planner = PromptImprovementPlanner()

    assert planner._is_company_context_prompt_update_request(
        "update pricing tiers to mention annual billing",
        ["company_prompt_body"],
    ) is True
    assert planner._is_company_context_prompt_update_request(
        "change the widget runtime behavior",
        ["company_prompt_body"],
    ) is False


@pytest.mark.asyncio
async def test_planner_uses_llm_conversational_output(monkeypatch):
    planner = PromptImprovementPlanner()

    async def _fake_llm(**_kwargs):
        return PromptImprovementPlannerOutput(
            status="ready",
            assistant_message=(
                "I’ve got enough to draft this run. I’ll focus on greeting and discovery phrasing "
                "for outbound buyers and keep tool behavior unchanged."
            ),
            request_summary="Make the greeting and discovery flow more tailored to outbound buyers",
            focus_tags=["greeting", "discovery"],
            target_policy_prompt_names=[
                "company_prompt_body",
                "get_hobbes_proprietary_section",
            ],
            target_section_rationales=[
                TargetSectionRationale(
                    policy_prompt_name="company_prompt_body",
                    section_header="## COMPANY PROMPT BODY",
                    reason="The request is about buyer-facing greeting and discovery wording.",
                    confidence=0.93,
                )
            ],
            target_audience="outbound buyers",
            constraints=["Keep core tool behavior unchanged"],
            must_preserve=["Keep core tool behavior unchanged"],
            reasoning_summary="The request is a wording revision inside the main company prompt section.",
            confidence=0.92,
        )

    monkeypatch.setattr(planner, "_run_llm_planner", _fake_llm)

    result = await planner.plan(
        messages=[
            {"role": "user", "content": "Make the opening and first few discovery questions feel more outbound-specific"}
        ],
        available_policy_prompt_names=[
            "company_prompt_body",
            "get_hobbes_proprietary_section",
            "get_tools_action_policy_section",
        ],
        dataset_names=["outbound_demo_links"],
        auto_discover_datasets=False,
    )

    assert result["status"] == "ready"
    assert result["draft_plan"] is not None
    workflow_request = result["draft_plan"]["workflow_request"]
    assert workflow_request["improvement_request"] == (
        "Make the greeting and discovery flow more tailored to outbound buyers"
    )
    assert workflow_request["target_policy_prompt_names"] == ["company_prompt_body"]
    assert workflow_request["planner_reasoning_summary"] == (
        "The request is a wording revision inside the main company prompt section."
    )
    assert workflow_request["must_preserve"] == ["Keep core tool behavior unchanged"]
    assert workflow_request["target_section_rationales"] == [
        {
            "policy_prompt_name": "company_prompt_body",
            "section_header": "## COMPANY PROMPT BODY",
            "reason": "The request is about buyer-facing greeting and discovery wording.",
            "confidence": 0.93,
        }
    ]
    assert result["state"]["planner_mode"] == "llm"
    assert result["state"]["target_policy_source"] == "target_section_rationales"
    assert workflow_request["unchanged_areas_summary"] == "Keep core tool behavior unchanged"


@pytest.mark.asyncio
async def test_planner_llm_preserves_original_request_across_short_follow_up_answers(monkeypatch):
    planner = PromptImprovementPlanner()
    outputs = iter(
        [
            PromptImprovementPlannerOutput(
                status="clarifying",
                assistant_message="Who should this feel tailored for?",
                request_summary="Make the greeting more direct",
                focus_tags=["greeting"],
                confidence=0.72,
            ),
            PromptImprovementPlannerOutput(
                status="ready",
                assistant_message="I can draft that run.",
                request_summary=None,
                focus_tags=[],
                target_policy_prompt_names=[],
                target_audience="outbound buyers",
                constraints=["Keep tool behavior unchanged"],
                confidence=0.9,
            ),
        ]
    )

    async def _fake_llm(**_kwargs):
        return next(outputs)

    monkeypatch.setattr(planner, "_run_llm_planner", _fake_llm)

    first = await planner.plan(
        messages=[{"role": "user", "content": "Make the greeting more direct"}],
        available_policy_prompt_names=[
            "company_prompt_body",
            "get_tools_action_policy_section",
        ],
    )

    assert first["status"] == "clarifying"
    assert first["state"]["request_summary"] == "Make the greeting more direct"
    assert "greeting" in first["state"]["focus_tags"]

    second = await planner.plan(
        messages=[
            {"role": "user", "content": "Make the greeting more direct"},
            {"role": "assistant", "content": first["assistant_message"]},
            {"role": "user", "content": "For outbound buyers, but keep tool behavior unchanged"},
        ],
        prior_state=first["state"],
        available_policy_prompt_names=[
            "company_prompt_body",
            "get_tools_action_policy_section",
        ],
    )

    assert second["status"] == "ready"
    workflow_request = second["draft_plan"]["workflow_request"]
    assert workflow_request["improvement_request"] == "Make the greeting more direct"
    assert "opening and first response" in workflow_request["improvement_focus_summary"]
    assert workflow_request["improvement_focus_summary"].endswith("for outbound buyers")
    assert workflow_request["target_policy_prompt_names"] == ["company_prompt_body"]
    assert workflow_request["unchanged_areas_summary"] == "Keep tool behavior unchanged"
    assert second["state"]["request_summary"] == "Make the greeting more direct"
    assert second["state"]["target_audience"] == "outbound buyers"


@pytest.mark.asyncio
async def test_planner_falls_back_to_focus_targets_when_llm_returns_no_explicit_targets(monkeypatch):
    planner = PromptImprovementPlanner()

    async def _fake_llm(**_kwargs):
        return PromptImprovementPlannerOutput(
            status="ready",
            assistant_message="I’ll tighten the greeting while keeping tool behavior unchanged.",
            request_summary="Make the greeting more direct",
            focus_tags=["greeting"],
            constraints=["Keep tool behavior unchanged"],
            confidence=0.9,
        )

    monkeypatch.setattr(planner, "_run_llm_planner", _fake_llm)

    result = await planner.plan(
        messages=[{"role": "user", "content": "Make the greeting more direct"}],
        available_policy_prompt_names=[
            "company_prompt_body",
            "get_tools_action_policy_section",
        ],
    )

    assert result["status"] == "ready"
    workflow_request = result["draft_plan"]["workflow_request"]
    assert workflow_request["target_policy_prompt_names"] == ["company_prompt_body"]
    assert result["state"]["target_policy_source"] == "focus_tags"


@pytest.mark.asyncio
async def test_planner_ignores_explicit_targets_missing_from_prompt(monkeypatch):
    planner = PromptImprovementPlanner()

    async def _fake_llm(**_kwargs):
        return PromptImprovementPlannerOutput(
            status="ready",
            assistant_message="I’ll tighten the greeting while keeping tool behavior unchanged.",
            request_summary="Make the greeting more direct",
            focus_tags=["greeting"],
            target_policy_prompt_names=["company_prompt_body"],
            constraints=["Keep tool behavior unchanged"],
            confidence=0.9,
        )

    monkeypatch.setattr(planner, "_run_llm_planner", _fake_llm)

    result = await planner.plan(
        messages=[{"role": "user", "content": "Make the greeting more direct"}],
        available_policy_prompt_names=[
            "company_prompt_body",
            "get_tools_action_policy_section",
        ],
    )

    assert result["status"] == "ready"
    workflow_request = result["draft_plan"]["workflow_request"]
    assert workflow_request["target_policy_prompt_names"] == ["company_prompt_body"]
    assert result["state"]["target_policy_source"] == "focus_tags"


@pytest.mark.asyncio
async def test_planner_llm_targets_company_prompt_for_pricing_limit_requests(monkeypatch):
    """When the LLM correctly identifies company_prompt_body as the target for
    pricing/FAQ updates, the planner uses it directly."""
    planner = PromptImprovementPlanner()

    async def _fake_llm(**_kwargs):
        return PromptImprovementPlannerOutput(
            status="ready",
            assistant_message="I can draft that change.",
            request_summary="Update the FAQ for the new Pro+ export limit",
            focus_tags=[],
            target_policy_prompt_names=["company_prompt_body"],
            constraints=["Keep tool behavior unchanged"],
            confidence=0.9,
        )

    monkeypatch.setattr(planner, "_run_llm_planner", _fake_llm)

    result = await planner.plan(
        messages=[
            {
                "role": "user",
                "content": (
                    "Update the FAQ to reflect the new 5,000 export limit on the Pro+ plan, "
                    "but keep tool behavior unchanged"
                ),
            }
        ],
        available_policy_prompt_names=[
            "company_prompt_body",
        ],
    )

    assert result["status"] == "ready"
    workflow_request = result["draft_plan"]["workflow_request"]
    assert workflow_request["target_policy_prompt_names"] == ["company_prompt_body"]


@pytest.mark.asyncio
async def test_planner_uses_section_catalog_when_llm_returns_explicit_policy_targets(monkeypatch):
    planner = PromptImprovementPlanner()

    async def _fake_llm(**_kwargs):
        return PromptImprovementPlannerOutput(
            status="ready",
            assistant_message="I can draft that update.",
            request_summary="Update the pricing wording for the Pro+ export limit",
            focus_tags=[],
            target_policy_prompt_names=["company_prompt_body"],
            constraints=["Keep tool behavior unchanged"],
            confidence=0.9,
        )

    monkeypatch.setattr(planner, "_run_llm_planner", _fake_llm)

    result = await planner.plan(
        messages=[
            {
                "role": "user",
                "content": "Update the pricing wording for the Pro+ export limit",
            }
        ],
        available_policy_prompt_names=["company_prompt_body"],
        editable_section_catalog=_editable_catalog("company_prompt_body"),
    )

    assert result["status"] == "ready"
    assert result["draft_plan"] is not None
    assert result["draft_plan"]["target_areas"] == ["company prompt body"]
    assert result["draft_plan"]["focus_summary"] == "company prompt body"


@pytest.mark.asyncio
async def test_planner_overrides_out_of_scope_for_company_pricing_context_updates(monkeypatch):
    planner = PromptImprovementPlanner()

    async def _fake_llm(**_kwargs):
        return PromptImprovementPlannerOutput(
            status="out_of_scope",
            assistant_message=(
                "This one is outside what I can help with here. Updating actual pricing tiers "
                "or demo limits is a backend change."
            ),
            request_summary="Update Growth to 2k demos/month and Enterprise to custom pricing",
            focus_tags=[],
            target_policy_prompt_names=[],
            confidence=0.8,
        )

    monkeypatch.setattr(planner, "_run_llm_planner", _fake_llm)

    result = await planner.plan(
        messages=[
            {
                "role": "user",
                "content": "Update Growth to 2k demos/month and Enterprise to custom pricing",
            }
        ],
        available_policy_prompt_names=["company_prompt_body"],
        editable_section_catalog=_editable_catalog("company_prompt_body"),
    )

    assert result["status"] == "ready"
    workflow_request = result["draft_plan"]["workflow_request"]
    assert workflow_request["target_policy_prompt_names"] == ["company_prompt_body"]
    assert "pricing context" in result["assistant_message"].lower()


@pytest.mark.asyncio
async def test_planner_overrides_out_of_scope_for_other_editable_company_sections(monkeypatch):
    planner = PromptImprovementPlanner()

    async def _fake_llm(**_kwargs):
        return PromptImprovementPlannerOutput(
            status="out_of_scope",
            assistant_message="This sounds like a product change.",
            request_summary="Update the integrations section to mention HubSpot and Salesforce",
            focus_tags=[],
            target_policy_prompt_names=[],
            confidence=0.8,
        )

    monkeypatch.setattr(planner, "_run_llm_planner", _fake_llm)

    result = await planner.plan(
        messages=[
            {
                "role": "user",
                "content": "Update the integrations section to mention HubSpot and Salesforce",
            }
        ],
        available_policy_prompt_names=["company_prompt_body"],
        editable_section_catalog=[
            {
                "policy_prompt_name": "company_prompt_body",
                "section_header": "## INTEGRATIONS AND DEPLOYMENT",
                "section_name": "INTEGRATIONS AND DEPLOYMENT",
                "section_type": "COMPANY",
                "edit_mode": "full_section",
                "editable_notes": "Editable within section bounds.",
                "intent": "Capture integration and deployment facts the agent can cite confidently.",
                "excerpt": "Current integrations include Slack and Zapier.",
            },
            {
                "policy_prompt_name": "company_prompt_body",
                "section_header": "## FAQ",
                "section_name": "FAQ",
                "section_type": "COMPANY",
                "edit_mode": "full_section",
                "editable_notes": "Editable within section bounds.",
                "intent": "Answer common buyer questions with company-accurate details and boundaries.",
                "excerpt": "Current FAQ covers onboarding and pricing.",
            },
        ],
    )

    assert result["status"] == "ready"
    workflow_request = result["draft_plan"]["workflow_request"]
    assert workflow_request["target_policy_prompt_names"] == ["company_prompt_body"]


def test_planner_parses_fenced_json_response():
    planner = PromptImprovementPlanner()

    parsed = planner._parse_structured_output(
        """```json
        {
          "status": "ready",
          "assistant_message": "I have enough to draft this run.",
          "request_summary": "Make the greeting warmer",
          "optimization_intent": "targeted_revision",
          "focus_tags": ["greeting"],
          "constraints": ["Keep tool behavior unchanged"],
          "confidence": 0.9
        }
        ```"""
    )

    assert parsed["status"] == "ready"
    assert parsed["focus_tags"] == ["greeting"]


def test_planner_parses_prose_wrapped_json_response():
    planner = PromptImprovementPlanner()

    parsed = planner._parse_structured_output(
        """Here is the planner output:
        {
          "status": "clarifying",
          "assistant_message": "Who should this feel tailored for?",
          "request_summary": "Improve greeting personalization",
          "optimization_intent": "targeted_revision",
          "focus_tags": ["greeting"],
          "constraints": [],
          "confidence": 0.72
        }
        """
    )

    assert parsed["status"] == "clarifying"
    assert parsed["assistant_message"] == "Who should this feel tailored for?"


def test_extract_json_object_prefers_object_with_required_keys():
    """When the outer JSON is truncated, prefer the object containing status + assistant_message."""
    planner = PromptImprovementPlanner()

    text = (
        '{"status": "ready", "assistant_message": "Done.", '
        '"target_section_rationales": [{"policy_prompt_name": "company_prompt_body", '
        '"section_header": "## FAQ", "reason": "FAQ owns this.", "confidence": 0.93}], '
        '"confidence": 0.93}'
    )
    result = planner._extract_json_object(text)
    assert result is not None
    assert result["status"] == "ready"
    assert result["assistant_message"] == "Done."


def test_extract_json_object_falls_back_to_largest_when_truncated():
    """If outer JSON is truncated so required keys are missing, return the largest parsed dict."""
    planner = PromptImprovementPlanner()

    # Simulate truncated outer object where only a nested rationale parses fully
    truncated = (
        '{"status": "ready", "assistant_message": "Done.", '
        '"target_section_rationales": [{"policy_prompt_name": "company_prompt_body", '
        '"confidence": 0.93}], "confidence": 0.93'
        # note: missing closing brace — outer object is truncated
    )
    result = planner._extract_json_object(truncated)
    # Should still get the nested object as fallback (largest valid dict)
    assert result is not None
    assert "policy_prompt_name" in result or "status" in result
