import asyncio

from prompt_optimizer.agents.feedback_agent import FeedbackAgent
from prompt_optimizer.schemas.models import EvaluatorScore, LowScoreTrace
from prompt_optimizer.services.prompt_service import PromptSection


class _Response:
    def __init__(self, text: str):
        self.text = text


class _FlakyClient:
    def __init__(self):
        self.calls = 0
        self.models = self

    def generate_content(self, **kwargs):
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError("503 UNAVAILABLE")
        return _Response(
            """
            {
              "failure_patterns": [
                {
                  "pattern_id": "P1",
                  "pattern_name": "Discovery omitted",
                  "description": "Agent skipped discovery questions",
                  "evaluators_affected": ["Sales Discovery Validator Dataset"],
                  "example_reasoning": ["Agent moved to pitch too early"],
                  "severity": "high"
                }
              ],
              "responsible_sections": [
                {
                  "section_name": "DISCOVERY",
                  "section_header": "## DISCOVERY FRAMEWORK",
                  "line_start": 10,
                  "line_end": 30,
                  "issues": ["Add explicit discovery gate"],
                  "related_patterns": ["P1"],
                  "confidence": 0.9,
                  "recommended_action": "modify",
                  "change_strategy": "modify_existing"
                }
              ],
              "severity_ranking": ["P1"],
              "summary": "Discovery needs stronger guardrails."
            }
            """
        )


class _AlwaysFailClient:
    def __init__(self):
        self.models = self

    def generate_content(self, **kwargs):
        raise RuntimeError("503 UNAVAILABLE")


def _sample_low_score_trace() -> LowScoreTrace:
    return LowScoreTrace(
        trace_id="trace-1",
        low_score_evaluators=[
            EvaluatorScore(
                evaluator_name="Sales Discovery Validator Dataset",
                score=0.35,
                raw_score=35.0,
                reasoning="Agent did not ask any targeted discovery questions.",
            )
        ],
        all_scores=[],
        transcript="Agent pitched immediately.",
    )


def _sample_sections() -> list[PromptSection]:
    return [
        PromptSection(
            name="DISCOVERY",
            header="## DISCOVERY FRAMEWORK",
            content="Ask 1-2 focused discovery questions before demo.",
            line_start=40,
            line_end=70,
        ),
        PromptSection(
            name="BOOKING",
            header="## BOOKING GUIDANCE",
            content="Handle meeting booking near the end.",
            line_start=120,
            line_end=150,
        ),
    ]


def test_feedback_agent_retries_transient_model_errors(monkeypatch):
    agent = FeedbackAgent()
    flaky = _FlakyClient()
    monkeypatch.setattr(agent, "_get_client", lambda: flaky)

    output = asyncio.run(
        agent.analyze(
            low_score_traces=[_sample_low_score_trace()],
            prompt_sections=_sample_sections(),
            score_threshold=0.6,
        )
    )

    assert flaky.calls == 2
    assert len(output.failure_patterns) == 1
    assert output.failure_patterns[0].pattern_name == "Discovery omitted"
    assert output.responsible_sections[0].recommended_action == "modify"
    assert output.responsible_sections[0].change_strategy == "modify_existing"


def test_feedback_agent_falls_back_to_reasoning_when_model_unavailable(monkeypatch):
    agent = FeedbackAgent()
    monkeypatch.setattr(agent, "_get_client", lambda: _AlwaysFailClient())

    output = asyncio.run(
        agent.analyze(
            low_score_traces=[_sample_low_score_trace()],
            prompt_sections=_sample_sections(),
            score_threshold=0.6,
        )
    )

    assert output.failure_patterns
    assert output.responsible_sections
    assert "fallback analysis generated" in output.summary.lower()
    assert output.failure_patterns[0].evaluators_affected == [
        "Sales Discovery Validator Dataset"
    ]


def test_feedback_agent_treats_asyncio_timeout_as_transient():
    agent = FeedbackAgent()

    assert agent._is_transient_llm_error(asyncio.TimeoutError())
