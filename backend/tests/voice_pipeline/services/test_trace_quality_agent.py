"""
Unit tests for the Trace Quality Agent.

Tests the agent logic using mocked Gemini responses — no API key needed.
Also tests edge cases, fallback behaviour, and the Pydantic schema.

Run with:
    cd backend
    python -m pytest tests/phone/services/test_trace_quality_agent.py -v
"""

import json
import pytest
from unittest.mock import AsyncMock, MagicMock

from voice_pipeline.services.evaluation.trace_quality_agent import (
    TraceQualityAgent,
    TraceQualityResult,
)


# ─────────────────────────────────────────────────────────────────────────────
# Fixtures
# ─────────────────────────────────────────────────────────────────────────────

GOLDEN_RESPONSE = json.dumps({
    "quality_tier": "golden",
    "quality_reason": "Deep engagement with multiple features explored and strong prospect context.",
    "engagement_depth": "deep",
    "feature_exploration_count": 5,
    "has_prospect_context": True,
    "confidence": 0.95,
})

SILVER_RESPONSE = json.dumps({
    "quality_tier": "silver",
    "quality_reason": "Moderate engagement with some features explored.",
    "engagement_depth": "moderate",
    "feature_exploration_count": 2,
    "has_prospect_context": True,
    "confidence": 0.80,
})

BRONZE_RESPONSE = json.dumps({
    "quality_tier": "bronze",
    "quality_reason": "Very brief conversation with minimal engagement.",
    "engagement_depth": "shallow",
    "feature_exploration_count": 0,
    "has_prospect_context": False,
    "confidence": 0.90,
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


class TestTraceQualityResult:
    """Test the Pydantic model validates correctly."""

    def test_valid_golden(self):
        result = TraceQualityResult.model_validate_json(GOLDEN_RESPONSE)
        assert result.quality_tier == "golden"
        assert result.engagement_depth == "deep"
        assert result.feature_exploration_count == 5
        assert result.has_prospect_context is True
        assert result.confidence >= 0.0

    def test_valid_silver(self):
        result = TraceQualityResult.model_validate_json(SILVER_RESPONSE)
        assert result.quality_tier == "silver"
        assert result.engagement_depth == "moderate"
        assert result.feature_exploration_count == 2

    def test_valid_bronze(self):
        result = TraceQualityResult.model_validate_json(BRONZE_RESPONSE)
        assert result.quality_tier == "bronze"
        assert result.engagement_depth == "shallow"
        assert result.feature_exploration_count == 0
        assert result.has_prospect_context is False

    def test_confidence_bounds_upper(self):
        with pytest.raises(Exception):
            TraceQualityResult(
                quality_tier="golden",
                quality_reason="test",
                engagement_depth="deep",
                feature_exploration_count=1,
                has_prospect_context=True,
                confidence=1.5,  # Out of range
            )

    def test_confidence_bounds_lower(self):
        with pytest.raises(Exception):
            TraceQualityResult(
                quality_tier="golden",
                quality_reason="test",
                engagement_depth="deep",
                feature_exploration_count=1,
                has_prospect_context=True,
                confidence=-0.1,  # Out of range
            )

    def test_invalid_tier(self):
        with pytest.raises(Exception):
            TraceQualityResult(
                quality_tier="platinum",  # Not a valid tier
                quality_reason="test",
                engagement_depth="deep",
                feature_exploration_count=1,
                has_prospect_context=True,
                confidence=0.5,
            )

    def test_negative_feature_count(self):
        with pytest.raises(Exception):
            TraceQualityResult(
                quality_tier="golden",
                quality_reason="test",
                engagement_depth="deep",
                feature_exploration_count=-1,  # Invalid
                has_prospect_context=True,
                confidence=0.5,
            )


# ─────────────────────────────────────────────────────────────────────────────
# Agent Tests (Mocked Gemini)
# ─────────────────────────────────────────────────────────────────────────────


class TestTraceQualityAgent:
    """Test the agent with mocked Gemini responses."""

    @pytest.fixture
    def mock_agent(self):
        """Create an agent with a mocked Gemini client."""
        agent = TraceQualityAgent.__new__(TraceQualityAgent)
        agent.model = "gemini-2.5-flash"
        agent.api_key = "test-key"

        mock_client = MagicMock()
        mock_aio = MagicMock()
        mock_models = MagicMock()
        mock_client.aio = mock_aio
        mock_aio.models = mock_models
        mock_models.generate_content = AsyncMock()

        agent.client = mock_client
        return agent, mock_models

    @pytest.mark.asyncio
    async def test_golden_grading(self, mock_agent):
        agent, mock_models = mock_agent
        mock_models.generate_content.return_value = _make_mock_response(GOLDEN_RESPONSE)

        result = await agent.grade(
            transcript=SAMPLE_TRANSCRIPT,
            duration_seconds=420,
            num_turns=14,
        )

        assert result.quality_tier == "golden"
        assert result.engagement_depth == "deep"
        assert result.confidence > 0.5
        mock_models.generate_content.assert_called_once()

    @pytest.mark.asyncio
    async def test_silver_grading(self, mock_agent):
        agent, mock_models = mock_agent
        mock_models.generate_content.return_value = _make_mock_response(SILVER_RESPONSE)

        result = await agent.grade(
            transcript=SAMPLE_TRANSCRIPT,
            duration_seconds=150,
            num_turns=6,
        )

        assert result.quality_tier == "silver"
        assert result.engagement_depth == "moderate"

    @pytest.mark.asyncio
    async def test_bronze_grading(self, mock_agent):
        agent, mock_models = mock_agent
        mock_models.generate_content.return_value = _make_mock_response(BRONZE_RESPONSE)

        result = await agent.grade(
            transcript="User: Hello\nAssistant: Hi!",
            duration_seconds=15,
            num_turns=2,
        )

        assert result.quality_tier == "bronze"
        assert result.engagement_depth == "shallow"

    @pytest.mark.asyncio
    async def test_prefers_parsed_result_when_text_is_truncated(self, mock_agent):
        agent, mock_models = mock_agent
        mock_resp = MagicMock()
        mock_resp.text = GOLDEN_RESPONSE[:-5]
        mock_resp.parsed = TraceQualityResult.model_validate_json(GOLDEN_RESPONSE)
        mock_models.generate_content.return_value = mock_resp

        result = await agent.grade(
            transcript=SAMPLE_TRANSCRIPT,
            duration_seconds=420,
            num_turns=14,
        )

        assert result.quality_tier == "golden"
        assert result.engagement_depth == "deep"

    @pytest.mark.asyncio
    async def test_retries_once_on_invalid_json_response(self, mock_agent):
        agent, mock_models = mock_agent
        mock_models.generate_content.side_effect = [
            _make_mock_response(GOLDEN_RESPONSE[:-8]),
            _make_mock_response(GOLDEN_RESPONSE),
        ]

        result = await agent.grade(
            transcript=SAMPLE_TRANSCRIPT,
            duration_seconds=420,
            num_turns=14,
        )

        assert result.quality_tier == "golden"
        assert mock_models.generate_content.await_count == 2

    @pytest.mark.asyncio
    async def test_empty_transcript_fallback(self, mock_agent):
        agent, mock_models = mock_agent

        result = await agent.grade(transcript="", duration_seconds=0, num_turns=0)

        assert result.quality_tier == "bronze"
        assert result.confidence == 0.0
        mock_models.generate_content.assert_not_called()

    @pytest.mark.asyncio
    async def test_whitespace_only_transcript_fallback(self, mock_agent):
        agent, mock_models = mock_agent

        result = await agent.grade(transcript="   \n\n  ", duration_seconds=10, num_turns=0)

        assert result.quality_tier == "bronze"
        assert result.confidence == 0.0
        mock_models.generate_content.assert_not_called()

    @pytest.mark.asyncio
    async def test_no_client_fallback(self):
        agent = TraceQualityAgent.__new__(TraceQualityAgent)
        agent.client = None
        agent.model = "gemini-2.5-flash"

        result = await agent.grade(
            transcript=SAMPLE_TRANSCRIPT,
            duration_seconds=300,
            num_turns=8,
        )

        assert result.quality_tier == "bronze"
        assert "No AI client" in result.quality_reason

    @pytest.mark.asyncio
    async def test_gemini_error_fallback(self, mock_agent):
        agent, mock_models = mock_agent
        mock_models.generate_content.side_effect = RuntimeError("API quota exceeded")

        result = await agent.grade(
            transcript=SAMPLE_TRANSCRIPT,
            duration_seconds=300,
            num_turns=8,
        )

        assert result.quality_tier == "bronze"
        assert result.confidence == 0.0
        assert "error" in result.quality_reason.lower()

    @pytest.mark.asyncio
    async def test_empty_gemini_response_fallback(self, mock_agent):
        agent, mock_models = mock_agent
        mock_resp = MagicMock()
        mock_resp.text = ""
        mock_models.generate_content.return_value = mock_resp

        result = await agent.grade(
            transcript=SAMPLE_TRANSCRIPT,
            duration_seconds=300,
            num_turns=8,
        )

        assert result.quality_tier == "bronze"

    @pytest.mark.asyncio
    async def test_none_gemini_response_fallback(self, mock_agent):
        agent, mock_models = mock_agent
        mock_models.generate_content.return_value = None

        result = await agent.grade(
            transcript=SAMPLE_TRANSCRIPT,
            duration_seconds=300,
            num_turns=8,
        )

        assert result.quality_tier == "bronze"

    @pytest.mark.asyncio
    async def test_tag_format_golden(self, mock_agent):
        """Verify the tag string is correctly formatted for Langfuse."""
        agent, mock_models = mock_agent
        mock_models.generate_content.return_value = _make_mock_response(GOLDEN_RESPONSE)

        result = await agent.grade(
            transcript=SAMPLE_TRANSCRIPT,
            duration_seconds=420,
            num_turns=14,
        )

        tag = f"trace_quality:{result.quality_tier}"
        assert tag == "trace_quality:golden"
        assert ":" in tag

    @pytest.mark.asyncio
    async def test_tag_format_silver(self, mock_agent):
        agent, mock_models = mock_agent
        mock_models.generate_content.return_value = _make_mock_response(SILVER_RESPONSE)

        result = await agent.grade(
            transcript=SAMPLE_TRANSCRIPT,
            duration_seconds=150,
            num_turns=6,
        )

        tag = f"trace_quality:{result.quality_tier}"
        assert tag == "trace_quality:silver"

    @pytest.mark.asyncio
    async def test_tag_format_bronze(self, mock_agent):
        agent, mock_models = mock_agent
        mock_models.generate_content.return_value = _make_mock_response(BRONZE_RESPONSE)

        result = await agent.grade(
            transcript="User: Hi\nAssistant: Hello",
            duration_seconds=20,
            num_turns=2,
        )

        tag = f"trace_quality:{result.quality_tier}"
        assert tag == "trace_quality:bronze"


# ─────────────────────────────────────────────────────────────────────────────
# Fallback Result Tests
# ─────────────────────────────────────────────────────────────────────────────


class TestFallbackResult:
    """Test the static _fallback_result method."""

    def test_fallback_defaults(self):
        result = TraceQualityAgent._fallback_result()
        assert result.quality_tier == "bronze"
        assert result.confidence == 0.0
        assert result.engagement_depth == "shallow"
        assert result.feature_exploration_count == 0
        assert result.has_prospect_context is False

    def test_fallback_custom_reason(self):
        result = TraceQualityAgent._fallback_result("Custom reason")
        assert result.quality_reason == "Custom reason"

    def test_fallback_is_valid_pydantic(self):
        result = TraceQualityAgent._fallback_result()
        # Should be serializable to JSON
        json_str = result.model_dump_json()
        reparsed = TraceQualityResult.model_validate_json(json_str)
        assert reparsed.quality_tier == "bronze"


# ─────────────────────────────────────────────────────────────────────────────
# Optimizer Integration Tests (trace_quality_filter)
# ─────────────────────────────────────────────────────────────────────────────


class TestTraceQualityFilterSchemas:
    """Test that the optimizer schemas accept trace_quality_filter."""

    def test_api_schema_accepts_filter(self):
        from prompt_optimizer.api_schemas import OptimizationRunRequest

        req = OptimizationRunRequest(
            organization_id="org-123",
            start_date="2025-01-01T00:00:00Z",
            end_date="2025-01-15T00:00:00Z",
            trace_quality_filter=["golden", "silver"],
        )
        assert req.trace_quality_filter == ["golden", "silver"]

    def test_api_schema_default_none(self):
        from prompt_optimizer.api_schemas import OptimizationRunRequest

        req = OptimizationRunRequest(
            organization_id="org-123",
            start_date="2025-01-01T00:00:00Z",
            end_date="2025-01-15T00:00:00Z",
        )
        assert req.trace_quality_filter is None

    def test_optimization_config_accepts_filter(self):
        from prompt_optimizer.schemas.models import OptimizationConfig

        config = OptimizationConfig(
            organization_id="org-123",
            trace_quality_filter=["golden"],
        )
        assert config.trace_quality_filter == ["golden"]

    def test_optimization_config_default_none(self):
        from prompt_optimizer.schemas.models import OptimizationConfig

        config = OptimizationConfig(
            organization_id="org-123",
        )
        assert config.trace_quality_filter is None

    def test_tag_generation_from_filter(self):
        """Verify the tag list is built correctly from a quality filter."""
        tiers = ["golden", "silver"]
        tags = [f"trace_quality:{tier}" for tier in tiers]
        assert tags == ["trace_quality:golden", "trace_quality:silver"]

    def test_combined_qualification_and_quality_tags(self):
        """Simulate the pipeline building tags with both filters active."""
        qualification_tags = ["qualification:qualified"]
        quality_tiers = ["golden", "silver"]
        qualification_tags.extend(f"trace_quality:{tier}" for tier in quality_tiers)
        assert qualification_tags == [
            "qualification:qualified",
            "trace_quality:golden",
            "trace_quality:silver",
        ]
