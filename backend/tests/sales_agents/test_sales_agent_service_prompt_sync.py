from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4
from datetime import datetime, timezone

import pytest

from sales_agents.schemas import SalesAgentUpdate, VoiceSettings
from sales_agents.service import SalesAgentService


pytestmark = pytest.mark.unit


class _FakeSession:
    async def commit(self) -> None:
        return None


class _FakeSalesAgentRepo:
    def __init__(self, agent):
        self.agent = agent
        self.update_calls = []

    async def get_by_organization_id(self, _organization_id):
        return self.agent

    async def get_by_demo_slug(self, _demo_slug):
        return None

    async def update_agent(self, agent_id, **kwargs):
        assert agent_id == self.agent.id
        self.update_calls.append(kwargs)
        for key, value in kwargs.items():
            setattr(self.agent, key, value)
        return self.agent


class _FakeOrganizationRepo:
    async def get_by_id(self, _organization_id):
        return SimpleNamespace(name="Acme")


def _build_service(agent):
    service = SalesAgentService.__new__(SalesAgentService)
    service.session = _FakeSession()
    service.sales_agent_repo = _FakeSalesAgentRepo(agent)
    service.organization_repo = _FakeOrganizationRepo()
    service.org_member_repo = None
    service._verify_org_access = AsyncMock(return_value=True)
    service._record_voice_revision = AsyncMock()
    service._sync_prompt_snapshot_best_effort = AsyncMock()
    return service


def _build_agent():
    return SimpleNamespace(
        id=uuid4(),
        organization_id=uuid4(),
        created_by_user_id=uuid4(),
        name="Acme AI Sales Agent",
        description=None,
        is_active=True,
        voice_settings=None,
        conversation_control_mode="balanced",
        tone="professional",
        response_style="detailed",
        language="en",
        use_active_deck=True,
        use_all_videos=True,
        use_documentation=False,
        documentation_instructions=None,
        agent_name="Ava",
        company_name="Acme",
        contact_email="team@acme.com",
        calendar_link=None,
        pricing_summary=None,
        pricing_disclosure_status=None,
        competitor_positioning=None,
        icp_criteria=None,
        features=None,
        use_cases=None,
        partners=None,
        clients=None,
        privacy_compliance=None,
        suggestion_instructions=None,
        company_prompt_body="## DISCOVERY FRAMEWORK\n\nAsk about workflow first.",
        tools_policy_prompt="## DEMO ROUTING\n\nPrefer dashboard tour first.",
        lead_capture_name="hidden",
        lead_capture_email="required",
        lead_capture_phone="hidden",
        lead_capture_business="hidden",
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
    )


@pytest.mark.asyncio
async def test_voice_only_update_does_not_sync_prompt_snapshot():
    agent = _build_agent()
    service = _build_service(agent)

    await service.update_agent(
        organization_id=agent.organization_id,
        user_id=uuid4(),
        request=SalesAgentUpdate(
            voice_settings=VoiceSettings(voice_id="voice-123", speed=0.9, emotion="confident"),
        ),
    )

    service._sync_prompt_snapshot_best_effort.assert_not_awaited()
    service._record_voice_revision.assert_awaited_once()


@pytest.mark.asyncio
async def test_conversation_control_mode_update_syncs_prompt_snapshot():
    agent = _build_agent()
    service = _build_service(agent)

    await service.update_agent(
        organization_id=agent.organization_id,
        user_id=uuid4(),
        request=SalesAgentUpdate(
            conversation_control_mode="directive",
        ),
    )

    service._sync_prompt_snapshot_best_effort.assert_awaited_once()


@pytest.mark.asyncio
async def test_company_prompt_body_update_syncs_prompt_snapshot():
    agent = _build_agent()
    service = _build_service(agent)

    await service.update_agent(
        organization_id=agent.organization_id,
        user_id=uuid4(),
        request=SalesAgentUpdate(
            company_prompt_body="## OPENING\n\nUse this new opening.",
        ),
    )

    assert service.sales_agent_repo.update_calls == [
        {
            "company_prompt_body": "## OPENING\n\nUse this new opening.",
            "voice_settings": None,
        }
    ]
    service._sync_prompt_snapshot_best_effort.assert_awaited_once()


@pytest.mark.asyncio
async def test_tools_policy_update_syncs_prompt_snapshot():
    agent = _build_agent()
    service = _build_service(agent)

    await service.update_agent(
        organization_id=agent.organization_id,
        user_id=uuid4(),
        request=SalesAgentUpdate(
            tools_policy_prompt="## DEMO ROUTING\n\nUse docs after the intro clip.",
        ),
    )

    assert service.sales_agent_repo.update_calls == [
        {
            "tools_policy_prompt": "## DEMO ROUTING\n\nUse docs after the intro clip.",
            "voice_settings": None,
        }
    ]
    service._sync_prompt_snapshot_best_effort.assert_awaited_once()


@pytest.mark.asyncio
async def test_use_documentation_update_syncs_prompt_snapshot():
    agent = _build_agent()
    service = _build_service(agent)

    await service.update_agent(
        organization_id=agent.organization_id,
        user_id=uuid4(),
        request=SalesAgentUpdate(
            use_documentation=True,
        ),
    )

    assert service.sales_agent_repo.update_calls == [
        {
            "use_documentation": True,
            "voice_settings": None,
        }
    ]
    service._sync_prompt_snapshot_best_effort.assert_awaited_once()


@pytest.mark.asyncio
async def test_suggestion_instructions_update_does_not_sync_prompt_snapshot():
    agent = _build_agent()
    service = _build_service(agent)

    await service.update_agent(
        organization_id=agent.organization_id,
        user_id=uuid4(),
        request=SalesAgentUpdate(
            suggestion_instructions="Keep one chip focused on ROI and avoid pricing unless asked.",
        ),
    )

    assert service.sales_agent_repo.update_calls == [
        {
            "suggestion_instructions": "Keep one chip focused on ROI and avoid pricing unless asked.",
            "voice_settings": None,
        }
    ]
    service._sync_prompt_snapshot_best_effort.assert_not_awaited()


@pytest.mark.asyncio
async def test_prompt_section_fields_are_ignored_on_public_update():
    agent = _build_agent()
    service = _build_service(agent)

    await service.update_agent(
        organization_id=agent.organization_id,
        user_id=uuid4(),
        request=SalesAgentUpdate(
            pricing_summary="Usage-based pricing with annual discounts",
        ),
    )

    assert service.sales_agent_repo.update_calls == []
    service._sync_prompt_snapshot_best_effort.assert_not_awaited()
    service._record_voice_revision.assert_not_awaited()
