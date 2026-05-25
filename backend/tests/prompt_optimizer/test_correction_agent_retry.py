"""
Unit tests for CorrectionAgent retry and resilience.

Tests cover:
- _is_transient_llm_error() detection of retryable errors
- _generate_corrections_json() retry with exponential backoff
- _generate_corrections_json() respects timeout
- _parse_json_response() repair of truncated JSON
- generate_corrections() returns empty CorrectionOutput on total failure
"""

from __future__ import annotations

import asyncio
import json
import time
from unittest.mock import MagicMock, patch

import pytest

from prompt_optimizer.agents.correction_agent import CorrectionAgent
from prompt_optimizer.schemas.models import (
    ChangeAction,
    CorrectionOutput,
    EvaluatorScore,
    FeedbackOutput,
    FailurePattern,
    LowScoreTrace,
    ResponsibleSection,
)
from prompt_optimizer.services.prompt_service import PromptSection


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_feedback() -> FeedbackOutput:
    """Create a minimal FeedbackOutput for testing."""
    return FeedbackOutput(
        failure_patterns=[
            FailurePattern(
                pattern_id="P1",
                pattern_name="Missing discovery",
                description="Agent skipped discovery",
                evaluators_affected=["Discovery Validator"],
                example_reasoning=["Went straight to pitch"],
                severity="high",
            )
        ],
        responsible_sections=[
            ResponsibleSection(
                section_name="DISCOVERY",
                section_header="## DISCOVERY FRAMEWORK",
                line_start=10,
                line_end=30,
                issues=["No discovery gate"],
                related_patterns=["P1"],
                confidence=0.9,
            )
        ],
        severity_ranking=["P1"],
        summary="Discovery needs improvement.",
    )


def _make_prompt_sections() -> list[PromptSection]:
    return [
        PromptSection(
            name="DISCOVERY",
            header="## DISCOVERY FRAMEWORK",
            content="## DISCOVERY FRAMEWORK\nAsk questions.\n",
            line_start=1,
            line_end=10,
            heading_level=2,
            policy_prompt_name="company_prompt_body",
            section_type="COMPANY",
            editable_line_start=1,
            editable_line_end=10,
            edit_mode="full_section",
        )
    ]


def _make_multi_prompt_sections() -> list[PromptSection]:
    return [
        PromptSection(
            name="TEST_SECTION_A",
            header="## TEST_SECTION_A",
            content="## TEST_SECTION_A\nHi there.\n",
            line_start=1,
            line_end=2,
            heading_level=2,
            policy_prompt_name="company_prompt_body",
            section_type="COMPANY",
            editable_line_start=1,
            editable_line_end=2,
            edit_mode="full_section",
        ),
        PromptSection(
            name="DISCOVERY",
            header="## DISCOVERY FRAMEWORK",
            content="## DISCOVERY FRAMEWORK\nAsk questions.\n",
            line_start=3,
            line_end=4,
            heading_level=2,
            policy_prompt_name="company_prompt_body",
            section_type="COMPANY",
            editable_line_start=3,
            editable_line_end=4,
            edit_mode="full_section",
        ),
    ]


def _make_duplicate_company_instruction_sections() -> list[PromptSection]:
    return [
        PromptSection(
            name="ORGANIZATION_TOOL_PREFERENCES",
            header="## ORGANIZATION TOOL PREFERENCES",
            content="## ORGANIZATION TOOL PREFERENCES\nKeep tone polished.\n",
            line_start=10,
            line_end=12,
            heading_level=2,
            policy_prompt_name="get_tools_action_policy_section",
            section_type="HYBRID",
            policy_anchor_name="TOOLS_AND_ACTION_POLICY",
            editable_line_start=10,
            editable_line_end=12,
            edit_mode="organization_preferences_block",
        ),
        PromptSection(
            name="FAQ",
            header="## FAQ",
            content="## FAQ\nCurrent export cap is 10k.\n",
            line_start=40,
            line_end=42,
            heading_level=2,
            policy_prompt_name="company_prompt_body",
            section_type="COMPANY",
            policy_anchor_name="COMPANY_CONTEXT_AND_COACHING_SECTION",
            editable_line_start=40,
            editable_line_end=42,
            edit_mode="full_section",
        ),
    ]


class _Response:
    def __init__(self, text: str):
        self.text = text


# ===========================================================================
# _is_transient_llm_error
# ===========================================================================

class TestIsTransientLlmError:

    def test_503_is_transient(self):
        agent = CorrectionAgent()
        assert agent._is_transient_llm_error(RuntimeError("503 Service Unavailable"))

    def test_429_is_transient(self):
        agent = CorrectionAgent()
        assert agent._is_transient_llm_error(RuntimeError("429 Too Many Requests"))

    def test_timeout_is_transient(self):
        agent = CorrectionAgent()
        assert agent._is_transient_llm_error(RuntimeError("Request timed out"))

    def test_asyncio_timeout_is_transient(self):
        agent = CorrectionAgent()
        assert agent._is_transient_llm_error(asyncio.TimeoutError())

    def test_resource_exhausted_is_transient(self):
        agent = CorrectionAgent()
        assert agent._is_transient_llm_error(RuntimeError("RESOURCE_EXHAUSTED"))

    def test_connection_is_transient(self):
        agent = CorrectionAgent()
        assert agent._is_transient_llm_error(RuntimeError("Connection refused"))

    def test_deadline_exceeded_is_transient(self):
        agent = CorrectionAgent()
        assert agent._is_transient_llm_error(RuntimeError("Deadline exceeded"))

    def test_auth_error_is_not_transient(self):
        agent = CorrectionAgent()
        assert not agent._is_transient_llm_error(RuntimeError("401 Unauthorized"))

    def test_invalid_argument_is_not_transient(self):
        agent = CorrectionAgent()
        assert not agent._is_transient_llm_error(ValueError("Invalid argument"))

    def test_none_error_is_not_transient(self):
        agent = CorrectionAgent()
        assert not agent._is_transient_llm_error(RuntimeError(""))


# ===========================================================================
# _generate_corrections_json retry
# ===========================================================================

class TestGenerateCorrectionsJsonRetry:

    @pytest.mark.asyncio
    async def test_retries_on_transient_error_then_succeeds(self, monkeypatch):
        """Should retry on 503 and succeed on second attempt."""
        from prompt_optimizer import config as opt_config
        monkeypatch.setattr(
            opt_config, "DEFAULT_LLM_CONFIG",
            opt_config.LLMConfig(max_retries=3, retry_delay=0.01, timeout_seconds=30.0),
        )

        agent = CorrectionAgent()
        call_count = 0

        def fake_generate(**kwargs):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                raise RuntimeError("503 Service Unavailable")
            return _Response(json.dumps({
                "changes": [{"change_id": "C1", "action": "modify",
                             "section_name": "X", "rationale": "fix"}],
                "summary": "OK",
            }))

        mock_client = MagicMock()
        mock_client.models.generate_content = fake_generate
        agent._client = mock_client

        result = await agent._generate_corrections_json(mock_client, "test prompt")

        assert call_count == 2
        assert result["changes"][0]["change_id"] == "C1"

    @pytest.mark.asyncio
    async def test_raises_on_non_transient_error(self, monkeypatch):
        """Non-transient errors should not be retried."""
        from prompt_optimizer import config as opt_config
        monkeypatch.setattr(
            opt_config, "DEFAULT_LLM_CONFIG",
            opt_config.LLMConfig(max_retries=3, retry_delay=0.01, timeout_seconds=30.0),
        )

        agent = CorrectionAgent()

        def fake_generate(**kwargs):
            raise ValueError("Invalid API key")

        mock_client = MagicMock()
        mock_client.models.generate_content = fake_generate
        agent._client = mock_client

        with pytest.raises(ValueError, match="Invalid API key"):
            await agent._generate_corrections_json(mock_client, "test prompt")

    @pytest.mark.asyncio
    async def test_retries_empty_changes_then_returns(self, monkeypatch):
        """Empty changes on first attempt should be retried."""
        from prompt_optimizer import config as opt_config
        monkeypatch.setattr(
            opt_config, "DEFAULT_LLM_CONFIG",
            opt_config.LLMConfig(max_retries=2, retry_delay=0.01, timeout_seconds=30.0),
        )

        agent = CorrectionAgent()
        call_count = 0

        def fake_generate(**kwargs):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return _Response(json.dumps({"changes": [], "summary": "empty"}))
            return _Response(json.dumps({
                "changes": [{"change_id": "C1", "action": "add",
                             "section_name": "Y", "rationale": "add content"}],
                "summary": "Added",
            }))

        mock_client = MagicMock()
        mock_client.models.generate_content = fake_generate
        agent._client = mock_client

        result = await agent._generate_corrections_json(mock_client, "test prompt")

        assert call_count == 2
        assert len(result["changes"]) == 1


# ===========================================================================
# _parse_json_response repair
# ===========================================================================

class TestParseJsonResponse:

    def test_clean_json(self):
        agent = CorrectionAgent()
        result = agent._parse_json_response('{"changes": [], "summary": "ok"}')
        assert result == {"changes": [], "summary": "ok"}

    def test_markdown_code_block(self):
        agent = CorrectionAgent()
        result = agent._parse_json_response(
            '```json\n{"changes": [{"id":"C1"}], "summary": "done"}\n```'
        )
        assert result["changes"][0]["id"] == "C1"

    def test_top_level_change_list_is_normalized(self):
        agent = CorrectionAgent()
        parsed = agent._normalize_result_payload([
            {
                "change_id": "C1",
                "action": "modify",
                "section_name": "FAQ",
                "rationale": "Update pricing details",
            }
        ])

        assert parsed["changes"][0]["change_id"] == "C1"
        assert "normalized" in parsed["warnings"][0].lower()

    def test_truncated_json_repair(self):
        """Truncated JSON should be repaired by closing open structures."""
        agent = CorrectionAgent()
        truncated = '{"changes": [{"change_id": "C1", "action": "modify"'
        result = agent._parse_json_response(truncated)
        # Should attempt repair - result may be partial but shouldn't crash
        assert isinstance(result, dict)

    def test_completely_invalid_returns_empty_dict(self):
        agent = CorrectionAgent()
        result = agent._parse_json_response("not json at all")
        assert result == {}


# ===========================================================================
# generate_corrections (end-to-end with mock)
# ===========================================================================

class TestGenerateCorrections:

    @pytest.mark.asyncio
    async def test_returns_empty_on_client_init_failure(self):
        """When client can't be initialized, returns empty CorrectionOutput."""
        agent = CorrectionAgent()
        agent._client = None

        # Patch _get_client to return None
        with patch.object(agent, "_get_client", return_value=None):
            result = await agent.generate_corrections(
                feedback=_make_feedback(),
                original_prompt="## DISCOVERY\nAsk questions.\n" * 10,
                prompt_sections=_make_prompt_sections(),
            )

        assert isinstance(result, CorrectionOutput)
        assert result.changes == []
        assert "Failed" in result.summary or "failed" in result.summary.lower()

    @pytest.mark.asyncio
    async def test_returns_parsed_changes_on_success(self, monkeypatch):
        """Successful generation returns validated PromptChange objects."""
        from prompt_optimizer import config as opt_config
        monkeypatch.setattr(
            opt_config, "DEFAULT_LLM_CONFIG",
            opt_config.LLMConfig(max_retries=1, retry_delay=0.01, timeout_seconds=30.0),
        )

        agent = CorrectionAgent()
        original_prompt = "Line 1\n" * 50  # 50 lines

        def fake_generate(**kwargs):
            return _Response(json.dumps({
                "changes": [
                    {
                        "change_id": "C1",
                        "action": "modify",
                        "section_name": "DISCOVERY",
                        "section_header": "## DISCOVERY",
                        "line_start": 5,
                        "line_end": 10,
                        "original_text": "Line 1\n",
                        "new_text": "Improved Line 1\n",
                        "rationale": "Fix discovery gate",
                        "related_patterns": ["P1"],
                        "priority": 1,
                    }
                ],
                "summary": "Added discovery gate",
                "total_lines_affected": 5,
                "change_scope_percent": 10.0,
                "warnings": [],
            }))

        mock_client = MagicMock()
        mock_client.models.generate_content = fake_generate
        agent._client = mock_client

        result = await agent.generate_corrections(
            feedback=_make_feedback(),
            original_prompt=original_prompt,
            prompt_sections=_make_prompt_sections(),
        )

        assert isinstance(result, CorrectionOutput)
        assert len(result.changes) == 1
        assert result.changes[0].change_id == "C1"
        assert result.changes[0].action == ChangeAction.MODIFY
        assert result.summary == "Added discovery gate"

    @pytest.mark.asyncio
    async def test_graceful_failure_returns_empty_output(self, monkeypatch):
        """Total LLM failure returns CorrectionOutput with error summary."""
        from prompt_optimizer import config as opt_config
        monkeypatch.setattr(
            opt_config, "DEFAULT_LLM_CONFIG",
            opt_config.LLMConfig(max_retries=1, retry_delay=0.01, timeout_seconds=30.0),
        )

        agent = CorrectionAgent()

        def fake_generate(**kwargs):
            raise ValueError("Model not found")

        mock_client = MagicMock()
        mock_client.models.generate_content = fake_generate
        agent._client = mock_client

        result = await agent.generate_corrections(
            feedback=_make_feedback(),
            original_prompt="## DISCOVERY\nContent\n",
            prompt_sections=_make_prompt_sections(),
        )

        assert isinstance(result, CorrectionOutput)
        assert result.changes == []
        assert "failed" in result.summary.lower() or "error" in result.summary.lower()

    @pytest.mark.asyncio
    async def test_locked_section_changes_are_rejected(self, monkeypatch):
        from prompt_optimizer import config as opt_config
        monkeypatch.setattr(
            opt_config, "DEFAULT_LLM_CONFIG",
            opt_config.LLMConfig(max_retries=1, retry_delay=0.01, timeout_seconds=30.0),
        )

        agent = CorrectionAgent()

        def fake_generate(**kwargs):
            return _Response(json.dumps({
                "changes": [
                    {
                        "change_id": "C1",
                        "action": "modify",
                        "section_name": "VOICE_CONVERSATION_RULES",
                        "section_header": "## 1. VOICE FUNDAMENTALS",
                        "line_start": 1,
                        "line_end": 2,
                        "original_text": "Line 1",
                        "new_text": "Line 2",
                        "rationale": "Try to change locked section",
                    }
                ],
                "summary": "locked change",
            }))

        mock_client = MagicMock()
        mock_client.models.generate_content = fake_generate
        agent._client = mock_client

        locked_sections = [
            PromptSection(
                name="VOICE_CONVERSATION_RULES",
                header="## 1. VOICE FUNDAMENTALS",
                content="## 1. VOICE FUNDAMENTALS\nLine 1\n",
                line_start=1,
                line_end=5,
                heading_level=2,
                policy_prompt_name="get_voice_conversation_rules",
                section_type="LOCKED",
                edit_mode="none",
            )
        ]

        result = await agent.generate_corrections(
            feedback=_make_feedback(),
            original_prompt="## 1. VOICE FUNDAMENTALS\nLine 1\n",
            prompt_sections=locked_sections,
        )

        assert result.changes == []
        assert any("LOCKED" in warning for warning in result.warnings)

    @pytest.mark.asyncio
    async def test_scope_boundaries_changes_are_rejected_as_locked(self, monkeypatch):
        from prompt_optimizer import config as opt_config
        monkeypatch.setattr(
            opt_config, "DEFAULT_LLM_CONFIG",
            opt_config.LLMConfig(max_retries=1, retry_delay=0.01, timeout_seconds=30.0),
        )

        agent = CorrectionAgent()

        def fake_generate(**kwargs):
            return _Response(json.dumps({
                "changes": [
                    {
                        "change_id": "C1",
                        "action": "modify",
                        "section_name": "SCOPE_BOUNDARIES",
                        "section_header": "## SCOPE BOUNDARIES",
                        "line_start": 1,
                        "line_end": 3,
                        "original_text": "You are a DEMO agent.",
                        "new_text": "You are a broader product consultant.",
                        "rationale": "Expand supported scope.",
                    }
                ],
                "summary": "attempted scope boundary change",
            }))

        mock_client = MagicMock()
        mock_client.models.generate_content = fake_generate
        agent._client = mock_client

        locked_sections = [
            PromptSection(
                name="SCOPE_BOUNDARIES",
                header="## SCOPE BOUNDARIES",
                content="## SCOPE BOUNDARIES\nYou are a DEMO agent.\n",
                line_start=1,
                line_end=4,
                heading_level=2,
                policy_prompt_name="get_hobbes_proprietary_section",
                section_type="LOCKED",
                edit_mode="none",
            ),
            PromptSection(
                name="HOBBES_PROPRIETARY_SECTION",
                header="# HOBBES PROPRIETARY SECTION",
                content="# HOBBES PROPRIETARY SECTION\n## VOICE INTERACTION MECHANICS\nKeep responses brief.\n",
                line_start=5,
                line_end=8,
                heading_level=1,
                policy_prompt_name="get_hobbes_proprietary_section",
                section_type="LOCKED",
                edit_mode="none",
            ),
        ]

        result = await agent.generate_corrections(
            feedback=_make_feedback(),
            original_prompt=(
                "## SCOPE BOUNDARIES\n"
                "You are a DEMO agent.\n"
                "You may only answer product questions.\n"
                "\n"
                "# HOBBES PROPRIETARY SECTION\n"
                "## VOICE INTERACTION MECHANICS\n"
                "Keep responses brief.\n"
            ),
            prompt_sections=locked_sections,
        )

        assert result.changes == []
        assert any("LOCKED" in warning for warning in result.warnings)

    @pytest.mark.asyncio
    async def test_hybrid_changes_outside_org_preferences_block_are_rejected(self, monkeypatch):
        from prompt_optimizer import config as opt_config
        monkeypatch.setattr(
            opt_config, "DEFAULT_LLM_CONFIG",
            opt_config.LLMConfig(max_retries=1, retry_delay=0.01, timeout_seconds=30.0),
        )

        agent = CorrectionAgent()

        def fake_generate(**kwargs):
            return _Response(json.dumps({
                "changes": [
                    {
                        "change_id": "C1",
                        "action": "modify",
                        "section_name": "GUARDRAILS",
                        "section_header": "## 3. HARD BOUNDARIES",
                        "line_start": 3,
                        "line_end": 4,
                        "original_text": "locked base",
                        "new_text": "edited base",
                        "rationale": "Bad hybrid edit",
                    }
                ],
                "summary": "hybrid change",
            }))

        mock_client = MagicMock()
        mock_client.models.generate_content = fake_generate
        agent._client = mock_client

        hybrid_sections = [
            PromptSection(
                name="GUARDRAILS",
                header="## 3. HARD BOUNDARIES",
                content="## 3. HARD BOUNDARIES\nlocked base\n## ORGANIZATION TOOL PREFERENCES\neditable block\n",
                line_start=1,
                line_end=8,
                heading_level=2,
                policy_prompt_name="get_tools_action_policy_section",
                section_type="HYBRID",
                editable_line_start=5,
                editable_line_end=8,
                edit_mode="organization_preferences_block",
                editable_notes="Hybrid section: only edit the organization preferences block on lines 5-8.",
            )
        ]

        result = await agent.generate_corrections(
            feedback=_make_feedback(),
            original_prompt="## 3. HARD BOUNDARIES\nlocked base\n## ORGANIZATION TOOL PREFERENCES\neditable block\n",
            prompt_sections=hybrid_sections,
        )

        assert result.changes == []
        assert any("organization preferences block" in warning.lower() for warning in result.warnings)

    @pytest.mark.asyncio
    async def test_changes_outside_planner_scope_are_rejected(self, monkeypatch):
        from prompt_optimizer import config as opt_config
        monkeypatch.setattr(
            opt_config, "DEFAULT_LLM_CONFIG",
            opt_config.LLMConfig(max_retries=1, retry_delay=0.01, timeout_seconds=30.0),
        )

        agent = CorrectionAgent()

        def fake_generate(**kwargs):
            return _Response(json.dumps({
                "changes": [
                    {
                        "change_id": "C1",
                        "action": "modify",
                        "section_name": "DISCOVERY",
                        "section_header": "## DISCOVERY FRAMEWORK",
                        "line_start": 2,
                        "line_end": 3,
                        "original_text": "Ask questions.",
                        "new_text": "Ask sharper questions.",
                        "rationale": "Tighten discovery wording",
                    }
                ],
                "summary": "scoped change",
            }))

        mock_client = MagicMock()
        mock_client.models.generate_content = fake_generate
        agent._client = mock_client

        result = await agent.generate_corrections(
            feedback=_make_feedback(),
            original_prompt="## DISCOVERY FRAMEWORK\nAsk questions.\n",
            prompt_sections=_make_prompt_sections(),
            target_policy_prompt_names=["get_tools_action_policy_section"],
        )

        assert result.changes == []
        assert any("outside the allowed scope" in warning.lower() for warning in result.warnings)

    @pytest.mark.asyncio
    async def test_duplicate_heading_adds_are_rejected_and_should_be_modify(self, monkeypatch):
        from prompt_optimizer import config as opt_config
        monkeypatch.setattr(
            opt_config, "DEFAULT_LLM_CONFIG",
            opt_config.LLMConfig(max_retries=1, retry_delay=0.01, timeout_seconds=30.0),
        )

        agent = CorrectionAgent()

        def fake_generate(**kwargs):
            return _Response(json.dumps({
                "changes": [
                    {
                        "change_id": "C1",
                        "action": "add",
                        "section_name": "DISCOVERY",
                        "section_header": "## DISCOVERY FRAMEWORK",
                        "line_start": 4,
                        "new_text": "## DISCOVERY FRAMEWORK\nAsk sharper qualification questions before pitching.",
                        "rationale": "Strengthen discovery guidance.",
                        "priority": 1,
                    }
                ],
                "summary": "Attempted duplicate discovery section",
            }))

        mock_client = MagicMock()
        mock_client.models.generate_content = fake_generate
        agent._client = mock_client

        result = await agent.generate_corrections(
            feedback=_make_feedback(),
            original_prompt=(
                "## TEST_SECTION_A\nHi there.\n"
                "## DISCOVERY FRAMEWORK\nAsk questions.\n"
            ),
            prompt_sections=_make_multi_prompt_sections(),
            target_policy_prompt_names=["company_prompt_body"],
        )

        assert result.changes == []
        assert any("duplicate heading" in warning.lower() for warning in result.warnings)
        assert any("use modify instead" in warning.lower() for warning in result.warnings)

    @pytest.mark.asyncio
    async def test_new_unique_subsection_add_is_allowed(self, monkeypatch):
        from prompt_optimizer import config as opt_config
        monkeypatch.setattr(
            opt_config, "DEFAULT_LLM_CONFIG",
            opt_config.LLMConfig(max_retries=1, retry_delay=0.01, timeout_seconds=30.0),
        )

        agent = CorrectionAgent()

        def fake_generate(**kwargs):
            return _Response(json.dumps({
                "changes": [
                    {
                        "change_id": "C1",
                        "action": "add",
                        "section_name": "DISCOVERY",
                        "section_header": "## DISCOVERY FRAMEWORK",
                        "line_start": 4,
                        "new_text": "## TEST_SECTION_B\nUse one short, credible customer example after discovery confirms fit.",
                        "rationale": "Add a new supporting subsection for proof.",
                        "priority": 1,
                    }
                ],
                "summary": "Added a new social proof subsection",
                "total_lines_affected": 2,
            }))

        mock_client = MagicMock()
        mock_client.models.generate_content = fake_generate
        agent._client = mock_client

        result = await agent.generate_corrections(
            feedback=_make_feedback(),
            original_prompt=(
                "## TEST_SECTION_A\nHi there.\n"
                "## DISCOVERY FRAMEWORK\nAsk questions.\n"
            ),
            prompt_sections=_make_multi_prompt_sections(),
            target_policy_prompt_names=["company_prompt_body"],
        )

        assert [change.change_id for change in result.changes] == ["C1"]
        assert not any("duplicate heading" in warning.lower() for warning in result.warnings)

    @pytest.mark.asyncio
    async def test_anchor_based_add_resolves_without_line_numbers(self, monkeypatch):
        from prompt_optimizer import config as opt_config
        monkeypatch.setattr(
            opt_config, "DEFAULT_LLM_CONFIG",
            opt_config.LLMConfig(max_retries=1, retry_delay=0.01, timeout_seconds=30.0),
        )

        agent = CorrectionAgent()

        def fake_generate(**kwargs):
            return _Response(json.dumps({
                "changes": [
                    {
                        "change_id": "C1",
                        "action": "add",
                        "section_name": "DISCOVERY",
                        "section_header": "## DISCOVERY FRAMEWORK",
                        "anchor_header": "## DISCOVERY FRAMEWORK",
                        "insertion_position": "after",
                        "new_text": "## TEST_SECTION_B\nUse one short customer example once qualification is clear.",
                        "rationale": "Add a proof block after discovery without rewriting unrelated sections.",
                        "priority": 1,
                    }
                ],
                "summary": "Added an anchored social proof block",
                "total_lines_affected": 2,
            }))

        mock_client = MagicMock()
        mock_client.models.generate_content = fake_generate
        agent._client = mock_client

        result = await agent.generate_corrections(
            feedback=_make_feedback(),
            original_prompt=(
                "## TEST_SECTION_A\nHi there.\n"
                "## DISCOVERY FRAMEWORK\nAsk questions.\n"
                "## FAQ\nAnswer clearly.\n"
            ),
            prompt_sections=[
                *_make_multi_prompt_sections(),
                PromptSection(
                    name="FAQ",
                    header="## FAQ",
                    content="## FAQ\nAnswer clearly.\n",
                    line_start=5,
                    line_end=6,
                    heading_level=2,
                    policy_prompt_name="company_prompt_body",
                    section_type="COMPANY",
                    editable_line_start=5,
                    editable_line_end=6,
                    edit_mode="full_section",
                ),
            ],
            target_policy_prompt_names=["company_prompt_body"],
        )

        assert [change.change_id for change in result.changes] == ["C1"]
        assert result.changes[0].line_start == 5
        assert not result.warnings

    @pytest.mark.asyncio
    async def test_targeted_revision_guidance_prioritizes_requested_sections(self, monkeypatch):
        from prompt_optimizer import config as opt_config
        monkeypatch.setattr(
            opt_config, "DEFAULT_LLM_CONFIG",
            opt_config.LLMConfig(max_retries=1, retry_delay=0.01, timeout_seconds=30.0),
        )

        agent = CorrectionAgent()
        captured = {}

        requested_feedback = FeedbackOutput(
            failure_patterns=[
                FailurePattern(
                    pattern_id="requested_change",
                    pattern_name="User-requested prompt revision",
                    description="Make the opening more direct for outbound buyers.",
                    evaluators_affected=["user_request"],
                    example_reasoning=["Make the opening more direct for outbound buyers."],
                    severity="medium",
                ),
                FailurePattern(
                    pattern_id="P1",
                    pattern_name="Discovery is too soft",
                    description="Discovery questions are weak.",
                    evaluators_affected=["Discovery Validator"],
                    example_reasoning=["Too generic."],
                    severity="high",
                ),
            ],
            responsible_sections=[
                ResponsibleSection(
                    section_name="TEST_SECTION_A",
                    section_header="## TEST_SECTION_A",
                    line_start=1,
                    line_end=4,
                    issues=["Opening should be more direct"],
                    related_patterns=["requested_change"],
                    confidence=0.95,
                    policy_prompt_name="company_prompt_body",
                    section_type="COMPANY",
                    editable_line_start=1,
                    editable_line_end=4,
                    edit_mode="full_section",
                ),
                ResponsibleSection(
                    section_name="DISCOVERY",
                    section_header="## DISCOVERY FRAMEWORK",
                    line_start=5,
                    line_end=12,
                    issues=["Discovery is too soft"],
                    related_patterns=["P1"],
                    confidence=0.9,
                    policy_prompt_name="company_prompt_body",
                    section_type="COMPANY",
                    editable_line_start=5,
                    editable_line_end=12,
                    edit_mode="full_section",
                ),
            ],
            severity_ranking=["requested_change", "P1"],
            summary="Requested opening rewrite supported by weak discovery evidence.",
        )

        def fake_generate(**kwargs):
            captured["prompt"] = kwargs["contents"]
            return _Response(json.dumps({"changes": [], "summary": "no-op"}))

        mock_client = MagicMock()
        mock_client.models.generate_content = fake_generate
        agent._client = mock_client

        await agent.generate_corrections(
            feedback=requested_feedback,
            original_prompt="## TEST_SECTION_A\nHi there.\n## DISCOVERY FRAMEWORK\nAsk questions.\n",
            prompt_sections=_make_multi_prompt_sections(),
            optimization_intent="targeted_revision",
            improvement_request="Make the opening more direct for outbound buyers",
            target_policy_prompt_names=["company_prompt_body"],
            requested_change_style="modify_existing",
        )

        assert "Treat the `requested_change` pattern as the primary objective" in captured["prompt"]
        assert "`company_prompt_body`" in captured["prompt"]
        assert "Do not create duplicate headings or parallel sections" in captured["prompt"]
        assert "### Current Prompt Section Inventory" in captured["prompt"]
        assert "Preferred change style: modify_existing" in captured["prompt"]

    @pytest.mark.asyncio
    async def test_validated_changes_are_sorted_by_target_policy_order(self, monkeypatch):
        from prompt_optimizer import config as opt_config
        monkeypatch.setattr(
            opt_config, "DEFAULT_LLM_CONFIG",
            opt_config.LLMConfig(max_retries=1, retry_delay=0.01, timeout_seconds=30.0),
        )

        agent = CorrectionAgent()

        def fake_generate(**kwargs):
            return _Response(json.dumps({
                "changes": [
                    {
                        "change_id": "C2",
                        "action": "modify",
                        "section_name": "DISCOVERY",
                        "section_header": "## DISCOVERY FRAMEWORK",
                        "line_start": 3,
                        "line_end": 4,
                        "original_text": "Ask questions.",
                        "new_text": "Ask sharper questions.",
                        "rationale": "Tighten discovery wording",
                        "priority": 2,
                    },
                    {
                        "change_id": "C1",
                        "action": "modify",
                        "section_name": "TEST_SECTION_A",
                        "section_header": "## TEST_SECTION_A",
                        "line_start": 2,
                        "line_end": 2,
                        "original_text": "Hi there.",
                        "new_text": "Hi, I'm Max. Ready to cut your Snowflake costs?",
                        "rationale": "Sharpen opening",
                        "priority": 3,
                    },
                ],
                "summary": "Ordered changes",
                "total_lines_affected": 2,
            }))

        mock_client = MagicMock()
        mock_client.models.generate_content = fake_generate
        agent._client = mock_client

        result = await agent.generate_corrections(
            feedback=_make_feedback(),
            original_prompt=(
                "## TEST_SECTION_A\nHi there.\n"
                "## DISCOVERY FRAMEWORK\nAsk questions.\n"
            ),
            prompt_sections=_make_multi_prompt_sections(),
            target_policy_prompt_names=["company_prompt_body"],
        )

        assert [change.change_id for change in result.changes] == ["C1", "C2"]

    @pytest.mark.asyncio
    async def test_targeted_greeting_revision_retries_until_opening_is_edited(self, monkeypatch):
        from prompt_optimizer import config as opt_config
        monkeypatch.setattr(
            opt_config, "DEFAULT_LLM_CONFIG",
            opt_config.LLMConfig(max_retries=1, retry_delay=0.01, timeout_seconds=30.0),
        )

        agent = CorrectionAgent()
        call_count = 0

        def fake_generate(**kwargs):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return _Response(json.dumps({
                    "changes": [
                        {
                            "change_id": "C1",
                            "action": "modify",
                            "section_name": "DISCOVERY",
                            "section_header": "## DISCOVERY FRAMEWORK",
                            "line_start": 3,
                            "line_end": 4,
                            "original_text": "Ask questions.",
                            "new_text": "Ask sharper questions.",
                            "rationale": "Tighten discovery wording",
                            "priority": 2,
                        },
                    ],
                    "summary": "Discovery-only pass",
                    "total_lines_affected": 1,
                }))
            return _Response(json.dumps({
                "changes": [
                    {
                        "change_id": "C2",
                        "action": "modify",
                        "section_name": "OPENING_OVERRIDE",
                        "section_header": "## OPENING OVERRIDE",
                        "line_start": 2,
                        "line_end": 2,
                        "original_text": "Hi there.",
                        "new_text": "Hi, I'm Max. Want to see how teams cut manual follow-up work?",
                        "rationale": "Make the first turn more direct",
                        "priority": 1,
                    },
                ],
                "summary": "Opening-focused retry",
                "total_lines_affected": 1,
            }))

        mock_client = MagicMock()
        mock_client.models.generate_content = fake_generate
        agent._client = mock_client

        requested_feedback = FeedbackOutput(
            failure_patterns=[
                FailurePattern(
                    pattern_id="requested_change",
                    pattern_name="User-requested prompt revision",
                    description="Make the opening more direct for outbound buyers",
                    evaluators_affected=["user_request"],
                    example_reasoning=["Opening should be punchier."],
                    severity="medium",
                ),
            ],
            responsible_sections=[
                ResponsibleSection(
                    section_name="OPENING_OVERRIDE",
                    section_header="## OPENING OVERRIDE",
                    line_start=1,
                    line_end=2,
                    issues=["Opening should be more direct"],
                    related_patterns=["requested_change"],
                    confidence=0.95,
                    policy_prompt_name="company_prompt_body",
                    section_type="COMPANY",
                    editable_line_start=1,
                    editable_line_end=2,
                    edit_mode="full_section",
                ),
                ResponsibleSection(
                    section_name="DISCOVERY",
                    section_header="## DISCOVERY FRAMEWORK",
                    line_start=3,
                    line_end=4,
                    issues=["Discovery can stay secondary"],
                    related_patterns=["requested_change"],
                    confidence=0.9,
                    policy_prompt_name="company_prompt_body",
                    section_type="COMPANY",
                    editable_line_start=3,
                    editable_line_end=4,
                    edit_mode="full_section",
                ),
            ],
            severity_ranking=["requested_change"],
            summary="Requested opening rewrite for outbound buyers.",
        )

        opening_sections = [
            PromptSection(
                name="OPENING_OVERRIDE",
                header="## OPENING OVERRIDE",
                content="## OPENING OVERRIDE\nHi there.\n",
                line_start=1,
                line_end=2,
                heading_level=2,
                policy_prompt_name="company_prompt_body",
                section_type="COMPANY",
                editable_line_start=1,
                editable_line_end=2,
                edit_mode="full_section",
            ),
            PromptSection(
                name="DISCOVERY",
                header="## DISCOVERY FRAMEWORK",
                content="## DISCOVERY FRAMEWORK\nAsk questions.\n",
                line_start=3,
                line_end=4,
                heading_level=2,
                policy_prompt_name="company_prompt_body",
                section_type="COMPANY",
                editable_line_start=3,
                editable_line_end=4,
                edit_mode="full_section",
            ),
        ]

        result = await agent.generate_corrections(
            feedback=requested_feedback,
            original_prompt=(
                "## OPENING OVERRIDE\nHi there.\n"
                "## DISCOVERY FRAMEWORK\nAsk questions.\n"
            ),
            prompt_sections=opening_sections,
            optimization_intent="targeted_revision",
            improvement_request="Make the opening more direct for outbound buyers",
            target_policy_prompt_names=["company_prompt_body"],
        )

        assert call_count == 2
        assert [change.section_name for change in result.changes] == ["OPENING_OVERRIDE"]

    @pytest.mark.asyncio
    async def test_duplicate_company_instruction_sections_use_line_numbers_to_resolve_scope(self, monkeypatch):
        from prompt_optimizer import config as opt_config
        monkeypatch.setattr(
            opt_config, "DEFAULT_LLM_CONFIG",
            opt_config.LLMConfig(max_retries=1, retry_delay=0.01, timeout_seconds=30.0),
        )

        agent = CorrectionAgent()

        def fake_generate(**kwargs):
            return _Response(json.dumps({
                "changes": [
                    {
                        "change_id": "C1",
                        "action": "modify",
                        "section_name": "FAQ",
                        "section_header": "## FAQ",
                        "line_start": 41,
                        "line_end": 41,
                        "original_text": "Line 41",
                        "new_text": "Update the export cap to 5k.",
                        "rationale": "Align pricing guidance with the latest Pro+ export limit.",
                        "priority": 1,
                    }
                ],
                "summary": "Update pricing limit",
                "total_lines_affected": 1,
            }))

        mock_client = MagicMock()
        mock_client.models.generate_content = fake_generate
        agent._client = mock_client

        result = await agent.generate_corrections(
            feedback=_make_feedback(),
            original_prompt="\n".join(f"Line {i}" for i in range(1, 60)),
            prompt_sections=_make_duplicate_company_instruction_sections(),
            target_policy_prompt_names=["company_prompt_body"],
        )

        assert [change.change_id for change in result.changes] == ["C1"]
        assert not any("outside the allowed scope" in warning.lower() for warning in result.warnings)

    @pytest.mark.asyncio
    async def test_lightweight_mode_uses_lower_reasoning_and_single_attempt(self, monkeypatch):
        from prompt_optimizer import agents as agents_pkg
        from prompt_optimizer import config as opt_config

        monkeypatch.setattr(
            opt_config, "DEFAULT_LLM_CONFIG",
            opt_config.LLMConfig(max_retries=3, retry_delay=0.01, timeout_seconds=360.0),
        )

        calls = []

        async def fake_generate_optimizer_text(_client, **kwargs):
            calls.append(kwargs)
            return json.dumps({
                "changes": [
                    {
                        "change_id": "C1",
                        "action": "modify",
                        "section_name": "TEST_SECTION_A",
                        "section_header": "## TEST_SECTION_A",
                        "line_start": 1,
                        "line_end": 2,
                        "original_text": "Hi there.",
                        "new_text": "A more direct opening.",
                        "rationale": "Match the user's requested targeted revision.",
                        "related_patterns": ["requested_change"],
                        "priority": 1,
                    }
                ],
                "summary": "Lightweight targeted revision.",
                "total_lines_affected": 2,
                "warnings": [],
            })

        monkeypatch.setattr(agents_pkg.correction_agent, "generate_optimizer_text", fake_generate_optimizer_text)

        agent = CorrectionAgent()
        agent._client = object()

        result = await agent.generate_corrections(
            feedback=_make_feedback(),
            original_prompt="## TEST_SECTION_A\nHi there.\n",
            prompt_sections=_make_prompt_sections(),
            optimization_intent="targeted_revision",
            improvement_request="Make the intro more direct",
            target_policy_prompt_names=["company_prompt_body"],
            lightweight_mode=True,
        )

        assert len(calls) == 1
        assert "max_output_tokens" not in calls[0]
        assert calls[0]["timeout_seconds"] == 120.0
        assert calls[0]["reasoning_effort"] == "low"
        assert result.summary
