"""
Unit tests for the Lead Qualification Agent.

Tests the agent logic using mocked Gemini responses — no API key needed.
Also tests edge cases, fallback behaviour, and the Pydantic schema.

Run with:
    cd backend
    python -m pytest tests/phone/services/test_lead_qualification_agent.py -v
"""

import json
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from voice_pipeline.services.evaluation.lead_qualification_agent import (
    LeadQualificationAgent,
    LeadQualificationResult,
)


# ─────────────────────────────────────────────────────────────────────────────
# Fixtures
# ─────────────────────────────────────────────────────────────────────────────

QUALIFIED_RESPONSE = json.dumps({
    "qualification_status": "qualified",
    "qualification_reason": "Prospect expressed clear need for onboarding automation and asked about pricing.",
    "buying_intent": "high",
    "has_expressed_need": True,
    "is_decision_maker": True,
    "confidence": 0.92,
})

UNQUALIFIED_RESPONSE = json.dumps({
    "qualification_status": "unqualified",
    "qualification_reason": "Prospect is a competitor doing competitive research with no buying intent.",
    "buying_intent": "low",
    "has_expressed_need": False,
    "is_decision_maker": False,
    "confidence": 0.88,
})

UNKNOWN_RESPONSE = json.dumps({
    "qualification_status": "unknown",
    "qualification_reason": "Conversation too brief to determine qualification status.",
    "buying_intent": "low",
    "has_expressed_need": False,
    "is_decision_maker": None,
    "confidence": 0.3,
})

SAMPLE_TRANSCRIPT = (
    "User: Hi, I'm interested in your product.\n"
    "Assistant: Welcome! How can I help?\n\n"
    "User: We need better onboarding for our SaaS customers.\n"
    "Assistant: Let me show you how our platform works."
)


def _make_mock_response(text: str):
    """Create a mock Gemini response object."""
    mock_resp = MagicMock()
    mock_resp.text = text
    return mock_resp


# ─────────────────────────────────────────────────────────────────────────────
# Schema Tests
# ─────────────────────────────────────────────────────────────────────────────


class TestLeadQualificationResult:
    """Test the Pydantic model validates correctly."""

    def test_valid_qualified(self):
        result = LeadQualificationResult.model_validate_json(QUALIFIED_RESPONSE)
        assert result.qualification_status == "qualified"
        assert result.buying_intent == "high"
        assert result.has_expressed_need is True
        assert result.confidence >= 0.0

    def test_valid_unqualified(self):
        result = LeadQualificationResult.model_validate_json(UNQUALIFIED_RESPONSE)
        assert result.qualification_status == "unqualified"

    def test_valid_unknown(self):
        result = LeadQualificationResult.model_validate_json(UNKNOWN_RESPONSE)
        assert result.qualification_status == "unknown"
        assert result.is_decision_maker is None

    def test_confidence_bounds(self):
        with pytest.raises(Exception):
            LeadQualificationResult(
                qualification_status="qualified",
                qualification_reason="test",
                buying_intent="high",
                has_expressed_need=True,
                confidence=1.5,  # Out of range
            )


# ─────────────────────────────────────────────────────────────────────────────
# Agent Tests (Mocked Gemini)
# ─────────────────────────────────────────────────────────────────────────────


class TestLeadQualificationAgent:
    """Test the agent with mocked Gemini responses."""

    @pytest.fixture
    def mock_agent(self):
        """Create an agent with a mocked Gemini client."""
        agent = LeadQualificationAgent.__new__(LeadQualificationAgent)
        agent.model = "gemini-2.5-flash"
        agent.api_key = "test-key"

        # Build a mock client with async generate_content
        mock_client = MagicMock()
        mock_aio = MagicMock()
        mock_models = MagicMock()
        mock_client.aio = mock_aio
        mock_aio.models = mock_models
        mock_models.generate_content = AsyncMock()

        agent.client = mock_client
        return agent, mock_models

    @pytest.mark.asyncio
    async def test_qualified_lead(self, mock_agent):
        agent, mock_models = mock_agent
        mock_models.generate_content.return_value = _make_mock_response(QUALIFIED_RESPONSE)

        result = await agent.qualify(
            transcript=SAMPLE_TRANSCRIPT,
            duration_seconds=300,
            num_turns=8,
        )

        assert result.qualification_status == "qualified"
        assert result.buying_intent == "high"
        assert result.confidence > 0.5
        mock_models.generate_content.assert_called_once()

    @pytest.mark.asyncio
    async def test_unqualified_lead(self, mock_agent):
        agent, mock_models = mock_agent
        mock_models.generate_content.return_value = _make_mock_response(UNQUALIFIED_RESPONSE)

        result = await agent.qualify(
            transcript=SAMPLE_TRANSCRIPT,
            duration_seconds=120,
            num_turns=4,
        )

        assert result.qualification_status == "unqualified"
        assert result.has_expressed_need is False

    @pytest.mark.asyncio
    async def test_unknown_lead(self, mock_agent):
        agent, mock_models = mock_agent
        mock_models.generate_content.return_value = _make_mock_response(UNKNOWN_RESPONSE)

        result = await agent.qualify(
            transcript="User: Hello\nAssistant: Hi!",
            duration_seconds=15,
            num_turns=1,
        )

        assert result.qualification_status == "unknown"

    @pytest.mark.asyncio
    async def test_prefers_parsed_result_when_text_is_truncated(self, mock_agent):
        agent, mock_models = mock_agent
        mock_resp = MagicMock()
        mock_resp.text = QUALIFIED_RESPONSE[:-5]
        mock_resp.parsed = LeadQualificationResult.model_validate_json(QUALIFIED_RESPONSE)
        mock_models.generate_content.return_value = mock_resp

        result = await agent.qualify(
            transcript=SAMPLE_TRANSCRIPT,
            duration_seconds=300,
            num_turns=8,
        )

        assert result.qualification_status == "qualified"
        assert result.buying_intent == "high"

    @pytest.mark.asyncio
    async def test_retries_once_on_invalid_json_response(self, mock_agent):
        agent, mock_models = mock_agent
        mock_models.generate_content.side_effect = [
            _make_mock_response(QUALIFIED_RESPONSE[:-8]),
            _make_mock_response(QUALIFIED_RESPONSE),
        ]

        result = await agent.qualify(
            transcript=SAMPLE_TRANSCRIPT,
            duration_seconds=300,
            num_turns=8,
        )

        assert result.qualification_status == "qualified"
        assert mock_models.generate_content.await_count == 2

    @pytest.mark.asyncio
    async def test_empty_transcript_fallback(self, mock_agent):
        agent, mock_models = mock_agent

        result = await agent.qualify(transcript="", duration_seconds=0, num_turns=0)

        assert result.qualification_status == "unknown"
        assert result.confidence == 0.0
        # Should NOT call Gemini for empty transcript
        mock_models.generate_content.assert_not_called()

    @pytest.mark.asyncio
    async def test_no_client_fallback(self):
        agent = LeadQualificationAgent.__new__(LeadQualificationAgent)
        agent.client = None
        agent.model = "gemini-2.5-flash"

        result = await agent.qualify(
            transcript=SAMPLE_TRANSCRIPT,
            duration_seconds=300,
            num_turns=8,
        )

        assert result.qualification_status == "unknown"
        assert "No AI client" in result.qualification_reason

    @pytest.mark.asyncio
    async def test_gemini_error_fallback(self, mock_agent):
        agent, mock_models = mock_agent
        mock_models.generate_content.side_effect = RuntimeError("API quota exceeded")

        result = await agent.qualify(
            transcript=SAMPLE_TRANSCRIPT,
            duration_seconds=300,
            num_turns=8,
        )

        assert result.qualification_status == "unknown"
        assert result.confidence == 0.0
        assert "error" in result.qualification_reason.lower()

    @pytest.mark.asyncio
    async def test_empty_gemini_response_fallback(self, mock_agent):
        agent, mock_models = mock_agent
        mock_resp = MagicMock()
        mock_resp.text = ""
        mock_models.generate_content.return_value = mock_resp

        result = await agent.qualify(
            transcript=SAMPLE_TRANSCRIPT,
            duration_seconds=300,
            num_turns=8,
        )

        assert result.qualification_status == "unknown"

    @pytest.mark.asyncio
    async def test_tag_format(self, mock_agent):
        """Verify the tag string is correctly formatted for Langfuse."""
        agent, mock_models = mock_agent
        mock_models.generate_content.return_value = _make_mock_response(QUALIFIED_RESPONSE)

        result = await agent.qualify(
            transcript=SAMPLE_TRANSCRIPT,
            duration_seconds=300,
            num_turns=8,
        )

        tag = f"qualification:{result.qualification_status}"
        assert tag == "qualification:qualified"
        assert ":" in tag  # Namespaced format


# ─────────────────────────────────────────────────────────────────────────────
# Langfuse Service Integration Tests (tags parameter)
# ─────────────────────────────────────────────────────────────────────────────


class TestEndConversationTraceTags:
    """Test that end_conversation_trace correctly passes tags via update_trace."""

    @patch("services.langfuse_service._get_langfuse")
    def test_tags_passed_to_update_trace(self, mock_get_langfuse):
        from services.langfuse_service import end_conversation_trace, ConversationTrace
        import time

        # Build a minimal ConversationTrace
        mock_span = MagicMock()
        mock_langfuse = MagicMock()
        mock_get_langfuse.return_value = mock_langfuse

        trace = ConversationTrace(
            root_span=mock_span,
            langfuse_client=mock_langfuse,
            session_id="test-session",
        )

        end_conversation_trace(
            trace=trace,
            status="completed",
            tags=["qualification:qualified"],
        )

        # Tags should be passed via update_trace (trace-level), NOT update (span-level)
        mock_span.update_trace.assert_called_once_with(tags=["qualification:qualified"])
        # update() should NOT contain tags
        update_call = mock_span.update.call_args
        assert "tags" not in update_call.kwargs

    @patch("services.langfuse_service._get_langfuse")
    def test_no_tags_when_none(self, mock_get_langfuse):
        from services.langfuse_service import end_conversation_trace, ConversationTrace

        mock_span = MagicMock()
        mock_langfuse = MagicMock()
        mock_get_langfuse.return_value = mock_langfuse

        trace = ConversationTrace(
            root_span=mock_span,
            langfuse_client=mock_langfuse,
            session_id="test-session",
        )

        end_conversation_trace(
            trace=trace,
            status="completed",
            tags=None,
        )

        # update_trace should NOT be called when tags=None
        mock_span.update_trace.assert_not_called()
        # update() should also not contain tags
        update_call = mock_span.update.call_args
        assert "tags" not in update_call.kwargs

    @patch("services.langfuse_service._schedule_trace_background_scoring")
    @patch("services.langfuse_service._resolve_trace_id_for_conversation", return_value="trace_123")
    @patch("services.langfuse_service._get_langfuse")
    def test_background_scoring_scheduled_when_trace_id_present(
        self,
        mock_get_langfuse,
        _mock_resolve_trace_id,
        mock_schedule_background,
    ):
        from services.langfuse_service import end_conversation_trace, ConversationTrace

        mock_span = MagicMock()
        mock_langfuse = MagicMock()
        mock_get_langfuse.return_value = mock_langfuse

        trace = ConversationTrace(
            root_span=mock_span,
            langfuse_client=mock_langfuse,
            session_id="test-session",
            metadata={"organization_id": "org-from-trace"},
        )

        end_conversation_trace(
            trace=trace,
            status="completed",
            additional_metadata={"organization_id": "org-from-additional"},
        )

        mock_schedule_background.assert_called_once()
        kwargs = mock_schedule_background.call_args.kwargs
        assert kwargs["trace_id"] == "trace_123"
        assert kwargs["organization_id"] == "org-from-additional"
        assert kwargs["transcript_text"] == ""
        assert kwargs["input_vars"]["session_id"] == "test-session"

    @patch("services.langfuse_service._schedule_trace_background_scoring")
    @patch("services.langfuse_service._resolve_trace_id_for_conversation", return_value=None)
    @patch("services.langfuse_service._get_langfuse")
    def test_background_scoring_skipped_when_trace_id_missing(
        self,
        mock_get_langfuse,
        _mock_resolve_trace_id,
        mock_schedule_background,
    ):
        from services.langfuse_service import end_conversation_trace, ConversationTrace

        mock_span = MagicMock()
        mock_langfuse = MagicMock()
        mock_get_langfuse.return_value = mock_langfuse

        trace = ConversationTrace(
            root_span=mock_span,
            langfuse_client=mock_langfuse,
            session_id="test-session",
        )

        end_conversation_trace(
            trace=trace,
            status="completed",
        )

        mock_schedule_background.assert_not_called()


class TestSessionSummaryLangfuseProjection:
    """Test DB-summary marker projection to Langfuse scores."""

    @patch("services.langfuse_service._get_langfuse")
    def test_sync_summary_creates_markers_for_trace_id(self, mock_get_langfuse):
        from services.langfuse_service import sync_session_summary_classification_to_langfuse

        mock_langfuse = MagicMock()
        mock_langfuse.create_score = MagicMock()
        mock_get_langfuse.return_value = mock_langfuse

        result = sync_session_summary_classification_to_langfuse(
            session_recording_id="session-123",
            organization_id="org-123",
            trace_id="trace-123",
            summary_version=1,
            qualification_reason="Qualified due to clear use case",
            classification={
                "qualification_status": "qualified",
                "effective_qualification_status": "qualified",
                "booked_status": "booked",
                "session_status": "active",
                "buying_intent": "high",
                "engagement_level": "engaged",
            },
        )

        assert result["success"] is True
        assert result["trace_id"] == "trace-123"
        assert result["scores_created"] >= 4

        marker_names = [call.kwargs["name"] for call in mock_langfuse.create_score.call_args_list]
        assert "session_summary.version" in marker_names
        assert "session_summary.qualification_status" in marker_names
        assert "session_summary.booked_status" in marker_names
        assert "session_summary.session_status" in marker_names

    @patch("services.langfuse_service._find_trace_id_by_session_recording_id", return_value="trace-from-lookup")
    @patch("services.langfuse_service._get_langfuse")
    def test_sync_summary_resolves_trace_id_from_session_recording(
        self,
        mock_get_langfuse,
        _mock_find_trace,
    ):
        from services.langfuse_service import sync_session_summary_classification_to_langfuse

        mock_langfuse = MagicMock()
        mock_langfuse.create_score = MagicMock()
        mock_get_langfuse.return_value = mock_langfuse

        result = sync_session_summary_classification_to_langfuse(
            session_recording_id="session-lookup",
            organization_id="org-123",
            trace_id=None,
            classification={
                "qualification_status": "unknown",
                "effective_qualification_status": "unknown",
                "booked_status": "not_booked",
                "session_status": "inactive",
            },
        )

        assert result["success"] is True
        assert result["trace_id"] == "trace-from-lookup"
        assert mock_langfuse.create_score.called
