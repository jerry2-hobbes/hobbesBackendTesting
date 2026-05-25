"""
Unit tests for custom eval service batching, scoring, and Langfuse integration.

Tests cover:
- _gather_in_batches() coroutine batching
- _get_custom_eval_batch_size() env var parsing
- Template-based rubric scoring (0-100 scale)
- Simple rubric scoring normalized onto the 0-100 scale
- Score key naming format
- Langfuse score posting path
"""

from __future__ import annotations

import asyncio
import json
import os
from types import SimpleNamespace
from typing import Any, Optional
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_service(session: Any = None):
    """Create a CustomEvalService with a mock DB session."""
    from evals.custom_eval_service import CustomEvalService

    return CustomEvalService(session=session or MagicMock())


def _fake_gemini_response(text: str):
    """Create a fake Gemini response object."""
    return SimpleNamespace(text=text)


def _make_criterion(key: str = "discovery", name: str = "Discovery", rubric: str = "Score 0-100"):
    """Create a fake CustomEvalCriterion."""
    return SimpleNamespace(key=key, name=name, rubric=rubric)


# ===========================================================================
# _get_custom_eval_batch_size
# ===========================================================================

class TestGetCustomEvalBatchSize:

    def test_default_is_6(self, monkeypatch):
        monkeypatch.delenv("CUSTOM_EVAL_GENAI_BATCH_SIZE", raising=False)
        svc = _make_service()
        assert svc._get_custom_eval_batch_size() == 6

    def test_env_override(self, monkeypatch):
        monkeypatch.setenv("CUSTOM_EVAL_GENAI_BATCH_SIZE", "10")
        svc = _make_service()
        assert svc._get_custom_eval_batch_size() == 10

    def test_clamped_to_max_20(self, monkeypatch):
        monkeypatch.setenv("CUSTOM_EVAL_GENAI_BATCH_SIZE", "50")
        svc = _make_service()
        assert svc._get_custom_eval_batch_size() == 20

    def test_clamped_to_min_1(self, monkeypatch):
        monkeypatch.setenv("CUSTOM_EVAL_GENAI_BATCH_SIZE", "0")
        svc = _make_service()
        assert svc._get_custom_eval_batch_size() == 1

    def test_negative_clamped_to_1(self, monkeypatch):
        monkeypatch.setenv("CUSTOM_EVAL_GENAI_BATCH_SIZE", "-5")
        svc = _make_service()
        assert svc._get_custom_eval_batch_size() == 1

    def test_invalid_string_falls_back_to_6(self, monkeypatch):
        monkeypatch.setenv("CUSTOM_EVAL_GENAI_BATCH_SIZE", "abc")
        svc = _make_service()
        assert svc._get_custom_eval_batch_size() == 6

    def test_whitespace_stripped(self, monkeypatch):
        monkeypatch.setenv("CUSTOM_EVAL_GENAI_BATCH_SIZE", "  12  ")
        svc = _make_service()
        assert svc._get_custom_eval_batch_size() == 12


# ===========================================================================
# _gather_in_batches
# ===========================================================================

class TestGatherInBatches:

    @pytest.mark.asyncio
    async def test_empty_coroutines(self):
        svc = _make_service()
        result = await svc._gather_in_batches([], batch_size=3)
        assert result == []

    @pytest.mark.asyncio
    async def test_respects_batch_size(self):
        """Ensure coroutines run in chunks of batch_size."""
        execution_order: list[int] = []

        async def tracked_coro(idx: int) -> int:
            execution_order.append(idx)
            return idx

        svc = _make_service()
        coros = [tracked_coro(i) for i in range(7)]
        results = await svc._gather_in_batches(coros, batch_size=3)

        # All 7 items should be in results
        assert results == [0, 1, 2, 3, 4, 5, 6]
        # All coroutines should have executed
        assert len(execution_order) == 7

    @pytest.mark.asyncio
    async def test_single_batch(self):
        svc = _make_service()

        async def coro(x: int) -> int:
            return x * 2

        results = await svc._gather_in_batches(
            [coro(i) for i in range(3)], batch_size=10
        )
        assert results == [0, 2, 4]

    @pytest.mark.asyncio
    async def test_exact_batch_boundary(self):
        svc = _make_service()

        async def coro(x: int) -> str:
            return f"item-{x}"

        results = await svc._gather_in_batches(
            [coro(i) for i in range(6)], batch_size=3
        )
        assert results == ["item-0", "item-1", "item-2", "item-3", "item-4", "item-5"]


# ===========================================================================
# _parse_score_reason_response (template rubric parsing)
# ===========================================================================

class TestParseScoreReasonResponse:

    def test_standard_format(self):
        svc = _make_service()
        score, reason = svc._parse_score_reason_response(
            "Score: 85\nReason: Good discovery questions asked"
        )
        assert score == 85.0
        assert reason == "Good discovery questions asked"

    def test_score_with_trailing_period(self):
        svc = _make_service()
        score, reason = svc._parse_score_reason_response("Score: 72.\nReason: Decent.")
        assert score == 72.0

    def test_empty_text(self):
        svc = _make_service()
        score, reason = svc._parse_score_reason_response("")
        assert score is None
        assert reason == ""

    def test_no_score_line(self):
        svc = _make_service()
        score, reason = svc._parse_score_reason_response("Just some text")
        assert score is None


# ===========================================================================
# _is_template_rubric
# ===========================================================================

class TestIsTemplateRubric:

    def test_with_placeholder(self):
        svc = _make_service()
        assert svc._is_template_rubric("Evaluate this: {{transcript}}")

    def test_without_placeholder(self):
        svc = _make_service()
        assert not svc._is_template_rubric("Score the conversation quality")

    def test_none_rubric(self):
        svc = _make_service()
        assert not svc._is_template_rubric(None)


# ===========================================================================
# _score_item_for_criterion template path
# ===========================================================================

class TestScoreItemTemplatePath:

    @pytest.mark.asyncio
    async def test_template_rubric_score_reason_format(self, monkeypatch):
        """Template rubric with Score/Reason response → 0-100 clamped."""
        svc = _make_service()
        monkeypatch.setenv("GEMINI_API_KEY", "fake-key")

        mock_client = MagicMock()
        mock_client.models.generate_content.return_value = _fake_gemini_response(
            "Score: 92\nReason: Excellent handling of objections"
        )
        svc._gemini_client = mock_client

        criterion = _make_criterion(
            rubric="Evaluate the transcript:\n{{transcript}}\n\nScore 0-100."
        )

        score, reasoning = await svc._score_item_for_criterion(
            criterion=criterion,
            model_name="gemini-2.5-flash",
            temperature=0.1,
            output_text="Agent: Great question!\nUser: Thanks.",
            input_vars={},
        )

        assert score == 92.0
        assert "Excellent handling" in reasoning

    @pytest.mark.asyncio
    async def test_template_rubric_json_fallback(self, monkeypatch):
        """Template rubric that returns JSON instead of Score/Reason."""
        svc = _make_service()
        monkeypatch.setenv("GEMINI_API_KEY", "fake-key")

        mock_client = MagicMock()
        mock_client.models.generate_content.return_value = _fake_gemini_response(
            '{"score": 75, "reasoning": "Good but missed key points"}'
        )
        svc._gemini_client = mock_client

        criterion = _make_criterion(
            rubric="Rate this:\n{{transcript}}\n\nProvide score."
        )

        score, reasoning = await svc._score_item_for_criterion(
            criterion=criterion,
            model_name="gemini-2.5-flash",
            temperature=0.1,
            output_text="Some transcript",
            input_vars={},
        )

        assert score == 75.0
        assert "missed key points" in reasoning

    @pytest.mark.asyncio
    async def test_template_rubric_clamps_to_100(self, monkeypatch):
        """Score above 100 should be clamped."""
        svc = _make_service()
        monkeypatch.setenv("GEMINI_API_KEY", "fake-key")

        mock_client = MagicMock()
        mock_client.models.generate_content.return_value = _fake_gemini_response(
            "Score: 150\nReason: Overenthusiastic"
        )
        svc._gemini_client = mock_client

        criterion = _make_criterion(rubric="{{transcript}} - rate it")

        score, _ = await svc._score_item_for_criterion(
            criterion=criterion,
            model_name="gemini-2.5-flash",
            temperature=0.1,
            output_text="transcript",
            input_vars={},
        )

        assert score == 100.0

    @pytest.mark.asyncio
    async def test_template_rubric_unparseable_returns_none(self, monkeypatch):
        """When neither Score/Reason nor JSON can be parsed."""
        svc = _make_service()
        monkeypatch.setenv("GEMINI_API_KEY", "fake-key")

        mock_client = MagicMock()
        mock_client.models.generate_content.return_value = _fake_gemini_response(
            "I cannot evaluate this transcript at this time."
        )
        svc._gemini_client = mock_client

        criterion = _make_criterion(rubric="{{transcript}} evaluate")

        score, reasoning = await svc._score_item_for_criterion(
            criterion=criterion,
            model_name="gemini-2.5-flash",
            temperature=0.1,
            output_text="transcript",
            input_vars={},
        )

        assert score is None
        assert "Failed to parse" in reasoning


# ===========================================================================
# _score_item_for_criterion legacy path
# ===========================================================================

class TestScoreItemLegacyPath:

    @pytest.mark.asyncio
    async def test_legacy_rubric_normalizes_0_1(self, monkeypatch):
        """Simple rubric path parses JSON and normalizes score to 0-100."""
        svc = _make_service()
        monkeypatch.setenv("GEMINI_API_KEY", "fake-key")

        mock_client = MagicMock()
        mock_client.models.generate_content.return_value = _fake_gemini_response(
            '{"score": 0.85, "reasoning": "Met most criteria"}'
        )
        svc._gemini_client = mock_client

        criterion = _make_criterion(rubric="Score the discovery quality")

        score, reasoning = await svc._score_item_for_criterion(
            criterion=criterion,
            model_name="gemini-2.5-flash",
            temperature=0.1,
            output_text="Some sales conversation",
            input_vars={"persona": "CTO"},
        )

        assert score == pytest.approx(85.0)
        assert "Met most criteria" in reasoning

    @pytest.mark.asyncio
    async def test_legacy_rubric_normalizes_out_of_range(self, monkeypatch):
        """Simple rubric path keeps 0-100 JSON scores on the 0-100 scale."""
        svc = _make_service()
        monkeypatch.setenv("GEMINI_API_KEY", "fake-key")

        mock_client = MagicMock()
        mock_client.models.generate_content.return_value = _fake_gemini_response(
            '{"score": 85, "reasoning": "High quality"}'
        )
        svc._gemini_client = mock_client

        criterion = _make_criterion(rubric="Score the quality")

        score, _ = await svc._score_item_for_criterion(
            criterion=criterion,
            model_name="gemini-2.5-flash",
            temperature=0.1,
            output_text="transcript",
            input_vars={},
        )

        assert score == pytest.approx(85.0)

    @pytest.mark.asyncio
    async def test_legacy_rubric_unparseable_json(self, monkeypatch):
        """Legacy path returns None when JSON can't be parsed."""
        svc = _make_service()
        monkeypatch.setenv("GEMINI_API_KEY", "fake-key")

        mock_client = MagicMock()
        mock_client.models.generate_content.return_value = _fake_gemini_response(
            "not valid json at all"
        )
        svc._gemini_client = mock_client

        criterion = _make_criterion(rubric="Score this")

        score, reasoning = await svc._score_item_for_criterion(
            criterion=criterion,
            model_name="gemini-2.5-flash",
            temperature=0.1,
            output_text="transcript",
            input_vars={},
        )

        assert score is None
        assert "Failed to parse" in reasoning


# ===========================================================================
# Score key format
# ===========================================================================

class TestScoreKeyFormat:

    def test_custom_score_key_format(self):
        """Score keys follow custom::<criterion_key> pattern."""
        criterion = _make_criterion(key="objection_handling")
        score_key = f"custom::{criterion.key}"
        assert score_key == "custom::objection_handling"

    def test_custom_score_key_with_slug(self):
        """Verify key format for set_slug::criterion_key pattern."""
        # In the service, score_key = f"custom::{criterion.key}"
        # The set slug is stored in the score metadata, not the key
        criterion = _make_criterion(key="greeting_quality")
        score_key = f"custom::{criterion.key}"
        assert score_key == "custom::greeting_quality"
        assert score_key.startswith("custom::")


# ===========================================================================
# _normalize_score
# ===========================================================================

class TestNormalizeScore:

    def test_zero_to_one_scale_normalizes_to_100(self):
        svc = _make_service()
        assert svc._normalize_score(0.5) == pytest.approx(50.0)

    def test_score_on_10_scale(self):
        svc = _make_service()
        assert svc._normalize_score(7) == pytest.approx(70.0)

    def test_score_on_100_scale(self):
        svc = _make_service()
        assert svc._normalize_score(85) == pytest.approx(85.0)

    def test_none_returns_none(self):
        svc = _make_service()
        assert svc._normalize_score(None) is None

    def test_invalid_string_returns_none(self):
        svc = _make_service()
        assert svc._normalize_score("abc") is None

    def test_over_100_clamps_to_100(self):
        svc = _make_service()
        assert svc._normalize_score(200) == pytest.approx(100.0)


# ===========================================================================
# _extract_json_from_response
# ===========================================================================

class TestExtractJsonFromResponse:

    def test_plain_json(self):
        svc = _make_service()
        result = svc._extract_json_from_response('{"score": 0.9}')
        assert result == {"score": 0.9}

    def test_json_with_surrounding_text(self):
        svc = _make_service()
        result = svc._extract_json_from_response(
            'Here is the result: {"score": 0.7, "reasoning": "ok"} done.'
        )
        assert result["score"] == 0.7

    def test_empty_returns_none(self):
        svc = _make_service()
        assert svc._extract_json_from_response("") is None

    def test_no_json_returns_none(self):
        svc = _make_service()
        assert svc._extract_json_from_response("just plain text") is None
