from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from voice_pipeline.conversation_control import normalize_conversation_control_mode
from voice_pipeline.core.models import VisitorCompanyContext
from voice_pipeline.services.sales_agent_service import (
    build_prompt_config,
    build_prompt_from_langfuse_or_local,
    get_content_strategy_note,
    build_visitor_company_section,
    get_sales_agent_for_org,
)

pytestmark = pytest.mark.unit


def test_build_prompt_config_defaults_without_sales_agent() -> None:
    config = build_prompt_config(None, organization_name="Acme")

    assert config.agent_name == "Hobbes"
    assert config.company_name == "Acme"
    assert config.contact_email == "team@hihobbes.com"
    assert config.conversation_control_mode == "balanced"


def test_build_prompt_config_uses_sales_agent_fields() -> None:
    agent = SimpleNamespace(
        agent_name="Avery",
        company_name="Acme Inc",
        contact_email="sales@acme.com",
        conversation_control_mode="directive",
        calendar_link="https://cal.example.com/acme",
        pricing_summary="Usage-based pricing",
        features="- AI copilots\n- Live demos",
    )

    config = build_prompt_config(agent, organization_name="Ignored")

    assert config.agent_name == "Avery"
    assert config.company_name == "Ignored"
    assert config.contact_email == "sales@acme.com"
    assert config.conversation_control_mode == "directive"
    assert config.calendar_link == "https://cal.example.com/acme"
    assert config.pricing_summary == "Usage-based pricing"
    assert config.features == "- AI copilots\n- Live demos"


def test_normalize_conversation_control_mode_trims_and_lowercases() -> None:
    assert normalize_conversation_control_mode(" Directive ") == "directive"


def test_normalize_conversation_control_mode_warns_and_defaults_for_invalid_value(caplog) -> None:
    with caplog.at_level("WARNING"):
        value = normalize_conversation_control_mode("sideways")

    assert value == "balanced"
    assert "Invalid conversation_control_mode" in caplog.text


def test_get_content_strategy_note_reflects_enabled_resources() -> None:
    agent = SimpleNamespace(use_active_deck=True, use_all_videos=True)
    note = get_content_strategy_note(agent)

    assert "active presentation deck" in note
    assert "all organization videos" in note


def test_get_content_strategy_note_empty_when_no_resources() -> None:
    agent = SimpleNamespace(use_active_deck=False, use_all_videos=False)

    assert get_content_strategy_note(agent) == ""


def test_build_visitor_company_section_includes_research_context() -> None:
    context = VisitorCompanyContext(
        company_name="Acme",
        what_they_do="Workflow software",
        who_they_sell_to="B2B teams",
        industry="SaaS",
        primary_users="CS reps",
        product_type="SaaS application",
        domain="acme.com",
        research_successful=True,
    )

    section = build_visitor_company_section(context)

    assert "## VISITOR'S COMPANY" in section
    assert "**Company:** Acme" in section
    assert "**What they do:** Workflow software" in section
    assert "**Primary users:** CS reps" in section


def test_build_visitor_company_section_empty_when_research_unsuccessful() -> None:
    context = VisitorCompanyContext(
        company_name="Acme",
        what_they_do="Workflow software",
        who_they_sell_to="B2B teams",
        industry="SaaS",
        domain="acme.com",
        research_successful=False,
    )

    assert build_visitor_company_section(context) == ""


def test_build_prompt_from_langfuse_or_local_uses_langfuse_when_available(monkeypatch) -> None:
    def _fake_get_individual_prompt(prompt_name, **_kwargs):
        if prompt_name == "get_hobbes_proprietary_section":
            return "LANGFUSE_HOBBES", object()
        if prompt_name == "get_tools_action_policy_section":
            return "LANGFUSE_TOOLS", object()
        raise AssertionError(f"unexpected prompt lookup: {prompt_name}")

    monkeypatch.setattr(
        "voice_pipeline.services.sales_agent_service.is_langfuse_available",
        lambda: True,
    )
    monkeypatch.setattr(
        "voice_pipeline.services.sales_agent_service.get_individual_prompt",
        _fake_get_individual_prompt,
    )
    monkeypatch.setattr(
        "voice_pipeline.services.sales_agent_service.build_company_editable_prompt_block",
        lambda *_args, **_kwargs: "COMPANY_BLOCK",
    )

    prompt, obj = build_prompt_from_langfuse_or_local(None, "Acme", use_langfuse=True)

    assert prompt == "LANGFUSE_HOBBES\n\nCOMPANY_BLOCK\n\nLANGFUSE_TOOLS"
    assert obj is not None


def test_build_prompt_from_langfuse_or_local_falls_back_to_local(monkeypatch) -> None:
    monkeypatch.setattr(
        "voice_pipeline.services.sales_agent_service.is_langfuse_available",
        lambda: False,
    )
    monkeypatch.setattr(
        "voice_pipeline.services.sales_agent_service.build_hobbes_proprietary_prompt_block",
        lambda *_args, **_kwargs: "LOCAL_HOBBES",
    )
    monkeypatch.setattr(
        "voice_pipeline.services.sales_agent_service.build_company_editable_prompt_block",
        lambda *_args, **_kwargs: "LOCAL_COMPANY",
    )
    monkeypatch.setattr(
        "voice_pipeline.services.sales_agent_service.build_tools_policy_prompt_block",
        lambda *_args, **_kwargs: "LOCAL_TOOLS",
    )

    prompt, obj = build_prompt_from_langfuse_or_local(None, "Acme", use_langfuse=True)

    assert prompt == "LOCAL_HOBBES\n\nLOCAL_COMPANY\n\nLOCAL_TOOLS"
    assert obj is None


@pytest.mark.asyncio
async def test_get_sales_agent_for_org_returns_none_for_invalid_uuid() -> None:
    assert await get_sales_agent_for_org("not-a-uuid") is None


@pytest.mark.asyncio
async def test_get_sales_agent_for_org_returns_none_for_inactive_agent(monkeypatch) -> None:
    class _FakeRepo:
        def __init__(self, _session) -> None:
            pass

        async def get_by_organization_id(self, _org_uuid):
            return SimpleNamespace(is_active=False)

    class _FakeSessionCtx:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, exc_type, exc, tb):
            return False

    monkeypatch.setattr(
        "voice_pipeline.services.sales_agent_service.get_postgres_read_session",
        lambda: _FakeSessionCtx(),
    )
    monkeypatch.setattr(
        "voice_pipeline.services.sales_agent_service.SalesAgentRepository",
        _FakeRepo,
    )

    result = await get_sales_agent_for_org(str(uuid.uuid4()))

    assert result is None


@pytest.mark.asyncio
async def test_get_sales_agent_for_org_returns_active_agent(monkeypatch) -> None:
    active_agent = SimpleNamespace(is_active=True, agent_name="Avery")

    class _FakeRepo:
        def __init__(self, _session) -> None:
            pass

        async def get_by_organization_id(self, _org_uuid):
            return active_agent

    class _FakeSessionCtx:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, exc_type, exc, tb):
            return False

    monkeypatch.setattr(
        "voice_pipeline.services.sales_agent_service.get_postgres_read_session",
        lambda: _FakeSessionCtx(),
    )
    monkeypatch.setattr(
        "voice_pipeline.services.sales_agent_service.SalesAgentRepository",
        _FakeRepo,
    )

    result = await get_sales_agent_for_org(str(uuid.uuid4()))

    assert result is active_agent


@pytest.mark.asyncio
async def test_get_sales_agent_for_org_returns_none_on_repo_error(monkeypatch) -> None:
    class _FakeRepo:
        def __init__(self, _session) -> None:
            pass

        async def get_by_organization_id(self, _org_uuid):
            raise RuntimeError("db unavailable")

    class _FakeSessionCtx:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, exc_type, exc, tb):
            return False

    monkeypatch.setattr(
        "voice_pipeline.services.sales_agent_service.get_postgres_read_session",
        lambda: _FakeSessionCtx(),
    )
    monkeypatch.setattr(
        "voice_pipeline.services.sales_agent_service.SalesAgentRepository",
        _FakeRepo,
    )

    result = await get_sales_agent_for_org(str(uuid.uuid4()))

    assert result is None



def test_build_prompt_from_langfuse_or_local_falls_back_when_compiled_empty(monkeypatch) -> None:
    monkeypatch.setattr(
        "voice_pipeline.services.sales_agent_service.is_langfuse_available",
        lambda: True,
    )
    monkeypatch.setattr(
        "voice_pipeline.services.sales_agent_service.get_individual_prompt",
        lambda *_args, **_kwargs: ("", object()),
    )
    monkeypatch.setattr(
        "voice_pipeline.services.sales_agent_service.build_hobbes_proprietary_prompt_block",
        lambda *_args, **_kwargs: "LOCAL_HOBBES_EMPTY",
    )
    monkeypatch.setattr(
        "voice_pipeline.services.sales_agent_service.build_company_editable_prompt_block",
        lambda *_args, **_kwargs: "LOCAL_COMPANY_EMPTY",
    )
    monkeypatch.setattr(
        "voice_pipeline.services.sales_agent_service.build_tools_policy_prompt_block",
        lambda *_args, **_kwargs: "LOCAL_TOOLS_EMPTY",
    )

    prompt, obj = build_prompt_from_langfuse_or_local(None, "Acme", use_langfuse=True)

    assert prompt == "LOCAL_HOBBES_EMPTY\n\nLOCAL_COMPANY_EMPTY\n\nLOCAL_TOOLS_EMPTY"
    assert obj is None


def test_build_prompt_from_langfuse_or_local_falls_back_on_langfuse_error(monkeypatch) -> None:
    monkeypatch.setattr(
        "voice_pipeline.services.sales_agent_service.is_langfuse_available",
        lambda: True,
    )

    def _raise(**_kwargs):
        raise RuntimeError("langfuse unavailable")

    monkeypatch.setattr(
        "voice_pipeline.services.sales_agent_service.get_individual_prompt",
        _raise,
    )
    monkeypatch.setattr(
        "voice_pipeline.services.sales_agent_service.build_hobbes_proprietary_prompt_block",
        lambda *_args, **_kwargs: "LOCAL_HOBBES_ERROR",
    )
    monkeypatch.setattr(
        "voice_pipeline.services.sales_agent_service.build_company_editable_prompt_block",
        lambda *_args, **_kwargs: "LOCAL_COMPANY_ERROR",
    )
    monkeypatch.setattr(
        "voice_pipeline.services.sales_agent_service.build_tools_policy_prompt_block",
        lambda *_args, **_kwargs: "LOCAL_TOOLS_ERROR",
    )

    prompt, obj = build_prompt_from_langfuse_or_local(None, "Acme", use_langfuse=True)

    assert prompt == "LOCAL_HOBBES_ERROR\n\nLOCAL_COMPANY_ERROR\n\nLOCAL_TOOLS_ERROR"
    assert obj is None
