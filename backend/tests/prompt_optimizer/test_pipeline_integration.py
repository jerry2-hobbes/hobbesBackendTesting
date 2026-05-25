"""
Integration test: feedback → correction → rewriter pipeline against a real prompt.

Uses a scrubbed production-style prompt fixture to verify that the prompt_service
parser, correction agent, and rewriter agent work end-to-end with real section
headers.  This catches drift between the parser/agents and the actual prompt
schema.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from prompt_optimizer.agents.correction_agent import CorrectionAgent
from prompt_optimizer.agents.rewriter_agent import RewriterAgent
from prompt_optimizer.schemas.models import (
    ChangeAction,
    CorrectionOutput,
    EvaluatorScore,
    FailurePattern,
    FeedbackOutput,
    LowScoreTrace,
    PromptChange,
    ResponsibleSection,
)
from prompt_optimizer.services.prompt_service import PromptSection, PromptService

FIXTURES_DIR = Path(__file__).parent / "fixtures"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _load_fixture_prompt() -> str:
    return (FIXTURES_DIR / "sales_agent_full_scrubbed.txt").read_text()


def _parse_fixture_sections(prompt_text: str) -> list[PromptSection]:
    """Parse the fixture prompt into sections using the real PromptService."""
    service = PromptService()
    return service.parse_sections(prompt_text)


class _Response:
    def __init__(self, text: str):
        self.text = text


# ===========================================================================
# Parser sanity – fixture prompt is correctly parsed
# ===========================================================================


class TestFixturePromptParsing:

    def test_parser_finds_known_sections(self):
        prompt_text = _load_fixture_prompt()
        sections = _parse_fixture_sections(prompt_text)
        section_names = {s.name for s in sections}

        expected = {
            "SCOPE_BOUNDARIES",
            "VOICE_CONVERSATION_RULES",
            "OPENING_OVERRIDE",
            "DISCOVERY_FRAMEWORK",
            "FAQ",
            "OBJECTION_HANDLING",
            "BOOKING",
            "TOOLS_AND_ACTION_POLICY",
            "ORGANIZATION_TOOL_PREFERENCES",
        }
        assert expected.issubset(section_names), (
            f"Missing sections: {expected - section_names}"
        )

    def test_discovery_section_has_content(self):
        sections = _parse_fixture_sections(_load_fixture_prompt())
        discovery = next(s for s in sections if s.name == "DISCOVERY_FRAMEWORK")
        assert "discovery questions" in discovery.content.lower()
        assert discovery.line_start > 0
        assert discovery.line_end > discovery.line_start


# ===========================================================================
# Pipeline: correction → rewriter with mocked LLM on real prompt structure
# ===========================================================================


class TestCorrectionRewriterPipeline:

    @pytest.mark.asyncio
    async def test_modify_discovery_section_end_to_end(self, monkeypatch):
        """
        Happy-path: MODIFY against a real ## DISCOVERY FRAMEWORK section.
        The correction agent produces a change, the rewriter applies it, and
        the result contains the updated text.
        """
        from prompt_optimizer import config as opt_config

        monkeypatch.setattr(
            opt_config,
            "DEFAULT_LLM_CONFIG",
            opt_config.LLMConfig(max_retries=1, retry_delay=0.01, timeout_seconds=30.0),
        )

        prompt_text = _load_fixture_prompt()
        sections = _parse_fixture_sections(prompt_text)
        discovery = next(s for s in sections if s.name == "DISCOVERY_FRAMEWORK")

        feedback = FeedbackOutput(
            failure_patterns=[
                FailurePattern(
                    pattern_id="P1",
                    pattern_name="Weak discovery questions",
                    description="Discovery questions are too generic.",
                    evaluators_affected=["Sales Discovery Validator Dataset"],
                    example_reasoning=["Questions lack specificity."],
                    severity="high",
                )
            ],
            responsible_sections=[
                ResponsibleSection(
                    section_name=discovery.name,
                    section_header=discovery.header,
                    line_start=discovery.line_start,
                    line_end=discovery.line_end,
                    issues=["Questions too generic"],
                    related_patterns=["P1"],
                    confidence=0.9,
                )
            ],
            severity_ranking=["P1"],
            summary="Discovery questions need sharpening.",
        )

        new_discovery_text = (
            "Ask 2 focused discovery questions before any demo:\n"
            "1. What specific workflow is causing the most friction today?\n"
            "2. How many people on your team touch this process weekly?\n"
            "Use the answers to select the most relevant demo path."
        )

        def fake_generate(**kwargs):
            return _Response(
                json.dumps(
                    {
                        "changes": [
                            {
                                "change_id": "C1",
                                "action": "modify",
                                "section_name": "DISCOVERY_FRAMEWORK",
                                "section_header": "## DISCOVERY FRAMEWORK",
                                "line_start": discovery.line_start,
                                "line_end": discovery.line_end,
                                "original_text": discovery.content,
                                "new_text": "## DISCOVERY FRAMEWORK\n" + new_discovery_text,
                                "rationale": "Sharpen discovery questions for specificity.",
                                "priority": 1,
                            }
                        ],
                        "summary": "Improved discovery questions for specificity.",
                    }
                )
            )

        mock_client = MagicMock()
        mock_client.models.generate_content = fake_generate

        correction_agent = CorrectionAgent()
        correction_agent._client = mock_client

        corrections = await correction_agent.generate_corrections(
            feedback=feedback,
            original_prompt=prompt_text,
            prompt_sections=sections,
        )

        assert len(corrections.changes) >= 1
        assert corrections.changes[0].action == ChangeAction.MODIFY

        rewriter = RewriterAgent()
        result = rewriter.apply_changes(prompt_text, corrections)

        assert "What specific workflow" in result.updated_prompt
        assert "## DISCOVERY FRAMEWORK" in result.updated_prompt
        assert "## FAQ" in result.updated_prompt
        assert result.changes_applied
