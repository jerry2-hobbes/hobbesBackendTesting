from scripts.synthesize_hobbes_proprietary_section import (
    DEFAULT_CURATED_SOURCE_PROMPTS,
    DEFAULT_EXCLUDED_SOURCE_PROMPTS,
    _normalize_proposed_prompt,
    _selected_policy_sections,
)


def test_selected_policy_sections_curated_is_hobbes_minimal():
    sections = _selected_policy_sections("curated", set(DEFAULT_EXCLUDED_SOURCE_PROMPTS))
    names = {section.prompt_name for section in sections}

    assert names == set(DEFAULT_CURATED_SOURCE_PROMPTS)
    assert "get_structured_conversation_flow" not in names
    assert "get_objection_handling_framework" not in names
    assert "get_tool_usage_instructions" not in names


def test_selected_policy_sections_all_excludes_prompt_managed_overrides():
    sections = _selected_policy_sections("all", set(DEFAULT_EXCLUDED_SOURCE_PROMPTS))
    names = {section.prompt_name for section in sections}

    assert "get_voice_conversation_rules" in names
    assert "get_base_instruction" in names
    assert "get_custom_instructions" not in names


def test_selected_policy_sections_locked_only_filters_non_locked():
    sections = _selected_policy_sections("locked_only", set(DEFAULT_EXCLUDED_SOURCE_PROMPTS))
    names = {section.prompt_name for section in sections}

    assert "get_voice_conversation_rules" in names
    assert "get_transition_phrases" in names
    assert "get_base_instruction" not in names
    assert "get_booking_instructions" not in names


def test_normalize_proposed_prompt_adds_required_heading():
    normalized = _normalize_proposed_prompt("## Voice Rules\n\nKeep responses concise.")

    assert normalized.startswith("# HOBBES PROPRIETARY SECTION")
    assert "## Voice Rules" in normalized


def test_normalize_proposed_prompt_collapses_spacing():
    normalized = _normalize_proposed_prompt(
        "# HOBBES PROPRIETARY SECTION\n\n\n## Voice Rules  \n\n\nKeep responses concise.  "
    )

    assert normalized == "# HOBBES PROPRIETARY SECTION\n\n## Voice Rules\n\nKeep responses concise."
