from types import SimpleNamespace

from voice_pipeline.prompts import PromptConfig
from voice_pipeline.services.sales_agent.prompt_blocks import (
    build_company_editable_prompt_block,
    build_hobbes_proprietary_prompt_block,
    build_tools_policy_prompt_block,
    ensure_scope_boundaries_in_hobbes_block,
)


def _make_sales_agent(**overrides):
    defaults = {
        "use_all_videos": True,
        "use_active_deck": True,
        "use_documentation": False,
        "company_prompt_body": None,
        "tools_policy_prompt": None,
        "documentation_instructions": None,
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def test_tools_policy_block_is_thin_contract_not_sales_playbook() -> None:
    text = build_tools_policy_prompt_block(PromptConfig())

    assert "# TOOLS AND ACTION POLICY" in text
    assert "This section does not define the sales methodology." in text
    assert "## EXECUTION PATTERN" in text
    assert "DISCOVERY PHASE RESTRICTIONS" not in text
    assert "### 5.6 EXAMPLES" not in text
    assert "EXAMPLE 1 - Opening Flow" not in text


def test_tools_policy_block_reflects_documentation_only_capabilities() -> None:
    agent = _make_sales_agent(
        use_all_videos=False,
        use_active_deck=False,
        use_documentation=True,
    )

    text = build_tools_policy_prompt_block(PromptConfig(), sales_agent=agent)

    assert "`show_documentation(page_path, section)`" in text
    assert "`fetch_video_segment(segment_ref)`" not in text
    assert "`replay_video(query)`" not in text
    assert "Use `show_documentation` as the primary content tool when video is not available." in text


def test_tools_policy_block_appends_org_tool_preferences() -> None:
    agent = _make_sales_agent(
        documentation_instructions="Prefer docs before opening the calendar.",
    )

    text = build_tools_policy_prompt_block(PromptConfig(), sales_agent=agent)

    assert "## ORGANIZATION TOOL PREFERENCES" in text
    assert "Prefer docs before opening the calendar." in text

def test_company_block_without_stored_body_does_not_emit_legacy_fallback() -> None:
    agent = _make_sales_agent()
    config = PromptConfig(
        agent_name="Ava",
        company_name="Acme",
        contact_email="team@acme.com",
    )

    text = build_company_editable_prompt_block(config, sales_agent=agent)

    assert text == ""
    assert "## 2. YOUR ROLE" not in text
    assert "## 4. CONVERSATION FLOW" not in text
    assert "## 7. OBJECTION HANDLING" not in text


def test_company_block_wraps_stored_company_prompt_body() -> None:
    agent = _make_sales_agent(
        company_prompt_body="## OPENING\n\nUse a direct opener.",
    )

    text = build_company_editable_prompt_block(PromptConfig(), sales_agent=agent)

    assert text == (
        "# COMPANY CONTEXT AND COACHING SECTION\n\n"
        "## OPENING\n\nUse a direct opener."
    )


def test_hobbes_proprietary_block_includes_scope_boundaries() -> None:
    text = build_hobbes_proprietary_prompt_block(PromptConfig())

    assert text.startswith("## SCOPE BOUNDARIES")
    assert "# HOBBES PROPRIETARY SECTION" in text
    assert text.index("## SCOPE BOUNDARIES") < text.index("# HOBBES PROPRIETARY SECTION")


def test_scope_boundaries_are_added_to_stale_langfuse_hobbes_block() -> None:
    text = ensure_scope_boundaries_in_hobbes_block(
        "# HOBBES PROPRIETARY SECTION\n\n## INSTRUCTION HIERARCHY\nFollow Hobbes rules."
    )

    assert text.startswith("## SCOPE BOUNDARIES")
    assert "# HOBBES PROPRIETARY SECTION" in text
    assert text.index("## SCOPE BOUNDARIES") < text.index("# HOBBES PROPRIETARY SECTION")
