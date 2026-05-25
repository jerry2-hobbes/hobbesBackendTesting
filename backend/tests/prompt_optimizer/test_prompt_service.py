from prompt_optimizer.services.prompt_service import PromptService


def test_parse_sections_handles_block_headers_and_subsections():
    prompt_text = """System preamble line.

# HOBBES PROPRIETARY SECTION

## VOICE INTERACTION MECHANICS
Keep responses brief.

# COMPANY CONTEXT AND COACHING SECTION

## DISCOVERY FRAMEWORK
Ask role-specific questions.

### ENTERPRISE BUYERS
Prioritize rollout complexity.

# TOOLS AND ACTION POLICY

## TOOL CONTRACT
Call tools before describing content.

## ORGANIZATION TOOL PREFERENCES
Prefer slides for implementation questions.
"""
    service = PromptService()
    sections = service.parse_sections(prompt_text)
    section_names = [section.name for section in sections]

    assert section_names[0] == "PREAMBLE"
    assert "HOBBES_PROPRIETARY_SECTION" in section_names
    assert "VOICE_INTERACTION_MECHANICS" in section_names
    assert "COMPANY_CONTEXT_AND_COACHING_SECTION" in section_names
    assert "DISCOVERY_FRAMEWORK" in section_names
    assert "ENTERPRISE_BUYERS" in section_names
    assert "TOOLS_AND_ACTION_POLICY" in section_names
    assert "TOOL_CONTRACT" in section_names
    assert "ORGANIZATION_TOOL_PREFERENCES" in section_names


def test_parse_sections_ignores_markdown_headers_inside_code_blocks():
    prompt_text = """# COMPANY CONTEXT AND COACHING SECTION
Visible content.

```md
# TOOLS AND ACTION POLICY
This should not be parsed.
```

# TOOLS AND ACTION POLICY
More visible content.
"""
    service = PromptService()
    sections = service.parse_sections(prompt_text)
    section_names = [section.name for section in sections]

    assert section_names == ["COMPANY_CONTEXT_AND_COACHING_SECTION", "TOOLS_AND_ACTION_POLICY"]


def test_parse_sections_legacy_non_markdown_fallback():
    prompt_text = """VOICE CONVERSATION RULES
Keep replies short.
DISCOVERY
Ask one question before demo.
"""
    service = PromptService()
    sections = service.parse_sections(prompt_text)
    section_names = [section.name for section in sections]

    assert section_names == ["VOICE_CONVERSATION_RULES", "DISCOVERY"]


def test_find_section_by_name_supports_prefix_matching():
    prompt_text = """## Sales Discovery Quality
Ask role-specific questions.
"""
    service = PromptService()
    sections = service.parse_sections(prompt_text)

    section = service.find_section_by_name(sections, "sales_discovery")
    assert section is not None
    assert section.name == "SALES_DISCOVERY_QUALITY"


def test_parse_sections_marks_hobbes_block_locked():
    prompt_text = """# HOBBES PROPRIETARY SECTION

## VOICE INTERACTION MECHANICS
Keep responses brief.
"""
    service = PromptService()
    sections = service.parse_sections(prompt_text)

    hobbes = next(section for section in sections if section.name == "HOBBES_PROPRIETARY_SECTION")
    mechanics = next(section for section in sections if section.name == "VOICE_INTERACTION_MECHANICS")

    assert hobbes.policy_prompt_name == "get_hobbes_proprietary_section"
    assert hobbes.section_type == "LOCKED"
    assert hobbes.edit_mode == "none"

    assert mechanics.policy_prompt_name == "get_hobbes_proprietary_section"
    assert mechanics.section_type == "LOCKED"
    assert mechanics.policy_anchor_name == "HOBBES_PROPRIETARY_SECTION"


def test_parse_sections_marks_scope_boundaries_locked():
    prompt_text = """## SCOPE BOUNDARIES
Stay in demo scope.

# HOBBES PROPRIETARY SECTION

## VOICE INTERACTION MECHANICS
Keep responses brief.
"""
    service = PromptService()
    sections = service.parse_sections(prompt_text)

    scope = next(section for section in sections if section.name == "SCOPE_BOUNDARIES")

    assert scope.policy_prompt_name == "get_hobbes_proprietary_section"
    assert scope.section_type == "LOCKED"
    assert scope.edit_mode == "none"
    assert scope.policy_anchor_name == "SCOPE_BOUNDARIES"


def test_parse_sections_marks_company_block_editable():
    prompt_text = """# COMPANY CONTEXT AND COACHING SECTION

## DISCOVERY FRAMEWORK
Tailor to RevOps leaders.
"""
    service = PromptService()
    sections = service.parse_sections(prompt_text)

    company = next(
        section for section in sections if section.name == "COMPANY_CONTEXT_AND_COACHING_SECTION"
    )
    discovery = next(section for section in sections if section.name == "DISCOVERY_FRAMEWORK")

    assert company.policy_prompt_name == "company_prompt_body"
    assert company.section_type == "COMPANY"
    assert company.edit_mode == "full_section"
    assert company.editable_line_start == company.line_start

    assert discovery.policy_prompt_name == "company_prompt_body"
    assert discovery.section_type == "COMPANY"
    assert discovery.policy_anchor_name == "COMPANY_CONTEXT_AND_COACHING_SECTION"
    assert discovery.edit_mode == "full_section"


def test_parse_sections_marks_tools_preferences_as_hybrid_edit_window():
    prompt_text = """# TOOLS AND ACTION POLICY

## TOOL CONTRACT
Call the tool before describing content.

## ORGANIZATION TOOL PREFERENCES
Prefer slides for executive overviews.
"""
    service = PromptService()
    sections = service.parse_sections(prompt_text)

    tools = next(section for section in sections if section.name == "TOOLS_AND_ACTION_POLICY")
    org_prefs = next(section for section in sections if section.name == "ORGANIZATION_TOOL_PREFERENCES")

    assert tools.policy_prompt_name == "get_tools_action_policy_section"
    assert tools.section_type == "HYBRID"
    assert tools.edit_mode == "organization_preferences_block"

    assert org_prefs.policy_prompt_name == "get_tools_action_policy_section"
    assert org_prefs.section_type == "HYBRID"
    assert org_prefs.edit_mode == "organization_preferences_block"
    assert org_prefs.editable_line_start == org_prefs.line_start


def test_parse_sections_marks_tools_block_append_only_when_org_preferences_missing():
    prompt_text = """# TOOLS AND ACTION POLICY

## TOOL CONTRACT
Call the tool before describing content.
"""
    service = PromptService()
    sections = service.parse_sections(prompt_text)

    tools = next(section for section in sections if section.name == "TOOLS_AND_ACTION_POLICY")

    assert tools.policy_prompt_name == "get_tools_action_policy_section"
    assert tools.section_type == "HYBRID"
    assert tools.edit_mode == "append_preferences_block"
