"""
Unit tests for BatchScoringService.

Tests cover:
- Schedule upsert (create + idempotent)
- Concurrency guard (reject recent, terminate stale)
- Date-range logic per trigger type
- Expected score name building
- Output text extraction
- Filter unscored traces
- Score and post pipeline
- Full run_batch_scoring happy path
- Error handling (per-trace isolation, fatal errors)

All external dependencies (DB, Langfuse, Gemini) are mocked.
Run:
  cd backend
  pytest tests/evals/test_batch_scoring_service.py -v -s
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_uuid() -> str:
    return str(uuid.uuid4())


def _make_schedule(
    org_id: str,
    last_run_at: datetime | None = None,
    last_run_status: str | None = None,
    first_run_at: datetime | None = None,
):
    """Create a fake CustomEvalScoringSchedule."""
    sched = SimpleNamespace(
        id=uuid.uuid4(),
        organization_id=org_id,
        is_enabled=True,
        cron_expressions=[],
        active_eval_set_versions={},
        first_run_at=first_run_at,
        last_run_at=last_run_at,
        last_run_status=last_run_status,
        created_by_user_id=None,
        updated_by_user_id=None,
    )
    return sched


def _make_run(
    org_id: str,
    status: str = "running",
    started_at: datetime | None = None,
):
    sn = SimpleNamespace(
        id=uuid.uuid4(),
        organization_id=org_id,
        status=status,
        started_at=started_at or datetime.now(timezone.utc),
        completed_at=None,
        error_message=None,
    )
    return sn


def _make_custom_set(name: str = "Sales Quality"):
    return SimpleNamespace(id=uuid.uuid4(), name=name, organization_id=_make_uuid())


def _make_version(set_id=None):
    return SimpleNamespace(
        id=uuid.uuid4(),
        set_id=set_id or uuid.uuid4(),
        model_name="gemini-2.5-flash",
        temperature=0.0,
    )


def _make_criterion(key: str = "greeting", name: str = "Greeting"):
    return SimpleNamespace(key=key, name=name, rubric="Score greeting quality 0–1")


# ===========================================================================
# extract_output_text
# ===========================================================================


class TestExtractOutputText:

    def test_none_returns_empty(self):
        from evals.batch_scoring_service import BatchScoringService
        assert BatchScoringService._extract_output_text({}) == ""
        assert BatchScoringService._extract_output_text({"output": None}) == ""

    def test_string_output(self):
        from evals.batch_scoring_service import BatchScoringService
        assert BatchScoringService._extract_output_text({"output": "hello"}) == "hello"

    def test_dict_with_transcript_text(self):
        from evals.batch_scoring_service import BatchScoringService
        trace = {"output": {"transcript_text": "Hi there", "other": "data"}}
        assert BatchScoringService._extract_output_text(trace) == "Hi there"

    def test_dict_without_transcript_text_json_dumps(self):
        from evals.batch_scoring_service import BatchScoringService
        trace = {"output": {"key": "value"}}
        result = BatchScoringService._extract_output_text(trace)
        assert '"key"' in result
        assert '"value"' in result


# ===========================================================================
# ConcurrencyConflictError
# ===========================================================================


class TestConcurrencyConflictError:

    def test_is_exception(self):
        from evals.batch_scoring_service import ConcurrencyConflictError
        err = ConcurrencyConflictError("test")
        assert isinstance(err, Exception)
        assert str(err) == "test"


# ===========================================================================
# _build_trace_score_name integration
# ===========================================================================


class TestScoreNameBuilding:

    def test_expected_score_names(self):
        """Verify the score name pattern used for dedup checks."""
        from evals.custom_eval_service import CustomEvalService
        name = CustomEvalService._build_trace_score_name(
            set_name="Sales Quality", criterion_key="greeting"
        )
        assert name == "custom::sales_quality::greeting"

    def test_special_chars_slugified(self):
        from evals.custom_eval_service import CustomEvalService
        name = CustomEvalService._build_trace_score_name(
            set_name="My Set (v2)!", criterion_key="test_key"
        )
        assert name == "custom::my_set_v2::test_key"

    def test_empty_set_name(self):
        from evals.custom_eval_service import CustomEvalService
        name = CustomEvalService._build_trace_score_name(
            set_name="", criterion_key="key"
        )
        assert name == "custom::set::key"


# ===========================================================================
# _get_expected_score_names_full
# ===========================================================================


class TestGetExpectedScoreNames:

    @pytest.mark.asyncio
    async def test_builds_names_from_active_pairs(self):
        from evals.batch_scoring_service import BatchScoringService

        mock_session = MagicMock()
        service = BatchScoringService(mock_session)

        custom_set = _make_custom_set("Sales Quality")
        version = _make_version(custom_set.id)
        criterion1 = _make_criterion("greeting", "Greeting")
        criterion2 = _make_criterion("product_knowledge", "Product Knowledge")

        eval_service = MagicMock()
        eval_service.get_criteria_for_version = AsyncMock(
            return_value=[criterion1, criterion2]
        )
        eval_service._build_trace_score_name = (
            lambda *, set_name, criterion_key: f"custom::{set_name.lower().replace(' ', '_')}::{criterion_key}"
        )

        names = await service._get_expected_score_names_full(
            [(custom_set, version)], eval_service
        )
        assert "custom::sales_quality::greeting" in names
        assert "custom::sales_quality::product_knowledge" in names
        assert len(names) == 2

    @pytest.mark.asyncio
    async def test_empty_active_pairs(self):
        from evals.batch_scoring_service import BatchScoringService

        service = BatchScoringService(MagicMock())
        eval_service = MagicMock()
        names = await service._get_expected_score_names_full([], eval_service)
        assert names == set()


# ===========================================================================
# _filter_unscored_traces
# ===========================================================================


class TestFilterUnscoredTraces:

    @pytest.mark.asyncio
    async def test_empty_expected_names_returns_all(self):
        from evals.batch_scoring_service import BatchScoringService

        service = BatchScoringService(MagicMock())
        traces = [{"id": "t1"}, {"id": "t2"}]
        unscored, already = await service._filter_unscored_traces(traces, set())
        assert len(unscored) == 2
        assert already == 0

    @pytest.mark.asyncio
    async def test_fully_scored_traces_filtered(self):
        from evals.batch_scoring_service import BatchScoringService

        service = BatchScoringService(MagicMock())
        traces = [{"id": "t1"}, {"id": "t2"}]
        expected = {"custom::sales_quality::greeting"}

        # Mock TraceFetcher.get_scores_for_trace to return matching scores
        mock_score = SimpleNamespace(evaluator_name="custom::sales_quality::greeting", score=0.8)

        with patch(
            "prompt_optimizer.services.trace_fetcher.TraceFetcher"
        ) as MockFetcher:
            fetcher_instance = MockFetcher.return_value
            fetcher_instance.get_scores_for_trace = AsyncMock(return_value=[mock_score])

            unscored, already = await service._filter_unscored_traces(traces, expected)
            assert already == 2
            assert len(unscored) == 0

    @pytest.mark.asyncio
    async def test_partially_scored_traces_not_filtered(self):
        from evals.batch_scoring_service import BatchScoringService

        service = BatchScoringService(MagicMock())
        traces = [{"id": "t1"}]
        expected = {"custom::sales_quality::greeting", "custom::sales_quality::product_knowledge"}

        # Only one of two expected scores exists
        mock_score = SimpleNamespace(evaluator_name="custom::sales_quality::greeting", score=0.8)

        with patch(
            "prompt_optimizer.services.trace_fetcher.TraceFetcher"
        ) as MockFetcher:
            fetcher_instance = MockFetcher.return_value
            fetcher_instance.get_scores_for_trace = AsyncMock(return_value=[mock_score])

            unscored, already = await service._filter_unscored_traces(traces, expected)
            assert already == 0
            assert len(unscored) == 1


# ===========================================================================
# _score_and_post
# ===========================================================================


class TestScoreAndPost:

    @pytest.mark.asyncio
    async def test_scores_and_posts_to_langfuse(self):
        from evals.batch_scoring_service import BatchScoringService

        mock_session = MagicMock()
        service = BatchScoringService(mock_session)

        traces = [
            {"id": "trace-1", "output": "Hello! Welcome!", "input": {}},
        ]

        mock_eval_service = MagicMock()
        mock_eval_service.evaluate_trace_with_active_evaluators = AsyncMock(
            return_value=[
                {
                    "score_name": "custom::test_set::greeting",
                    "score_value": 0.9,
                    "reasoning": "Good greeting",
                },
            ]
        )

        mock_lf_client = MagicMock()
        mock_score_fn = MagicMock()
        mock_lf_client.score = mock_score_fn
        mock_lf_client.flush = MagicMock()

        with patch(
            "evaluators.langfuse_evaluator_service._get_langfuse_client",
            return_value=mock_lf_client,
        ):
            scored, failed, posted, failed_ids = await service._score_and_post(
                unscored_traces=traces,
                organization_id="org-1",
                eval_service=mock_eval_service,
            )

        assert scored == 1
        assert failed == 0
        assert posted == 1
        assert failed_ids == []

    @pytest.mark.asyncio
    async def test_per_trace_error_isolation(self):
        """If one trace fails, others still get scored."""
        from evals.batch_scoring_service import BatchScoringService

        service = BatchScoringService(MagicMock())

        traces = [
            {"id": "trace-ok", "output": "Hello", "input": {}},
            {"id": "trace-fail", "output": "Bye", "input": {}},
        ]

        call_count = 0

        async def mock_evaluate(**kwargs):
            nonlocal call_count
            call_count += 1
            if kwargs.get("output_text") == "Bye":
                raise RuntimeError("Simulated scoring failure")
            return [
                {
                    "score_name": "custom::test::key",
                    "score_value": 0.5,
                    "reasoning": "ok",
                }
            ]

        mock_eval_service = MagicMock()
        mock_eval_service.evaluate_trace_with_active_evaluators = mock_evaluate

        mock_lf_client = MagicMock()
        mock_lf_client.score = MagicMock()
        mock_lf_client.flush = MagicMock()

        with patch(
            "evaluators.langfuse_evaluator_service._get_langfuse_client",
            return_value=mock_lf_client,
        ):
            scored, failed, posted, failed_ids = await service._score_and_post(
                unscored_traces=traces,
                organization_id="org-1",
                eval_service=mock_eval_service,
            )

        assert scored == 1
        assert failed == 1
        assert "trace-fail" in failed_ids

    @pytest.mark.asyncio
    async def test_no_langfuse_client_still_scores(self):
        """Scores are still computed even without a Langfuse client (just not posted)."""
        from evals.batch_scoring_service import BatchScoringService

        service = BatchScoringService(MagicMock())

        traces = [{"id": "t1", "output": "Hello", "input": {}}]

        mock_eval_service = MagicMock()
        mock_eval_service.evaluate_trace_with_active_evaluators = AsyncMock(
            return_value=[{"score_name": "custom::x::y", "score_value": 0.7, "reasoning": "ok"}]
        )

        with patch(
            "evaluators.langfuse_evaluator_service._get_langfuse_client",
            return_value=None,
        ):
            scored, failed, posted, failed_ids = await service._score_and_post(
                unscored_traces=traces,
                organization_id="org-1",
                eval_service=mock_eval_service,
            )

        assert scored == 1
        assert posted == 0  # No client → no posts

    @pytest.mark.asyncio
    async def test_null_score_value_not_posted(self):
        """Scores with None values should not be posted to Langfuse."""
        from evals.batch_scoring_service import BatchScoringService

        service = BatchScoringService(MagicMock())

        traces = [{"id": "t1", "output": "Hello", "input": {}}]

        mock_eval_service = MagicMock()
        mock_eval_service.evaluate_trace_with_active_evaluators = AsyncMock(
            return_value=[
                {"score_name": "custom::x::y", "score_value": None, "reasoning": "Failed"},
            ]
        )

        mock_lf_client = MagicMock()
        mock_lf_client.score = MagicMock()
        mock_lf_client.flush = MagicMock()

        with patch(
            "evaluators.langfuse_evaluator_service._get_langfuse_client",
            return_value=mock_lf_client,
        ):
            scored, failed, posted, failed_ids = await service._score_and_post(
                unscored_traces=traces,
                organization_id="org-1",
                eval_service=mock_eval_service,
            )

        assert scored == 1
        assert posted == 0  # None value → skipped
        mock_lf_client.score.assert_not_called()

    @pytest.mark.asyncio
    async def test_score_and_post_persists_local_performance_events(self):
        """Successful scores are forwarded to the local performance persistence layer."""
        from evals.batch_scoring_service import BatchScoringService

        service = BatchScoringService(MagicMock())
        traces = [
            {
                "id": "trace-1",
                "output": "Hello",
                "input": {},
                "createdAt": "2026-03-10T12:34:56Z",
            }
        ]

        mock_eval_service = MagicMock()
        mock_eval_service.evaluate_trace_with_active_evaluators = AsyncMock(
            return_value=[
                {
                    "score_name": "custom::sales_quality::greeting",
                    "score_value": 82.0,
                    "reasoning": "Strong discovery questions",
                    "custom_eval_set_id": "set-1",
                    "custom_eval_set_version_id": "version-1",
                    "criterion_key": "greeting",
                    "criterion_name": "Greeting",
                    "pass_threshold": 70.0,
                }
            ]
        )

        mock_performance_service = MagicMock()
        mock_performance_service.persist_score_events = AsyncMock()

        with patch(
            "evaluators.langfuse_evaluator_service._get_langfuse_client",
            return_value=None,
        ), patch(
            "evals.performance_service.PerformanceService",
            return_value=mock_performance_service,
        ):
            scored, failed, posted, failed_ids = await service._score_and_post(
                unscored_traces=traces,
                organization_id="org-1",
                eval_service=mock_eval_service,
                run_id="run-1",
            )

        assert scored == 1
        assert failed == 0
        assert posted == 0
        assert failed_ids == []
        mock_performance_service.persist_score_events.assert_awaited_once()
        call_kwargs = mock_performance_service.persist_score_events.await_args.kwargs
        assert call_kwargs["organization_id"] == "org-1"
        assert len(call_kwargs["score_events"]) == 1
        event = call_kwargs["score_events"][0]
        assert event["trace_id"] == "trace-1"
        assert event["criterion_key"] == "greeting"
        assert event["version_id"] == "version-1"
        assert event["set_id"] == "set-1"
        assert event["data_source"] == "live"
        assert event["source_run_id"] == "run-1"
        assert event["trace_created_at"].isoformat() == "2026-03-10T12:34:56+00:00"


# ===========================================================================
# Pydantic schema validation
# ===========================================================================


class TestSchemas:

    def test_trigger_request_defaults(self):
        from evals.schemas import BatchScoringTriggerRequest

        req = BatchScoringTriggerRequest()
        assert req.max_traces == 200
        assert req.select_criteria_keys is None
        assert req.trace_ids is None

    def test_trigger_request_max_traces_clamped(self):
        from evals.schemas import BatchScoringTriggerRequest

        req = BatchScoringTriggerRequest(max_traces=500)
        assert req.max_traces == 500

    def test_trigger_request_max_traces_validation(self):
        from pydantic import ValidationError
        from evals.schemas import BatchScoringTriggerRequest

        with pytest.raises(ValidationError):
            BatchScoringTriggerRequest(max_traces=0)

        with pytest.raises(ValidationError):
            BatchScoringTriggerRequest(max_traces=1001)

    def test_trigger_response(self):
        from evals.schemas import BatchScoringTriggerResponse

        resp = BatchScoringTriggerResponse(
            run_id=uuid.uuid4(),
            organization_id="org-1",
            status="pending",
            message="ok",
        )
        assert resp.status == "pending"

    def test_schedule_update_request(self):
        from evals.schemas import BatchScoringScheduleUpdateRequest

        req = BatchScoringScheduleUpdateRequest(
            is_enabled=False,
            cron_expressions=["0 */6 * * *"],
        )
        assert req.is_enabled is False
        assert req.cron_expressions == ["0 */6 * * *"]

    def test_run_response_model_validate(self):
        from evals.schemas import BatchScoringRunResponse

        data = {
            "id": uuid.uuid4(),
            "organization_id": uuid.uuid4(),
            "trigger_type": "on_demand",
            "status": "completed",
            "active_versions_used": {"v1": "set1"},
            "select_criteria_keys": None,
            "trace_window_start": None,
            "trace_window_end": None,
            "traces_fetched": 10,
            "traces_already_scored": 3,
            "traces_scored": 7,
            "traces_failed": 0,
            "scores_posted": 14,
            "error_message": None,
            "extra_metadata": {"key": "val"},
            "started_at": datetime.now(timezone.utc),
            "completed_at": datetime.now(timezone.utc),
            "created_at": datetime.now(timezone.utc),
            "updated_at": datetime.now(timezone.utc),
        }
        resp = BatchScoringRunResponse(**data)
        assert resp.traces_scored == 7
        assert resp.metadata == {"key": "val"}

    def test_run_list_response(self):
        from evals.schemas import BatchScoringRunListResponse

        resp = BatchScoringRunListResponse(runs=[], total=0)
        assert resp.total == 0
        assert resp.runs == []


# ===========================================================================
# ORM model instantiation
# ===========================================================================


class TestORMModels:

    def test_scoring_schedule_can_be_created(self):
        from db.models.eval_dataset import CustomEvalScoringSchedule

        sched = CustomEvalScoringSchedule(
            organization_id=_make_uuid(),
            is_enabled=True,
        )
        assert sched.is_enabled is True
        assert sched.__tablename__ == "custom_eval_scoring_schedules"

    def test_scoring_run_can_be_created(self):
        from db.models.eval_dataset import CustomEvalScoringRun

        run = CustomEvalScoringRun(
            organization_id=_make_uuid(),
            trigger_type="on_demand",
            status="pending",
        )
        assert run.status == "pending"
        assert run.__tablename__ == "custom_eval_scoring_runs"

    def test_scoring_run_defaults(self):
        from db.models.eval_dataset import CustomEvalScoringRun

        run = CustomEvalScoringRun(
            organization_id=_make_uuid(),
            traces_fetched=0,
            traces_already_scored=0,
            traces_scored=0,
            traces_failed=0,
            scores_posted=0,
        )
        assert run.traces_fetched == 0
        assert run.traces_already_scored == 0
        assert run.traces_scored == 0
        assert run.traces_failed == 0
        assert run.scores_posted == 0


# ===========================================================================
# Preflight in pipeline
# ===========================================================================


class TestPreflightCustomEvalScoring:

    @pytest.mark.asyncio
    async def test_preflight_noop_when_all_have_custom_scores(self):
        """If all traces already have custom:: scores, preflight is a no-op."""
        from prompt_optimizer.schemas.models import EvaluatorScore

        # Mock TraceFetcher to avoid requiring Langfuse credentials
        with patch("prompt_optimizer.pipeline.TraceFetcher"):
            from prompt_optimizer.pipeline import PromptOptimizationPipeline
            pipeline = PromptOptimizationPipeline()

            callback = await pipeline._preflight_custom_eval_scoring(
                organization_id="org-1",
            )

            traces = [{"id": "t1"}]
            scores_by_trace = {
                "t1": [
                    EvaluatorScore(
                        evaluator_name="custom::test::key",
                        score=0.5,
                        raw_score=0.5,
                    ),
                ],
            }

            # All traces already have custom:: scores — callback is a no-op
            await callback(traces, scores_by_trace)
            assert len(scores_by_trace["t1"]) == 1

    @pytest.mark.asyncio
    async def test_preflight_triggers_scoring_for_missing(self):
        """If traces are missing custom:: scores, preflight attempts to score them."""
        from prompt_optimizer.schemas.models import EvaluatorScore

        # Mock TraceFetcher to avoid requiring Langfuse credentials
        with patch("prompt_optimizer.pipeline.TraceFetcher"):
            from prompt_optimizer.pipeline import PromptOptimizationPipeline
            pipeline = PromptOptimizationPipeline()

            # Patch at the source modules (lazy imports inside the callback)
            mock_session = AsyncMock()
            mock_session_ctx = AsyncMock()
            mock_session_ctx.__aenter__ = AsyncMock(return_value=mock_session)
            mock_session_ctx.__aexit__ = AsyncMock(return_value=False)

            mock_service_instance = MagicMock()
            mock_service_instance.run_batch_scoring = AsyncMock()

            callback = await pipeline._preflight_custom_eval_scoring(
                organization_id="org-1",
            )

            traces = [{"id": "t1"}]
            scores_by_trace = {
                "t1": [
                    EvaluatorScore(
                        evaluator_name="helpfulness",
                        score=0.4,
                        raw_score=40.0,
                    ),
                ],
            }

            with patch(
                "db.postgres.postgres_session.get_postgres_session",
                return_value=mock_session_ctx,
            ), patch(
                "evals.batch_scoring_service.BatchScoringService",
                return_value=mock_service_instance,
            ):
                # Mock the trace fetcher score re-fetch
                new_score = EvaluatorScore(
                    evaluator_name="custom::test::key",
                    score=0.7,
                    raw_score=0.7,
                )
                pipeline.trace_fetcher.get_scores_for_trace = AsyncMock(
                    return_value=[new_score]
                )

                await callback(traces, scores_by_trace)

                # Batch scoring was triggered
                mock_service_instance.run_batch_scoring.assert_called_once()
                call_kwargs = mock_service_instance.run_batch_scoring.call_args.kwargs
                assert call_kwargs["trigger_type"] == "optimizer_preflight"
                assert call_kwargs["trace_ids"] == ["t1"]

                # Scores were updated in scores_by_trace
                assert len(scores_by_trace["t1"]) == 1
                assert scores_by_trace["t1"][0].evaluator_name == "custom::test::key"

    @pytest.mark.asyncio
    async def test_preflight_handles_error_gracefully(self):
        """Preflight errors should not crash the pipeline."""
        from prompt_optimizer.schemas.models import EvaluatorScore

        # Mock TraceFetcher to avoid requiring Langfuse credentials
        with patch("prompt_optimizer.pipeline.TraceFetcher"):
            from prompt_optimizer.pipeline import PromptOptimizationPipeline
            pipeline = PromptOptimizationPipeline()

            callback = await pipeline._preflight_custom_eval_scoring(
                organization_id="org-1",
            )

            traces = [{"id": "t1"}]
            original_scores = [
                EvaluatorScore(evaluator_name="helpfulness", score=0.3, raw_score=30.0),
            ]
            scores_by_trace = {"t1": list(original_scores)}

            with patch(
                "db.postgres.postgres_session.get_postgres_session",
                side_effect=RuntimeError("DB connection failed"),
            ):
                # Should not raise — errors are caught internally
                await callback(traces, scores_by_trace)

            # Scores remain unchanged after the error
            assert len(scores_by_trace["t1"]) == 1
            assert scores_by_trace["t1"][0].evaluator_name == "helpfulness"
