from voice_pipeline.services.sales_agent.prompt_block_migration import (
    _build_llm_assist_prompt,
    _normalize_company_prompt_body,
    _normalize_tools_policy_prompt,
    build_prompt_block_migration_metadata,
)


def test_normalize_company_prompt_body_strips_wrapper_heading() -> None:
    text = """
# COMPANY CONTEXT AND COACHING SECTION

## DISCOVERY FRAMEWORK

Ask about current process first.
"""

    normalized = _normalize_company_prompt_body(text)

    assert normalized == "## DISCOVERY FRAMEWORK\n\nAsk about current process first."


def test_normalize_tools_policy_prompt_strips_wrapper_heading_and_empty_markers() -> None:
    wrapped = """
# TOOLS AND ACTION POLICY

Prefer docs before scheduling.
"""
    assert _normalize_tools_policy_prompt(wrapped) == "Prefer docs before scheduling."
    assert _normalize_tools_policy_prompt("None") == ""
    assert _normalize_tools_policy_prompt("no org-specific tool preferences") == ""


def test_build_prompt_block_migration_metadata_records_llm_assist_fields() -> None:
    metadata = build_prompt_block_migration_metadata(
        source_prompt_name="demo_agent_full_example",
        source_prompt_version=12,
        source_label="production",
        source_kind="org_snapshot",
        company_prompt_body="## DISCOVERY\n\nTailor to PLG motion.",
        tools_policy_prompt="Prefer docs before booking.",
        validation_passed=False,
        llm_assist_used=True,
        llm_model="gemini-3.1-pro-preview",
        llm_synthesis_summary="Collapsed legacy global sections into org-specific company guidance.",
        llm_review_notes=["Review scheduling tone."],
    )

    assert metadata["llm_assist_used"] is True
    assert metadata["llm_model"] == "gemini-3.1-pro-preview"
    assert metadata["llm_synthesis_summary"].startswith("Collapsed legacy global sections")
    assert metadata["llm_review_notes"] == ["Review scheduling tone."]


def test_llm_assist_prompt_preserves_org_specific_slide_preferences() -> None:
    prompt = _build_llm_assist_prompt(
        base_prompt="legacy",
        deterministic_company_prompt_body="company",
        deterministic_tools_policy_prompt="tools",
        hobbes_proprietary_section="hobbes",
        canonical_tools_policy_section="global tools",
        include_video_tools=True,
        include_slides=True,
        include_documentation=True,
    )

    assert "org-specific presentation preferences" in prompt
    assert "questions should go to slides before video or docs" in prompt


def test_llm_assist_prompt_encodes_preferred_company_section_order() -> None:
    prompt = _build_llm_assist_prompt(
        base_prompt="legacy",
        deterministic_company_prompt_body="company",
        deterministic_tools_policy_prompt="tools",
        hobbes_proprietary_section="hobbes",
        canonical_tools_policy_section="global tools",
        include_video_tools=True,
        include_slides=True,
        include_documentation=True,
    )

    assert "Prefer this rough section order" in prompt
    assert "Keep the opening near the top of the company block." in prompt
    assert "Keep fallback or escalation guidance near the end" in prompt


def test_llm_assist_prompt_includes_capability_constraints() -> None:
    prompt = _build_llm_assist_prompt(
        base_prompt="legacy",
        deterministic_company_prompt_body="company",
        deterministic_tools_policy_prompt="tools",
        hobbes_proprietary_section="hobbes",
        canonical_tools_policy_section="global tools",
        include_video_tools=True,
        include_slides=False,
        include_documentation=True,
    )

    assert "Slide/presentation tools enabled: no" in prompt
    assert "If slides are disabled, remove slide-first" in prompt
    assert "Never preserve or introduce tool preferences for a capability that is disabled." in prompt
