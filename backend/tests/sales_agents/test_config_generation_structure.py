import inspect
from types import SimpleNamespace
from uuid import UUID, uuid4

from sales_agents import config_generation_prompt as config_generation_prompt_module
from sales_agents.config_generation_prompt import (
    build_generation_prompt,
    get_prompt_block_contract,
    get_prompt_block_templates,
)
from sales_agents.config_generation_service import SalesAgentConfigGeneratorService


def test_generation_prompt_includes_prompt_block_contract():
    prompt = build_generation_prompt("https://example.com", presentation_text="")

    assert "PROMPT BLOCK CONTRACT (MUST FOLLOW)" in prompt
    assert "`company_prompt_body`" in prompt
    assert "`tools_policy_prompt`" in prompt
    assert "Do NOT generate the Hobbes proprietary section" in prompt


def test_structure_contract_lists_block_rules():
    contract = get_prompt_block_contract()

    assert "Return BODY CONTENT ONLY" in contract
    assert "`company_prompt_body`" in contract
    assert "`tools_policy_prompt`" in contract
    assert "Recommended order" in contract


def test_generation_prompt_does_not_pull_legacy_company_defaults():
    prompt = build_generation_prompt("https://example.com", presentation_text="")
    source = inspect.getsource(config_generation_prompt_module)

    assert "PROMPT BLOCK CONTRACT (MUST FOLLOW)" in prompt
    assert "## 2. YOUR ROLE" not in prompt
    assert "## 4. CONVERSATION FLOW" not in prompt
    assert "## 7. OBJECTION HANDLING" not in prompt
    assert "build_company_editable_prompt_block" not in source


def test_prompt_block_templates_keep_tools_template_without_company_template():
    templates = get_prompt_block_templates()

    assert "### TEMPLATE FOR: tools_policy_prompt" in templates
    assert "### TEMPLATE FOR: company_prompt_body" not in templates
    assert "Adapt this structure for the target company" not in templates


def test_generation_prompt_includes_interviewer_context_section():
    interviewer_context = (
        "### Structured Facets\n"
        "{\n"
        '  "product": {"name": "Demo Product"}\n'
        "}\n\n"
        "### Recent Interview Transcript Excerpt\n"
        "- User: We care most about SOC2 and SSO.\n\n"
        "### Interview Summary\n"
        "Security and compliance concerns should be addressed early."
    )
    prompt = build_generation_prompt(
        "https://example.com",
        presentation_text="",
        interviewer_context=interviewer_context,
    )

    assert "## Onboarding Interview Context (HIGH PRIORITY)" in prompt
    assert interviewer_context in prompt
    assert "### Structured Facets" in prompt
    assert "### Recent Interview Transcript Excerpt" in prompt
    assert "### Interview Summary" in prompt


def test_generation_prompt_omits_interviewer_context_when_empty():
    prompt = build_generation_prompt(
        "https://example.com",
        presentation_text="",
        interviewer_context="",
    )

    assert "## Onboarding Interview Context (HIGH PRIORITY)" not in prompt


def test_gather_presentation_context_filters_explicit_deck_to_active_slides(monkeypatch):
    service = SalesAgentConfigGeneratorService.__new__(SalesAgentConfigGeneratorService)
    deck_id = uuid4()
    active_slide = SimpleNamespace(
        slide_number=1,
        title="Active slide",
        content_summary="This slide should be prompt-facing.",
        key_points=[],
        topics=[],
    )

    class _FakePresentationRepo:
        active_only_values = []

        def __init__(self, _session) -> None:
            pass

        async def get_by_id(self, requested_deck_id):
            assert requested_deck_id == str(deck_id)
            return SimpleNamespace(id=deck_id)

        async def get_slides_for_deck(self, requested_deck_id, active_only=False):
            assert requested_deck_id == deck_id
            _FakePresentationRepo.active_only_values.append(active_only)
            return [active_slide]

    monkeypatch.setattr(
        "sales_agents.config_generation_service.PresentationRepository",
        _FakePresentationRepo,
    )

    import asyncio

    context = asyncio.run(
        service._gather_presentation_context(
            organization_id=uuid4(),
            presentation_deck_id=deck_id,
            session=object(),
        )
    )

    assert _FakePresentationRepo.active_only_values == [True]
    assert "Active slide" in context
    assert "This slide should be prompt-facing." in context


def test_sanitize_generated_config_removes_prompt_block_wrapper_headings():
    service = SalesAgentConfigGeneratorService.__new__(SalesAgentConfigGeneratorService)
    generated = {
        "company_prompt_body": (
            "# COMPANY CONTEXT AND COACHING SECTION\n\n"
            "## DISCOVERY FRAMEWORK\n"
            "Ask one question.\n"
        ),
        "tools_policy_prompt": (
            "# TOOLS AND ACTION POLICY\n\n"
            "## DEMO ROUTING\n"
            "Prefer slides for executive overviews.\n"
        ),
    }

    sanitized = service._sanitize_generated_config(generated)

    assert not sanitized["company_prompt_body"].startswith("# COMPANY CONTEXT AND COACHING SECTION")
    assert sanitized["company_prompt_body"].startswith("## DISCOVERY FRAMEWORK")
    assert not sanitized["tools_policy_prompt"].startswith("# TOOLS AND ACTION POLICY")
    assert sanitized["tools_policy_prompt"].startswith("## DEMO ROUTING")


def test_generated_prompt_blocks_are_persisted_to_sales_agent(monkeypatch):
    service = SalesAgentConfigGeneratorService.__new__(SalesAgentConfigGeneratorService)

    class _FakeRepo:
        captured = None

        def __init__(self, _session) -> None:
            pass

        async def get_by_organization_id(self, _organization_id):
            return type("Agent", (), {"id": "agent-1"})()

        async def update_agent(self, _agent_id, **kwargs):
            _FakeRepo.captured = kwargs

    class _FakeOrgRepo:
        def __init__(self, _session) -> None:
            pass

        async def get_by_id(self, _organization_id):
            return type("Org", (), {"name": "Acme"})()

    monkeypatch.setattr(
        "sales_agents.config_generation_service.SalesAgentRepository",
        _FakeRepo,
    )
    monkeypatch.setattr(
        "sales_agents.config_generation_service.OrganizationRepository",
        _FakeOrgRepo,
    )

    import asyncio

    asyncio.run(
        service._apply_to_sales_agent(
            organization_id="org-1",
            generated_config={
                "agent_name": "Ava",
                "company_prompt_body": "## OPENING\n\nHi there!",
                "tools_policy_prompt": "## DEMO ROUTING\n\nPrefer slides for pricing.",
            },
            session=object(),
        )
    )

    assert _FakeRepo.captured is not None
    assert _FakeRepo.captured["name"] == "Acme Ava"
    assert _FakeRepo.captured["company_prompt_body"] == "## OPENING\n\nHi there!"
    assert _FakeRepo.captured["tools_policy_prompt"] == "## DEMO ROUTING\n\nPrefer slides for pricing."
    assert "Hi there!" in _FakeRepo.captured["company_prompt_body"]
    assert _FakeRepo.captured["prompt_block_migration_metadata"]["source_kind"] == "config_generation"


def test_prompt_refresh_scope_only_allows_block_native_fields():
    interviewer = type(
        "Interviewer",
        (),
        {
            "prompt_status": "stale",
            "prompt_impact_summary": {
                "impacted_prompt_fields": [
                    "company_prompt_body",
                    "pricing_summary",
                    "tools_policy_prompt",
                    "tone",
                    "legacy_prompt_field",
                ]
            },
        },
    )()
    existing_agent = type("Agent", (), {"id": "agent-1"})()

    scope = SalesAgentConfigGeneratorService._resolve_prompt_refresh_apply_scope(
        interviewer=interviewer,
        existing_agent=existing_agent,
    )

    assert scope == {"company_prompt_body", "pricing_summary", "tools_policy_prompt"}


def test_prompt_refresh_scope_is_disabled_without_existing_agent():
    interviewer = type(
        "Interviewer",
        (),
        {
            "prompt_status": "stale",
            "prompt_impact_summary": {
                "impacted_prompt_fields": ["conversation_flow"]
            },
        },
    )()

    scope = SalesAgentConfigGeneratorService._resolve_prompt_refresh_apply_scope(
        interviewer=interviewer,
        existing_agent=None,
    )

    assert scope is None


def test_prompt_refresh_scope_drops_legacy_prompt_field_names():
    interviewer = type(
        "Interviewer",
        (),
        {
            "prompt_status": "stale",
            "prompt_impact_summary": {
                "impacted_prompt_fields": ["demo_selection_guidance", "slide_talk_tracks"]
            },
        },
    )()
    existing_agent = type("Agent", (), {"id": "agent-1"})()

    scope = SalesAgentConfigGeneratorService._resolve_prompt_refresh_apply_scope(
        interviewer=interviewer,
        existing_agent=existing_agent,
    )

    assert scope == set()


def test_scoped_apply_only_updates_allowed_prompt_fields(monkeypatch):
    service = SalesAgentConfigGeneratorService.__new__(SalesAgentConfigGeneratorService)

    class _FakeRepo:
        captured = None

        def __init__(self, _session) -> None:
            pass

        async def get_by_organization_id(self, _organization_id):
            return type("Agent", (), {"id": "agent-1"})()

        async def update_agent(self, _agent_id, **kwargs):
            _FakeRepo.captured = kwargs

    class _FakeOrgRepo:
        def __init__(self, _session) -> None:
            pass

        async def get_by_id(self, _organization_id):
            return type("Org", (), {"name": "Acme"})()

    monkeypatch.setattr(
        "sales_agents.config_generation_service.SalesAgentRepository",
        _FakeRepo,
    )
    monkeypatch.setattr(
        "sales_agents.config_generation_service.OrganizationRepository",
        _FakeOrgRepo,
    )

    import asyncio

    asyncio.run(
        service._apply_to_sales_agent(
            organization_id="org-1",
            generated_config={
                "agent_name": "Ava",
                "pricing_summary": "Usage-based",
                "company_prompt_body": "## DISCOVERY FRAMEWORK\n\nTailor to RevOps leaders.",
            },
            session=object(),
            apply_scope_fields={"pricing_summary", "company_prompt_body"},
        )
    )

    assert _FakeRepo.captured["pricing_summary"] == "Usage-based"
    assert _FakeRepo.captured["company_prompt_body"] == "## DISCOVERY FRAMEWORK\n\nTailor to RevOps leaders."
    assert "tools_policy_prompt" in _FakeRepo.captured
    assert _FakeRepo.captured["prompt_block_migration_metadata"]["source_kind"] == "config_generation"


def test_scoped_apply_merges_prompt_sections_and_preserves_unrelated_content(monkeypatch):
    service = SalesAgentConfigGeneratorService.__new__(SalesAgentConfigGeneratorService)

    existing_company_prompt_body = (
        "## OPENING\n\nLead with the buyer's workflow.\n\n"
        "## SCOPE BOUNDARIES\n\nStay within supported RevOps use cases.\n\n"
        "## DISCOVERY FRAMEWORK\n\nAsk about pipeline stage first."
    )

    class _FakeRepo:
        captured = None

        def __init__(self, _session) -> None:
            pass

        async def get_by_organization_id(self, _organization_id):
            return type(
                "Agent",
                (),
                {
                    "id": "agent-1",
                    "company_prompt_body": existing_company_prompt_body,
                    "tools_policy_prompt": "## DEMO ROUTING\n\nPrefer short clips first.",
                },
            )()

        async def update_agent(self, _agent_id, **kwargs):
            _FakeRepo.captured = kwargs

    class _FakeOrgRepo:
        def __init__(self, _session) -> None:
            pass

        async def get_by_id(self, _organization_id):
            return type("Org", (), {"name": "Acme"})()

    monkeypatch.setattr(
        "sales_agents.config_generation_service.SalesAgentRepository",
        _FakeRepo,
    )
    monkeypatch.setattr(
        "sales_agents.config_generation_service.OrganizationRepository",
        _FakeOrgRepo,
    )

    import asyncio

    asyncio.run(
        service._apply_to_sales_agent(
            organization_id="org-1",
            generated_config={
                "company_prompt_body": "## DISCOVERY FRAMEWORK\n\nAsk first about current forecasting process.",
            },
            session=object(),
            apply_scope_fields={"company_prompt_body"},
        )
    )

    assert _FakeRepo.captured is not None
    merged = _FakeRepo.captured["company_prompt_body"]
    assert "## SCOPE BOUNDARIES" in merged
    assert "Stay within supported RevOps use cases." in merged
    assert "## DISCOVERY FRAMEWORK" in merged
    assert "Ask first about current forecasting process." in merged
    assert "Ask about pipeline stage first." not in merged


def test_prompt_snapshot_created_by_prefers_acting_user():
    agent = type("Agent", (), {"created_by_user_id": "agent-creator-id"})()

    resolved = SalesAgentConfigGeneratorService._resolve_prompt_snapshot_created_by_user_id(
        acting_user_id=UUID("11111111-1111-1111-1111-111111111111"),
        sales_agent=agent,
    )

    assert resolved == "11111111-1111-1111-1111-111111111111"


def test_prompt_snapshot_created_by_falls_back_to_agent_creator():
    agent = type(
        "Agent",
        (),
        {"created_by_user_id": UUID("22222222-2222-2222-2222-222222222222")},
    )()

    resolved = SalesAgentConfigGeneratorService._resolve_prompt_snapshot_created_by_user_id(
        acting_user_id=None,
        sales_agent=agent,
    )

    assert resolved == "22222222-2222-2222-2222-222222222222"


def test_prompt_refresh_field_model_contains_only_targeted_fields():
    service = SalesAgentConfigGeneratorService.__new__(SalesAgentConfigGeneratorService)

    model = service._build_prompt_refresh_field_model(
        {"pricing_summary", "company_prompt_body"}
    )

    assert set(model.model_fields.keys()) == {"pricing_summary", "company_prompt_body"}


def test_prompt_refresh_serializes_only_requested_existing_fields():
    service = SalesAgentConfigGeneratorService.__new__(SalesAgentConfigGeneratorService)
    agent = type(
        "Agent",
        (),
        {
            "pricing_summary": "Usage-based pricing",
            "company_prompt_body": "## DISCOVERY FRAMEWORK\n\nExisting flow",
            "fallback_message": "Should not be included",
        },
    )()

    serialized = service._serialize_agent_fields(
        agent,
        {"pricing_summary", "company_prompt_body"},
    )

    assert serialized == {
        "company_prompt_body": "## DISCOVERY FRAMEWORK\n\nExisting flow",
        "pricing_summary": "Usage-based pricing",
    }
