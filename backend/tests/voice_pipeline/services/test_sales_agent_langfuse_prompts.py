from types import SimpleNamespace
from uuid import uuid4

import pytest

import voice_pipeline.services.sales_agent_service as sales_agent_service
from voice_pipeline.services.sales_agent import _normalize_company_content


def _make_sales_agent(**overrides):
    defaults = {
        "organization_id": uuid4(),
        "name": "Test Agent",
        "agent_name": "Ava",
        "company_name": "Acme",
        "contact_email": "team@acme.com",
        "calendar_link": None,
        "tone": "professional",
        "response_style": "concise",
        "language": "en",
        "custom_instructions": None,
        "company_prompt_body": None,
        "tools_policy_prompt": None,
        "use_documentation": False,
        "documentation_instructions": None,
        "use_active_deck": True,
        "use_all_videos": True,
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def test_build_prompt_config_prefers_organization_name_for_company_name():
    agent = _make_sales_agent(company_name="Legacy Agent Name")

    config = sales_agent_service.build_prompt_config(
        sales_agent=agent,
        organization_name="Linear Staging",
    )

    assert config.company_name == "Linear Staging"


def test_block_based_langfuse_prompt_uses_runtime_company_and_tool_blocks(monkeypatch):
    agent = _make_sales_agent(
        company_prompt_body=(
            "## DISCOVERY FRAMEWORK\n\n"
            "Always tie responses to user pain points.\n\n"
            "## OBJECTIONS\n\n"
            "Custom objection handling from DB."
        ),
        tools_policy_prompt="## DEMO ROUTING\n\nMap backlog pain to issue triage demo.",
    )

    monkeypatch.setattr(sales_agent_service, "is_langfuse_available", lambda: True)
    monkeypatch.setattr(
        sales_agent_service,
        "get_compiled_org_sales_agent_prompt",
        lambda *_args, **_kwargs: (None, None),
    )
    def fake_get_individual_prompt(prompt_name, **_kwargs):
        if prompt_name == "get_hobbes_proprietary_section":
            return "HOBBES_CORE", object()
        if prompt_name == "get_tools_action_policy_section":
            return "# TOOLS AND ACTION POLICY\n\nGLOBAL TOOLS", object()
        raise AssertionError(f"unexpected prompt lookup: {prompt_name}")

    monkeypatch.setattr(
        sales_agent_service,
        "get_individual_prompt",
        fake_get_individual_prompt,
    )

    prompt, prompt_obj = sales_agent_service.build_prompt_from_langfuse_or_local(
        sales_agent=agent,
        organization_name="Acme",
        use_langfuse=True,
    )

    assert prompt_obj is not None
    assert "HOBBES_CORE" in prompt
    assert "# COMPANY CONTEXT AND COACHING SECTION" in prompt
    assert "# TOOLS AND ACTION POLICY" in prompt
    assert "Always tie responses to user pain points." in prompt
    assert "Custom objection handling from DB." in prompt
    assert "Map backlog pain to issue triage demo." in prompt
    assert "ORGANIZATION TOOL PREFERENCES" in prompt


def test_langfuse_generic_prompt_ignores_legacy_db_greeting_override(monkeypatch):
    agent = _make_sales_agent(greeting_message="Hi! I'm Ava.")

    monkeypatch.setattr(sales_agent_service, "is_langfuse_available", lambda: True)
    monkeypatch.setattr(
        sales_agent_service,
        "get_compiled_org_sales_agent_prompt",
        lambda *_args, **_kwargs: (None, None),
    )
    def fake_get_individual_prompt(prompt_name, **_kwargs):
        if prompt_name == "get_hobbes_proprietary_section":
            return "HOBBES_CORE", object()
        if prompt_name == "get_tools_action_policy_section":
            return "# TOOLS AND ACTION POLICY\n\nGLOBAL TOOLS", object()
        raise AssertionError(f"unexpected prompt lookup: {prompt_name}")

    monkeypatch.setattr(
        sales_agent_service,
        "get_individual_prompt",
        fake_get_individual_prompt,
    )

    prompt, prompt_obj = sales_agent_service.build_prompt_from_langfuse_or_local(
        sales_agent=agent,
        organization_name="Acme",
        use_langfuse=True,
    )

    assert prompt_obj is not None
    assert "HOBBES_CORE" in prompt
    assert "ORGANIZATION-SPECIFIC OVERRIDES (HIGHEST PRIORITY)" not in prompt
    assert "Hi! I'm Ava." not in prompt


def test_runtime_refuses_generic_langfuse_prompt_when_org_snapshot_required(monkeypatch):
    agent = _make_sales_agent()

    monkeypatch.setattr(sales_agent_service, "is_langfuse_available", lambda: True)
    monkeypatch.setattr(
        sales_agent_service,
        "get_compiled_org_sales_agent_prompt",
        lambda *_args, **_kwargs: (None, None),
    )
    monkeypatch.setattr(
        sales_agent_service,
        "get_individual_prompt",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("generic block fetch should be skipped")),
    )
    monkeypatch.setattr(
        sales_agent_service,
        "build_hobbes_proprietary_prompt_block",
        lambda *_args, **_kwargs: "LOCAL_HOBBES_FALLBACK",
    )
    monkeypatch.setattr(
        sales_agent_service,
        "build_company_editable_prompt_block",
        lambda *_args, **_kwargs: "LOCAL_COMPANY_FALLBACK",
    )
    monkeypatch.setattr(
        sales_agent_service,
        "build_tools_policy_prompt_block",
        lambda *_args, **_kwargs: "LOCAL_TOOLS_FALLBACK",
    )

    prompt, prompt_obj = sales_agent_service.build_prompt_from_langfuse_or_local(
        sales_agent=agent,
        organization_name="Acme",
        use_langfuse=True,
        allow_generic_langfuse_prompt=False,
    )

    assert prompt == "LOCAL_HOBBES_FALLBACK\n\nLOCAL_COMPANY_FALLBACK\n\nLOCAL_TOOLS_FALLBACK"
    assert prompt_obj is None


def test_langfuse_org_snapshot_does_not_duplicate_runtime_overrides(monkeypatch):
    agent = _make_sales_agent(fallback_message="Custom fallback.", company_name="Acme Labs")

    class _OrgPrompt:
        name = f"demo_agent_full_acme_labs_org_{str(agent.organization_id).replace('-', '_')}"

    monkeypatch.setattr(sales_agent_service, "is_langfuse_available", lambda: True)
    monkeypatch.setattr(
        sales_agent_service,
        "get_compiled_org_sales_agent_prompt",
        lambda *_args, **_kwargs: ("ORG_SNAPSHOT_PROMPT", _OrgPrompt()),
    )
    monkeypatch.setattr(
        sales_agent_service,
        "get_individual_prompt",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("org snapshot should short-circuit generic fetch")),
    )

    prompt, _ = sales_agent_service.build_prompt_from_langfuse_or_local(
        sales_agent=agent,
        organization_name="Acme",
        use_langfuse=True,
    )

    assert prompt == "ORG_SNAPSHOT_PROMPT"
    assert "ORGANIZATION-SPECIFIC OVERRIDES (HIGHEST PRIORITY)" not in prompt


@pytest.mark.asyncio
async def test_sync_sales_agent_prompt_snapshot_publishes_org_prompt(monkeypatch):
    agent = _make_sales_agent()
    captured = {}

    def fake_build_prompt_from_langfuse_or_local(
        sales_agent,
        organization_name=None,
        use_langfuse=True,
        langfuse_label="production",
        prefer_org_prompt=True,
    ):
        captured["prefer_org_prompt"] = prefer_org_prompt
        captured["organization_name"] = organization_name
        return "ORG_SPECIFIC_PROMPT", None

    async def fake_upsert_org_sales_agent_prompt_snapshot(
        organization_id,
        prompt_text,
        company_name=None,
        label="production",
        created_by_user_id=None,
        created_by=None,
        summary=None,
        full_summary=None,
    ):
        captured["organization_id"] = organization_id
        captured["prompt_text"] = prompt_text
        captured["company_name"] = company_name
        captured["label"] = label
        return True

    monkeypatch.setattr(
        sales_agent_service,
        "build_prompt_from_langfuse_or_local",
        fake_build_prompt_from_langfuse_or_local,
    )
    async def fake_build_runtime_segment_catalog_section(sales_agent, config):
        return ""

    async def fake_build_runtime_presentation_section(sales_agent, config):
        return ""

    monkeypatch.setattr(
        sales_agent_service,
        "_build_runtime_segment_catalog_section",
        fake_build_runtime_segment_catalog_section,
    )
    monkeypatch.setattr(
        sales_agent_service,
        "_build_runtime_presentation_section",
        fake_build_runtime_presentation_section,
    )
    monkeypatch.setattr(
        sales_agent_service,
        "upsert_org_sales_agent_prompt_snapshot",
        fake_upsert_org_sales_agent_prompt_snapshot,
    )

    synced = await sales_agent_service.sync_sales_agent_prompt_snapshot(
        sales_agent=agent,
        organization_name="Acme",
    )

    assert synced is True
    assert captured["prefer_org_prompt"] is False
    assert captured["organization_name"] == "Acme"
    assert captured["organization_id"] == str(agent.organization_id)
    assert captured["prompt_text"] == "ORG_SPECIFIC_PROMPT"
    assert captured["company_name"] == "Acme"
    assert captured["label"] == "production"


@pytest.mark.asyncio
async def test_sync_sales_agent_prompt_snapshot_appends_runtime_segment_catalog(monkeypatch):
    agent = _make_sales_agent()
    captured = {}

    def fake_build_prompt_from_langfuse_or_local(
        sales_agent,
        organization_name=None,
        use_langfuse=True,
        langfuse_label="production",
        prefer_org_prompt=True,
    ):
        return "BASE_PROMPT", None

    async def fake_build_runtime_segment_catalog_section(sales_agent, config):
        return "# Video Segments\n- Demo `seg-1`"

    async def fake_build_runtime_presentation_section(sales_agent, config):
        return ""

    async def fake_upsert_org_sales_agent_prompt_snapshot(
        organization_id,
        prompt_text,
        company_name=None,
        label="production",
        created_by_user_id=None,
        created_by=None,
        summary=None,
        full_summary=None,
    ):
        captured["prompt_text"] = prompt_text
        return True

    monkeypatch.setattr(
        sales_agent_service,
        "build_prompt_from_langfuse_or_local",
        fake_build_prompt_from_langfuse_or_local,
    )
    monkeypatch.setattr(
        sales_agent_service,
        "_build_runtime_segment_catalog_section",
        fake_build_runtime_segment_catalog_section,
    )
    monkeypatch.setattr(
        sales_agent_service,
        "_build_runtime_presentation_section",
        fake_build_runtime_presentation_section,
    )
    monkeypatch.setattr(
        sales_agent_service,
        "upsert_org_sales_agent_prompt_snapshot",
        fake_upsert_org_sales_agent_prompt_snapshot,
    )

    synced = await sales_agent_service.sync_sales_agent_prompt_snapshot(
        sales_agent=agent,
        organization_name="Acme",
    )

    assert synced is True
    assert captured["prompt_text"].startswith("BASE_PROMPT")
    assert "# Video Segments" in captured["prompt_text"]


@pytest.mark.asyncio
async def test_runtime_segment_catalog_skips_when_videos_disabled(monkeypatch):
    agent = _make_sales_agent(use_all_videos=False)
    config = sales_agent_service.build_prompt_config(agent, organization_name="Acme")
    called = {"value": False}

    class _ShouldNotBeCalled:
        def __init__(self):
            called["value"] = True

    monkeypatch.setattr(
        sales_agent_service,
        "LocalVideoSearchService",
        _ShouldNotBeCalled,
    )

    section = await sales_agent_service._build_runtime_segment_catalog_section(
        sales_agent=agent,
        config=config,
    )

    assert section == ""
    assert called["value"] is False


@pytest.mark.asyncio
async def test_sync_sales_agent_prompt_snapshot_appends_runtime_documentation_catalog(monkeypatch):
    agent = _make_sales_agent(use_documentation=True)
    captured = {}

    def fake_build_prompt_from_langfuse_or_local(
        sales_agent,
        organization_name=None,
        use_langfuse=True,
        langfuse_label="production",
        prefer_org_prompt=True,
    ):
        return "BASE_PROMPT", None

    async def fake_build_runtime_documentation_catalog_section(sales_agent):
        return "## Documentation Catalog\n- Getting Started"

    async def fake_build_runtime_segment_catalog_section(sales_agent, config):
        return ""

    async def fake_build_runtime_presentation_section(sales_agent, config):
        return ""

    async def fake_upsert_org_sales_agent_prompt_snapshot(
        organization_id,
        prompt_text,
        company_name=None,
        label="production",
        created_by_user_id=None,
        created_by=None,
        summary=None,
        full_summary=None,
    ):
        captured["prompt_text"] = prompt_text
        return True

    monkeypatch.setattr(
        sales_agent_service,
        "build_prompt_from_langfuse_or_local",
        fake_build_prompt_from_langfuse_or_local,
    )
    monkeypatch.setattr(
        sales_agent_service,
        "_build_runtime_documentation_catalog_section",
        fake_build_runtime_documentation_catalog_section,
    )
    monkeypatch.setattr(
        sales_agent_service,
        "_build_runtime_segment_catalog_section",
        fake_build_runtime_segment_catalog_section,
    )
    monkeypatch.setattr(
        sales_agent_service,
        "_build_runtime_presentation_section",
        fake_build_runtime_presentation_section,
    )
    monkeypatch.setattr(
        sales_agent_service,
        "upsert_org_sales_agent_prompt_snapshot",
        fake_upsert_org_sales_agent_prompt_snapshot,
    )

    synced = await sales_agent_service.sync_sales_agent_prompt_snapshot(
        sales_agent=agent,
        organization_name="Acme",
    )

    assert synced is True
    assert captured["prompt_text"].startswith("BASE_PROMPT")
    assert "## Documentation Catalog" in captured["prompt_text"]


@pytest.mark.asyncio
async def test_sync_sales_agent_prompt_snapshot_appends_runtime_presentation_section(monkeypatch):
    agent = _make_sales_agent(use_active_deck=True)
    captured = {}

    def fake_build_prompt_from_langfuse_or_local(
        sales_agent,
        organization_name=None,
        use_langfuse=True,
        langfuse_label="production",
        prefer_org_prompt=True,
    ):
        return "BASE_PROMPT", None

    async def fake_build_runtime_presentation_section(sales_agent, config):
        return "## SALES PRESENTATION DECK: Demo Deck"

    async def fake_build_runtime_documentation_catalog_section(sales_agent):
        return ""

    async def fake_build_runtime_segment_catalog_section(sales_agent, config):
        return ""

    async def fake_upsert_org_sales_agent_prompt_snapshot(
        organization_id,
        prompt_text,
        company_name=None,
        label="production",
        created_by_user_id=None,
        created_by=None,
        summary=None,
        full_summary=None,
    ):
        captured["prompt_text"] = prompt_text
        return True

    monkeypatch.setattr(
        sales_agent_service,
        "build_prompt_from_langfuse_or_local",
        fake_build_prompt_from_langfuse_or_local,
    )
    monkeypatch.setattr(
        sales_agent_service,
        "_build_runtime_presentation_section",
        fake_build_runtime_presentation_section,
    )
    monkeypatch.setattr(
        sales_agent_service,
        "_build_runtime_documentation_catalog_section",
        fake_build_runtime_documentation_catalog_section,
    )
    monkeypatch.setattr(
        sales_agent_service,
        "_build_runtime_segment_catalog_section",
        fake_build_runtime_segment_catalog_section,
    )
    monkeypatch.setattr(
        sales_agent_service,
        "upsert_org_sales_agent_prompt_snapshot",
        fake_upsert_org_sales_agent_prompt_snapshot,
    )

    synced = await sales_agent_service.sync_sales_agent_prompt_snapshot(
        sales_agent=agent,
        organization_name="Acme",
    )

    assert synced is True
    assert captured["prompt_text"].startswith("BASE_PROMPT")
    assert "## SALES PRESENTATION DECK: Demo Deck" in captured["prompt_text"]


@pytest.mark.asyncio
async def test_sync_sales_agent_prompt_snapshot_does_not_add_opening_override(monkeypatch):
    agent = _make_sales_agent()
    captured = {}

    def fake_build_prompt_from_langfuse_or_local(
        sales_agent,
        organization_name=None,
        use_langfuse=True,
        langfuse_label="production",
        prefer_org_prompt=True,
    ):
        return "BASE_PROMPT", None

    async def fake_build_runtime_segment_catalog_section(sales_agent, config):
        return ""

    async def fake_build_runtime_documentation_catalog_section(sales_agent):
        return ""

    async def fake_build_runtime_presentation_section(sales_agent, config):
        return ""

    async def fake_upsert_org_sales_agent_prompt_snapshot(
        organization_id,
        prompt_text,
        company_name=None,
        label="production",
        created_by_user_id=None,
        created_by=None,
        summary=None,
        full_summary=None,
    ):
        captured["prompt_text"] = prompt_text
        return True

    monkeypatch.setattr(
        sales_agent_service,
        "build_prompt_from_langfuse_or_local",
        fake_build_prompt_from_langfuse_or_local,
    )
    monkeypatch.setattr(
        sales_agent_service,
        "_build_runtime_segment_catalog_section",
        fake_build_runtime_segment_catalog_section,
    )
    monkeypatch.setattr(
        sales_agent_service,
        "_build_runtime_documentation_catalog_section",
        fake_build_runtime_documentation_catalog_section,
    )
    monkeypatch.setattr(
        sales_agent_service,
        "_build_runtime_presentation_section",
        fake_build_runtime_presentation_section,
    )
    monkeypatch.setattr(
        sales_agent_service,
        "upsert_org_sales_agent_prompt_snapshot",
        fake_upsert_org_sales_agent_prompt_snapshot,
    )

    synced = await sales_agent_service.sync_sales_agent_prompt_snapshot(
        sales_agent=agent,
        organization_name="Acme",
    )

    assert synced is True
    assert "## OPENING OVERRIDE" not in captured["prompt_text"]


@pytest.mark.asyncio
async def test_sync_sales_agent_prompt_snapshot_does_not_preserve_legacy_opening_override(monkeypatch):
    agent = _make_sales_agent()
    captured = {}

    def fake_build_prompt_from_langfuse_or_local(
        sales_agent,
        organization_name=None,
        use_langfuse=True,
        langfuse_label="production",
        prefer_org_prompt=True,
    ):
        return "BASE_PROMPT", None

    async def fake_build_runtime_segment_catalog_section(sales_agent, config):
        return ""

    async def fake_build_runtime_documentation_catalog_section(sales_agent):
        return ""

    async def fake_build_runtime_presentation_section(sales_agent, config):
        return ""

    async def fake_upsert_org_sales_agent_prompt_snapshot(
        organization_id,
        prompt_text,
        company_name=None,
        label="production",
        created_by_user_id=None,
        created_by=None,
        summary=None,
        full_summary=None,
    ):
        captured["prompt_text"] = prompt_text
        return True

    monkeypatch.setattr(
        sales_agent_service,
        "build_prompt_from_langfuse_or_local",
        fake_build_prompt_from_langfuse_or_local,
    )
    monkeypatch.setattr(
        sales_agent_service,
        "_build_runtime_segment_catalog_section",
        fake_build_runtime_segment_catalog_section,
    )
    monkeypatch.setattr(
        sales_agent_service,
        "_build_runtime_documentation_catalog_section",
        fake_build_runtime_documentation_catalog_section,
    )
    monkeypatch.setattr(
        sales_agent_service,
        "_build_runtime_presentation_section",
        fake_build_runtime_presentation_section,
    )
    monkeypatch.setattr(
        sales_agent_service,
        "upsert_org_sales_agent_prompt_snapshot",
        fake_upsert_org_sales_agent_prompt_snapshot,
    )

    synced = await sales_agent_service.sync_sales_agent_prompt_snapshot(
        sales_agent=agent,
        organization_name="Acme",
    )

    assert synced is True
    assert "## OPENING OVERRIDE" not in captured["prompt_text"]
    assert "Hi! I'm Ava." not in captured["prompt_text"]


def test_company_content_normalization_collapses_spacing():
    normalized = _normalize_company_content("  Step one.  Step two.  \n\n\nNext line.  ")

    assert normalized == "Step one. Step two.\n\nNext line."


def test_capability_constraints_normalize_spacing_only():
    agent = _make_sales_agent(
        use_all_videos=False,
        use_active_deck=False,
        use_documentation=True,
    )
    prompt = "Line one.  \n\n\nLine two.  "

    filtered = sales_agent_service._apply_prompt_capability_constraints(prompt, agent)

    assert filtered == "Line one.\n\nLine two."


def test_capability_restricted_prompt_uses_local_blocks(monkeypatch):
    agent = _make_sales_agent(
        use_all_videos=False,
        use_active_deck=False,
        use_documentation=True,
    )

    monkeypatch.setattr(sales_agent_service, "is_langfuse_available", lambda: True)
    monkeypatch.setattr(
        sales_agent_service,
        "get_individual_prompt",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("capability-restricted prompts should not fetch global blocks")),
    )
    monkeypatch.setattr(
        sales_agent_service,
        "build_hobbes_proprietary_prompt_block",
        lambda *_args, **_kwargs: "LOCAL_CAPABILITY_HOBBES",
    )
    monkeypatch.setattr(
        sales_agent_service,
        "build_company_editable_prompt_block",
        lambda *_args, **_kwargs: "LOCAL_CAPABILITY_COMPANY",
    )
    monkeypatch.setattr(
        sales_agent_service,
        "build_tools_policy_prompt_block",
        lambda *_args, **_kwargs: "LOCAL_CAPABILITY_TOOLS",
    )

    prompt, prompt_obj = sales_agent_service.build_prompt_from_langfuse_or_local(
        sales_agent=agent,
        organization_name="Acme",
        use_langfuse=True,
    )

    assert prompt_obj is None
    assert prompt == "LOCAL_CAPABILITY_HOBBES\n\nLOCAL_CAPABILITY_COMPANY\n\nLOCAL_CAPABILITY_TOOLS"


def test_stored_tools_policy_takes_precedence_over_global_tools_prompt(monkeypatch):
    agent = _make_sales_agent(
        tools_policy_prompt="# TOOLS AND ACTION POLICY\n\nORG STORED TOOLS POLICY",
    )

    monkeypatch.setattr(sales_agent_service, "is_langfuse_available", lambda: True)

    def fake_get_individual_prompt(prompt_name, **_kwargs):
        if prompt_name == "get_hobbes_proprietary_section":
            return "GLOBAL_HOBBES", object()
        if prompt_name == "get_tools_action_policy_section":
            raise AssertionError("stored tools policy should skip global tools fetch")
        raise AssertionError(f"unexpected prompt lookup: {prompt_name}")

    monkeypatch.setattr(sales_agent_service, "get_individual_prompt", fake_get_individual_prompt)

    prompt, prompt_obj = sales_agent_service.build_prompt_from_langfuse_or_local(
        sales_agent=agent,
        organization_name="Acme",
        use_langfuse=True,
    )

    assert prompt_obj is not None
    assert "GLOBAL_HOBBES" in prompt
    assert "ORG STORED TOOLS POLICY" in prompt


def test_default_capability_prompt_uses_global_tools_block(monkeypatch):
    agent = _make_sales_agent(
        documentation_instructions="Prefer docs before scheduling.",
    )

    monkeypatch.setattr(sales_agent_service, "is_langfuse_available", lambda: True)

    def fake_get_individual_prompt(prompt_name, **_kwargs):
        if prompt_name == "get_hobbes_proprietary_section":
            return "GLOBAL_HOBBES", object()
        if prompt_name == "get_tools_action_policy_section":
            return "# TOOLS AND ACTION POLICY\n\nGLOBAL TOOLS", object()
        raise AssertionError(f"unexpected prompt lookup: {prompt_name}")

    monkeypatch.setattr(sales_agent_service, "get_individual_prompt", fake_get_individual_prompt)

    prompt, prompt_obj = sales_agent_service.build_prompt_from_langfuse_or_local(
        sales_agent=agent,
        organization_name="Acme",
        use_langfuse=True,
    )

    assert prompt_obj is not None
    assert "GLOBAL_HOBBES" in prompt
    assert "# TOOLS AND ACTION POLICY" in prompt
    assert "GLOBAL TOOLS" in prompt
    assert "Prefer docs before scheduling." in prompt


def test_migrated_prompt_blocks_skip_legacy_runtime_overrides(monkeypatch):
    agent = _make_sales_agent(
        company_prompt_body="## DISCOVERY FRAMEWORK\n\nAsk about workflow first.",
        fallback_message="Legacy fallback that should not be appended.",
    )

    monkeypatch.setattr(sales_agent_service, "is_langfuse_available", lambda: True)

    def fake_get_individual_prompt(prompt_name, **_kwargs):
        if prompt_name == "get_hobbes_proprietary_section":
            return "GLOBAL_HOBBES", object()
        if prompt_name == "get_tools_action_policy_section":
            return "# TOOLS AND ACTION POLICY\n\nGLOBAL TOOLS", object()
        raise AssertionError(f"unexpected prompt lookup: {prompt_name}")

    monkeypatch.setattr(sales_agent_service, "get_individual_prompt", fake_get_individual_prompt)

    prompt, _ = sales_agent_service.build_prompt_from_langfuse_or_local(
        sales_agent=agent,
        organization_name="Acme",
        use_langfuse=True,
    )

    assert "Legacy fallback that should not be appended." not in prompt
    assert "ORGANIZATION-SPECIFIC OVERRIDES" not in prompt
