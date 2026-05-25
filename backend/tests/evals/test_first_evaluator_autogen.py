"""Tests for the first-interview evaluator autogeneration helper.

Focus is on the pure selection/ranking logic and the orchestrator's guard
behavior. The actual builder LLM call is always patched out.
"""

from __future__ import annotations

from typing import Any

import pytest

from evals import first_evaluator_autogen as autogen
from evals.evaluator_builder_agent import BuilderOutput


# ---------------------------------------------------------------------------
# _select_topic_summaries — pure ranking + filtering
# ---------------------------------------------------------------------------


def _topic(*, topic_name: str, summary: str, confirmed: bool, confidence: float, updated_at: str = "2026-05-01T00:00:00+00:00") -> dict[str, Any]:
    return {
        "topic_name": topic_name,
        "summary": summary,
        "confirmed": confirmed,
        "confidence_level": confidence,
        "updated_at": updated_at,
    }


def test_select_topic_summaries_filters_unconfirmed():
    ctx = {
        "knowledge_profile": {
            "confirmed_topic_summaries": {
                "pricing": _topic(topic_name="Pricing", summary="custom", confirmed=True, confidence=0.9),
                "open_question_0": _topic(topic_name="Follow-up 1", summary="x", confirmed=False, confidence=0.0),
            }
        }
    }
    out = autogen._select_topic_summaries(ctx)
    assert [topic_id for topic_id, _ in out] == ["pricing"]


def test_select_topic_summaries_drops_empty_summaries():
    ctx = {
        "knowledge_profile": {
            "confirmed_topic_summaries": {
                "pricing": _topic(topic_name="Pricing", summary="real", confirmed=True, confidence=0.9),
                "branding": _topic(topic_name="Branding", summary="   ", confirmed=True, confidence=0.95),
                "no_summary": {"topic_name": "X", "confirmed": True, "confidence_level": 0.99},
            }
        }
    }
    out = autogen._select_topic_summaries(ctx)
    assert [topic_id for topic_id, _ in out] == ["pricing"]


def test_select_topic_summaries_ranks_by_confidence_then_caps():
    # Build 6 confirmed topics, ensure cap of 4 and confidence-desc ordering.
    confidences = [
        ("a", 0.5),
        ("b", 0.95),
        ("c", 0.7),
        ("d", 0.9),
        ("e", 0.8),
        ("f", 0.6),
    ]
    summaries = {
        topic_id: _topic(topic_name=topic_id.upper(), summary="real", confirmed=True, confidence=conf)
        for topic_id, conf in confidences
    }
    ctx = {"knowledge_profile": {"confirmed_topic_summaries": summaries}}

    out = autogen._select_topic_summaries(ctx)

    assert [topic_id for topic_id, _ in out] == ["b", "d", "e", "c"]
    assert len(out) == autogen.MAX_TOPIC_CRITERIA


def test_select_topic_summaries_tiebreaks_by_updated_at_then_topic_id():
    summaries = {
        "alpha":   _topic(topic_name="A", summary="r", confirmed=True, confidence=0.8, updated_at="2026-01-01T00:00:00+00:00"),
        "bravo":   _topic(topic_name="B", summary="r", confirmed=True, confidence=0.8, updated_at="2026-05-01T00:00:00+00:00"),
        "charlie": _topic(topic_name="C", summary="r", confirmed=True, confidence=0.8, updated_at="2026-05-01T00:00:00+00:00"),
    }
    ctx = {"knowledge_profile": {"confirmed_topic_summaries": summaries}}

    out = autogen._select_topic_summaries(ctx)

    # bravo and charlie share the latest updated_at; tiebreak by topic_id asc.
    assert [topic_id for topic_id, _ in out] == ["bravo", "charlie", "alpha"]


# ---------------------------------------------------------------------------
# auto_generate_first_evaluator — orchestrator guards
# ---------------------------------------------------------------------------


class _StubExistingService:
    def __init__(self, existing: list[Any] | None = None):
        self._existing = existing or []
        self.create_eval_set_calls: list[dict[str, Any]] = []
        self.create_set_version_calls: list[dict[str, Any]] = []

    async def list_eval_sets_for_org(self, organization_id: str):
        return self._existing

    async def create_eval_set(self, **kwargs):
        self.create_eval_set_calls.append(kwargs)

        class _Set:
            id = "set-1"
            active_version_id = None
            extra_metadata: Any = None

        return _Set()

    async def create_set_version(self, **kwargs):
        self.create_set_version_calls.append(kwargs)
        return None, []


class _StubContextService:
    def __init__(self, context: dict[str, Any] | None):
        self._context = context

    def __call__(self, _session):
        return self

    async def build_context(self, *, organization_id, interviewer_id):
        return self._context


class _StubAgent:
    def __init__(self, results: list[BuilderOutput | Exception]):
        self._results = list(results)
        self.calls: list[dict[str, Any]] = []

    async def generate(self, description, name_hint=None, *, training_context=None, **kwargs):
        self.calls.append({"description": description, "name_hint": name_hint})
        if not self._results:
            raise AssertionError("agent.generate called more times than fixtures provide")
        nxt = self._results.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


class _StubSession:
    """Minimal async-context stub providing the bits the helper touches."""

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    async def commit(self):
        return None


@pytest.fixture
def patched_helper(monkeypatch):
    """Patch the seams used by ``auto_generate_first_evaluator``.

    Returns the wired-up doubles so tests can assert on call counts and
    swap individual stubs.
    """
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")

    state: dict[str, Any] = {
        "service": _StubExistingService(),
        "context": {"knowledge_profile": {"confirmed_topic_summaries": {}}},
        "agent_results": [],
    }

    monkeypatch.setattr(
        "db.postgres.postgres_session.get_postgres_session",
        lambda: _StubSession(),
    )
    monkeypatch.setattr(
        "evals.custom_eval_service.CustomEvalService",
        lambda _session: state["service"],
    )
    monkeypatch.setattr(
        "evals.training_eval_context_service.TrainingEvalContextService",
        lambda _session: _StubContextService(state["context"]),
    )
    monkeypatch.setattr(
        "evals.evaluator_builder_agent.EvaluatorBuilderAgent",
        lambda: _StubAgent(state["agent_results"]),
    )
    return state


def _builder_output(name: str) -> BuilderOutput:
    slug = name.lower().replace(" ", "_").replace("-", "_")
    return BuilderOutput(
        suggested_name=name,
        suggested_slug=slug,
        suggested_description=f"{name} judge",
        rubric=f"Judge rubric for {name}\n{{transcript}}",
        key_checkpoints=[f"check {name}"],
        diagnostic_tags=[slug],
    )


@pytest.mark.asyncio
async def test_skips_when_org_already_has_eval_set(patched_helper):
    patched_helper["service"] = _StubExistingService(existing=["existing-set"])

    await autogen.auto_generate_first_evaluator(
        organization_id="org-1",
        interviewer_id="iv-1",
        triggered_by_session_id="sess-1",
        actor_user_id=None,
    )

    assert patched_helper["service"].create_eval_set_calls == []
    assert patched_helper["service"].create_set_version_calls == []


@pytest.mark.asyncio
async def test_skips_when_training_context_is_missing(patched_helper):
    patched_helper["context"] = None

    await autogen.auto_generate_first_evaluator(
        organization_id="org-1",
        interviewer_id="iv-1",
        triggered_by_session_id="sess-1",
        actor_user_id=None,
    )

    assert patched_helper["service"].create_eval_set_calls == []


@pytest.mark.asyncio
async def test_skips_when_gemini_key_missing(monkeypatch, patched_helper):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)

    await autogen.auto_generate_first_evaluator(
        organization_id="org-1",
        interviewer_id="iv-1",
        triggered_by_session_id="sess-1",
        actor_user_id=None,
    )

    assert patched_helper["service"].create_eval_set_calls == []


@pytest.mark.asyncio
async def test_persists_global_only_when_no_topics(patched_helper):
    # Empty topic summaries → only the global criterion fires.
    patched_helper["context"] = {
        "knowledge_profile": {"confirmed_topic_summaries": {}}
    }
    patched_helper["agent_results"] = [_builder_output("Grounded helpfulness")]

    await autogen.auto_generate_first_evaluator(
        organization_id="org-1",
        interviewer_id="iv-1",
        triggered_by_session_id="sess-1",
        actor_user_id=None,
    )

    service = patched_helper["service"]
    assert len(service.create_eval_set_calls) == 1
    assert len(service.create_set_version_calls) == 1
    payloads = service.create_set_version_calls[0]["criteria_payloads"]
    assert len(payloads) == 1
    assert payloads[0]["metadata"]["kind"] == "global"
    assert payloads[0]["metadata"]["generated_by"] == autogen.GENERATED_BY


@pytest.mark.asyncio
async def test_persists_global_plus_topic_criteria_in_confidence_order(patched_helper):
    patched_helper["context"] = {
        "knowledge_profile": {
            "confirmed_topic_summaries": {
                "pricing":  _topic(topic_name="Pricing",  summary="P guidance", confirmed=True,  confidence=0.95),
                "branding": _topic(topic_name="Branding", summary="B guidance", confirmed=True,  confidence=0.80),
                "ignored":  _topic(topic_name="Ignored",  summary="x",          confirmed=False, confidence=0.99),
            }
        }
    }
    patched_helper["agent_results"] = [
        _builder_output("Grounded helpfulness"),
        _builder_output("Pricing"),
        _builder_output("Branding"),
    ]

    await autogen.auto_generate_first_evaluator(
        organization_id="org-1",
        interviewer_id="iv-1",
        triggered_by_session_id="sess-7",
        actor_user_id="user-1",
    )

    service = patched_helper["service"]
    payloads = service.create_set_version_calls[0]["criteria_payloads"]

    assert [p["name"] for p in payloads] == ["Grounded helpfulness", "Pricing", "Branding"]
    assert payloads[0]["metadata"]["kind"] == "global"
    assert payloads[0]["metadata"].get("source_topic_id") is None
    assert payloads[1]["metadata"]["source_topic_id"] == "pricing"
    assert payloads[2]["metadata"]["source_topic_id"] == "branding"
    # Filtered out: unconfirmed entries never appear.
    assert all(p["metadata"].get("source_topic_id") != "ignored" for p in payloads)
    # Triggered-by tag flows through.
    assert all(p["metadata"]["triggered_by_session_id"] == "sess-7" for p in payloads)


@pytest.mark.asyncio
async def test_partial_failure_persists_remaining_criteria(patched_helper):
    patched_helper["context"] = {
        "knowledge_profile": {
            "confirmed_topic_summaries": {
                "pricing":  _topic(topic_name="Pricing",  summary="P", confirmed=True, confidence=0.95),
                "branding": _topic(topic_name="Branding", summary="B", confirmed=True, confidence=0.80),
            }
        }
    }
    patched_helper["agent_results"] = [
        _builder_output("Grounded helpfulness"),
        RuntimeError("Gemini blew up on Pricing"),
        _builder_output("Branding"),
    ]

    await autogen.auto_generate_first_evaluator(
        organization_id="org-1",
        interviewer_id="iv-1",
        triggered_by_session_id="sess-1",
        actor_user_id=None,
    )

    payloads = patched_helper["service"].create_set_version_calls[0]["criteria_payloads"]
    assert [p["name"] for p in payloads] == ["Grounded helpfulness", "Branding"]
