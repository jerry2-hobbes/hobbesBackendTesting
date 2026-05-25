from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

pytest.importorskip("pipecat", reason="pipecat is an optional voice dependency")

from pipecat.frames.frames import LLMMessagesAppendFrame

from voice_pipeline.audio.pipecat_voice_agent import PipecatVoiceAgent
from voice_pipeline.core.models import (
    PhoneCallSession,
    PhoneCallStatus,
    PresentationDeck,
    PresentationSlide,
    VisitorCompanyContext,
)

pytestmark = pytest.mark.unit


class _FakeAgentManager:
    async def register_media_agent(self, *_args, **_kwargs):
        return None

    async def unregister_media_agent(self, *_args, **_kwargs):
        return None


class _FakePipelineTask:
    def __init__(self) -> None:
        self.frames_calls: list[list] = []

    async def queue_frames(self, frames):
        self.frames_calls.append(frames)


def _build_agent(session: PhoneCallSession, websocket) -> PipecatVoiceAgent:
    return PipecatVoiceAgent(
        websocket=websocket,
        session=session,
        agent_manager=_FakeAgentManager(),
        serializer=None,
    )


def _build_context(company_name: str = "Acme") -> VisitorCompanyContext:
    return VisitorCompanyContext(
        company_name=company_name,
        what_they_do="Workflow automation",
        who_they_sell_to="Revenue teams",
        industry="SaaS",
        domain="acme.com",
        research_successful=True,
    )


@pytest.mark.asyncio
async def test_send_welcome_greeting_browser_queues_prompt(fake_websocket) -> None:
    session = PhoneCallSession(
        call_id=uuid.uuid4(),
        organization_id=str(uuid.uuid4()),
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={"channel": "browser"},
    )
    agent = _build_agent(session, fake_websocket)
    task = _FakePipelineTask()
    agent._pipeline_task = task
    agent._user_input_capture = SimpleNamespace(
        _pending_suggestion_generation=False,
        _suggestion_request_id=0,
    )

    await agent._send_welcome_greeting()

    assert agent._welcome_prompt_sent is True
    assert agent._user_input_capture._pending_suggestion_generation is True
    assert agent._user_input_capture._suggestion_request_id == 1
    assert len(task.frames_calls) == 1
    frame = task.frames_calls[0][0]
    assert isinstance(frame, LLMMessagesAppendFrame)
    assert "Open the conversation following the system prompt's opening guidance." in frame.messages[0]["content"]
    assert "Keep it to one short natural opening turn." in frame.messages[0]["content"]


@pytest.mark.asyncio
async def test_send_welcome_greeting_includes_real_company_context(fake_websocket) -> None:
    session = PhoneCallSession(
        call_id=uuid.uuid4(),
        organization_id=str(uuid.uuid4()),
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={"channel": "browser"},
    )
    agent = _build_agent(session, fake_websocket)
    task = _FakePipelineTask()
    agent._pipeline_task = task
    await agent._send_welcome_greeting(company_context=_build_context("Acme"))

    frame = task.frames_calls[0][0]
    content = frame.messages[0]["content"]
    assert "Open the conversation following the system prompt's opening guidance." in content
    assert "- Company: Acme" in content
    assert "- What they do: Workflow automation" in content
    assert "Do not repeat the company profile back verbatim" in content


@pytest.mark.asyncio
async def test_send_welcome_greeting_skips_placeholder_company_context(fake_websocket) -> None:
    session = PhoneCallSession(
        call_id=uuid.uuid4(),
        organization_id=str(uuid.uuid4()),
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={"channel": "browser"},
    )
    agent = _build_agent(session, fake_websocket)
    task = _FakePipelineTask()
    agent._pipeline_task = task
    await agent._send_welcome_greeting(company_context=_build_context("Not specified"))

    frame = task.frames_calls[0][0]
    content = frame.messages[0]["content"]
    assert "Open the conversation following the system prompt's opening guidance." in content
    assert "Important context about the visitor's company" not in content


@pytest.mark.asyncio
async def test_send_welcome_greeting_resets_flag_on_queue_error(fake_websocket) -> None:
    session = PhoneCallSession(
        call_id=uuid.uuid4(),
        organization_id=str(uuid.uuid4()),
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={"channel": "browser"},
    )
    agent = _build_agent(session, fake_websocket)
    task = _FakePipelineTask()

    async def _raise(*_args, **_kwargs):
        raise RuntimeError("queue failed")

    task.queue_frames = _raise  # type: ignore[assignment]
    agent._pipeline_task = task

    await agent._send_welcome_greeting()

    assert agent._welcome_prompt_sent is False


@pytest.mark.asyncio
async def test_inject_company_context_updates_state_and_calls_greeting(fake_websocket) -> None:
    session = PhoneCallSession(
        call_id=uuid.uuid4(),
        organization_id=str(uuid.uuid4()),
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={"channel": "browser"},
    )
    agent = _build_agent(session, fake_websocket)
    agent._waiting_for_context = True
    agent._send_welcome_greeting = AsyncMock()

    await agent.inject_company_context(_build_context("Acme"))

    assert agent._waiting_for_context is False
    assert agent._session.visitor_company_context is not None
    agent._send_welcome_greeting.assert_awaited_once()


@pytest.mark.asyncio
async def test_inject_company_context_noop_when_not_waiting(fake_websocket) -> None:
    session = PhoneCallSession(
        call_id=uuid.uuid4(),
        organization_id=str(uuid.uuid4()),
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={"channel": "browser"},
    )
    agent = _build_agent(session, fake_websocket)
    agent._waiting_for_context = False
    agent._send_welcome_greeting = AsyncMock()

    await agent.inject_company_context(_build_context("Acme"))

    agent._send_welcome_greeting.assert_not_awaited()


@pytest.mark.asyncio
async def test_skip_research_updates_state_and_calls_generic_greeting(fake_websocket) -> None:
    session = PhoneCallSession(
        call_id=uuid.uuid4(),
        organization_id=str(uuid.uuid4()),
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={"channel": "browser"},
    )
    agent = _build_agent(session, fake_websocket)
    agent._waiting_for_context = True
    agent._send_welcome_greeting = AsyncMock()

    await agent.skip_research()

    assert agent._waiting_for_context is False
    agent._send_welcome_greeting.assert_awaited_once_with(company_context=None)


@pytest.mark.asyncio
async def test_poll_for_context_uses_injected_context(monkeypatch, fake_websocket) -> None:
    session = PhoneCallSession(
        call_id=uuid.uuid4(),
        organization_id=str(uuid.uuid4()),
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={"channel": "browser"},
    )
    agent = _build_agent(session, fake_websocket)
    agent._waiting_for_context = True
    agent.inject_company_context = AsyncMock()

    class _Repo:
        async def get_by_call_id(self, _call_id):
            return SimpleNamespace(
                visitor_company_context=_build_context("Acme"),
                metadata={},
            )

    async def _fast_sleep(_seconds):
        return None

    monkeypatch.setattr("voice_pipeline.audio.pipecat_voice_agent.asyncio.sleep", _fast_sleep)
    monkeypatch.setattr(
        "voice_pipeline.repository.postgres_call_session_repository.PostgresCallSessionRepository",
        _Repo,
    )

    await agent._poll_for_context()

    agent.inject_company_context.assert_awaited_once()


@pytest.mark.asyncio
async def test_poll_for_context_uses_skip_research(monkeypatch, fake_websocket) -> None:
    session = PhoneCallSession(
        call_id=uuid.uuid4(),
        organization_id=str(uuid.uuid4()),
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={"channel": "browser"},
    )
    agent = _build_agent(session, fake_websocket)
    agent._waiting_for_context = True
    agent.skip_research = AsyncMock()

    class _Repo:
        async def get_by_call_id(self, _call_id):
            return SimpleNamespace(
                visitor_company_context=None,
                metadata={"research_skipped": True},
            )

    async def _fast_sleep(_seconds):
        return None

    monkeypatch.setattr("voice_pipeline.audio.pipecat_voice_agent.asyncio.sleep", _fast_sleep)
    monkeypatch.setattr(
        "voice_pipeline.repository.postgres_call_session_repository.PostgresCallSessionRepository",
        _Repo,
    )

    await agent._poll_for_context()

    agent.skip_research.assert_awaited_once()


@pytest.mark.asyncio
async def test_handle_llm_usage_accumulates_token_counts(fake_websocket) -> None:
    session = PhoneCallSession(
        call_id=uuid.uuid4(),
        organization_id=str(uuid.uuid4()),
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={"channel": "browser"},
    )
    agent = _build_agent(session, fake_websocket)

    await agent._handle_llm_usage(12, 34)
    await agent._handle_llm_usage(0, 0)
    await agent._handle_llm_usage(3, 1)

    assert agent._token_usage_prompt == 15
    assert agent._token_usage_completion == 35


@pytest.mark.asyncio
async def test_build_system_instruction_includes_sales_agent_context(monkeypatch, fake_websocket) -> None:
    org_id = str(uuid.uuid4())
    session = PhoneCallSession(
        call_id=uuid.uuid4(),
        organization_id=org_id,
        email="buyer@example.com",
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={"channel": "browser", "organization_id": org_id, "organization_name": "Acme"},
    )
    session.presentation_deck = PresentationDeck(
        organization_id=org_id,
        filename="deck.pptx",
        title="Deck",
        total_slides=1,
        storage_path="decks/deck.pptx",
    )
    session.presentation_slides = [
        PresentationSlide(
            deck_id=session.presentation_deck.deck_id,
            slide_number=1,
            image_url="https://example.com/slide1.png",
            title="Intro",
            content_summary="Intro summary",
            visual_description="Simple intro",
            use_case="overview",
        )
    ]
    session.visitor_company_context = _build_context("Acme")

    agent = _build_agent(session, fake_websocket)
    agent._sales_agent = SimpleNamespace(
        use_documentation=True,
        documentation_instructions="Prefer API reference first.",
        use_active_deck=True,
        use_all_videos=True,
    )

    class _FakeDocsService:
        async def get_documentation_catalog_for_organization(self, _org_uuid):
            return [{"page_id": "p1", "title": "Auth", "path": "auth/overview", "category": "api"}]

        def format_documentation_catalog_for_prompt(self, _catalog, include_quick_reference=False):
            assert include_quick_reference is False
            return "DOC_CATALOG"

    class _FakeVideoSearch:
        async def get_segment_catalog_for_organization(self, _org_uuid):
            return [
                {"segment_id": "seg-1", "label": "Overview", "overview_position": None},
                {"segment_id": None, "label": "invalid"},
            ]

        def format_segment_catalog_for_prompt(self, _segments):
            return "SEGMENT_CATALOG"

    monkeypatch.setattr(
        "voice_pipeline.audio.pipecat_voice_agent.build_prompt_from_langfuse_or_local",
        lambda *_args, **_kwargs: ("BASE_PROMPT", object()),
    )
    monkeypatch.setattr(
        "voice_pipeline.audio.pipecat_voice_agent.build_prompt_config",
        lambda *_args, **_kwargs: SimpleNamespace(),
    )
    monkeypatch.setattr(
        "voice_pipeline.audio.pipecat_voice_agent.build_visitor_company_section",
        lambda *_args, **_kwargs: "\nVISITOR_SECTION",
    )
    monkeypatch.setattr(
        "voice_pipeline.audio.pipecat_voice_agent.render_decks_for_prompt",
        lambda *_args, **_kwargs: "\nPRESENTATION_SECTION",
    )
    monkeypatch.setattr(
        "voice_pipeline.audio.pipecat_voice_agent.get_content_strategy_note",
        lambda *_args, **_kwargs: "\nCONTENT_STRATEGY",
    )
    monkeypatch.setattr(
        "voice_pipeline.services.documentation.service.get_documentation_service",
        lambda: _FakeDocsService(),
    )
    monkeypatch.setattr(
        "voice_pipeline.audio.pipecat_voice_agent.LocalVideoSearchService",
        _FakeVideoSearch,
    )

    instruction = await agent._build_system_instruction()

    assert "BASE_PROMPT" in instruction
    assert "VISITOR_SECTION" in instruction
    assert "PRESENTATION_SECTION" in instruction
    assert "DOC_CATALOG" in instruction
    assert "SEGMENT_CATALOG" in instruction
    assert "CONTENT_STRATEGY" in instruction
    assert "User's Email: buyer@example.com" in instruction
    assert len(agent._documentation_pages) == 1
    assert len(agent._video_segments) == 1


@pytest.mark.asyncio
async def test_cancel_context_poll_cancels_running_task(fake_websocket) -> None:
    session = PhoneCallSession(
        call_id=uuid.uuid4(),
        organization_id=str(uuid.uuid4()),
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={"channel": "browser"},
    )
    agent = _build_agent(session, fake_websocket)

    hold = asyncio.Event()

    async def _sleeper():
        await hold.wait()

    task = asyncio.create_task(_sleeper())
    agent._context_poll_task = task

    agent._cancel_context_poll()

    await asyncio.sleep(0)
    assert task.cancelled() is True
    assert agent._context_poll_task is None


@pytest.mark.asyncio
async def test_run_closes_websocket_when_openai_key_missing(monkeypatch, fake_websocket) -> None:
    session = PhoneCallSession(
        call_id=uuid.uuid4(),
        organization_id=str(uuid.uuid4()),
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={"channel": "browser"},
    )
    agent = _build_agent(session, fake_websocket)
    monkeypatch.setattr(
        "voice_pipeline.audio.pipecat_voice_agent.os.getenv",
        lambda _key, _default=None: None,
    )

    await agent.run()

    assert fake_websocket.closed == [{"code": None, "reason": None}]


@pytest.mark.asyncio
async def test_run_closes_websocket_when_cartesia_key_missing(monkeypatch, fake_websocket) -> None:
    session = PhoneCallSession(
        call_id=uuid.uuid4(),
        organization_id=str(uuid.uuid4()),
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={"channel": "browser"},
    )
    agent = _build_agent(session, fake_websocket)

    def _fake_getenv(key: str, default=None):
        if key == "OPENAI_API_KEY":
            return "openai-key"
        if key == "CARTESIA_API_KEY":
            return None
        return default

    monkeypatch.setattr("voice_pipeline.audio.pipecat_voice_agent.os.getenv", _fake_getenv)

    await agent.run()

    assert fake_websocket.closed == [{"code": None, "reason": None}]


@pytest.mark.asyncio
async def test_run_closes_websocket_when_initialization_fails(fake_websocket) -> None:
    session = PhoneCallSession(
        call_id=uuid.uuid4(),
        organization_id=str(uuid.uuid4()),
        status=PhoneCallStatus.IN_PROGRESS,
        metadata={"channel": "browser"},
    )
    agent = _build_agent(session, fake_websocket)
    agent._prepare_run_bootstrap = AsyncMock(return_value=SimpleNamespace())
    agent._initialize_pipeline_runtime = Mock(side_effect=RuntimeError("boom"))
    agent._run_pipeline = AsyncMock()

    await agent.run()

    assert fake_websocket.closed == [{"code": None, "reason": None}]
    agent._run_pipeline.assert_not_awaited()
