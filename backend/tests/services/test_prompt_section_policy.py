from services.prompt_section_policy import (
    SECTION_COMPANY,
    SECTION_HYBRID,
    SECTION_LOCKED,
    get_company_section_field_map,
    get_editable_section_policy_names,
    get_global_section_policy_model,
    get_langfuse_section_names,
    get_section_policy,
    is_editable_section_policy,
)


def test_section_policy_names_are_unique():
    model = get_global_section_policy_model()
    names = [section.prompt_name for section in model]
    assert len(names) == len(set(names))


def test_langfuse_section_names_match_global_blocks():
    assert get_langfuse_section_names() == [
        "get_hobbes_proprietary_section",
        "get_tools_action_policy_section",
    ]


def test_global_policy_has_expected_block_classification():
    model = {section.prompt_name: section for section in get_global_section_policy_model()}

    assert model["get_hobbes_proprietary_section"].section_type == SECTION_LOCKED
    assert model["company_prompt_body"].section_type == SECTION_COMPANY
    assert model["company_prompt_body"].company_field == "company_prompt_body"
    assert model["get_tools_action_policy_section"].section_type == SECTION_HYBRID
    assert model["get_tools_action_policy_section"].company_field == "tools_policy_prompt"


def test_company_section_field_map_matches_block_storage():
    assert get_company_section_field_map(include_hybrid=True) == {
        "company_prompt_body": "company_prompt_body",
        "tools_policy_prompt": "get_tools_action_policy_section",
    }
    assert get_company_section_field_map(include_hybrid=False) == {
        "company_prompt_body": "company_prompt_body",
    }


def test_editable_policy_names_exclude_locked_sections():
    editable = set(get_editable_section_policy_names())

    assert editable == {"company_prompt_body", "get_tools_action_policy_section"}
    assert "get_hobbes_proprietary_section" not in editable


def test_section_policy_lookup_and_editability_helpers():
    company_policy = get_section_policy("company_prompt_body")
    assert company_policy is not None
    assert company_policy.section_type == SECTION_COMPANY

    assert is_editable_section_policy("company_prompt_body") is True
    assert is_editable_section_policy("get_tools_action_policy_section") is True
    assert is_editable_section_policy("get_hobbes_proprietary_section") is False
    assert is_editable_section_policy("missing-policy") is False
