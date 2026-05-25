from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from prompt_optimizer.services.trace_fetcher import TraceFetcher


@pytest.mark.asyncio
async def test_get_scores_for_trace_skips_categorical_values():
    fetcher = TraceFetcher(secret_key="sk-test", public_key="pk-test", base_url="https://cloud.langfuse.com")
    fetcher._langfuse = SimpleNamespace()
    fetcher._langfuse.api = SimpleNamespace()
    fetcher._langfuse.api.scores = SimpleNamespace(get_many=MagicMock(return_value=SimpleNamespace(
        data=[
            SimpleNamespace(
                name="session_summary.booked_status",
                value="booked",
                comment="categorical marker",
                source="custom",
                created_at="2026-03-03T00:00:00Z",
            ),
            SimpleNamespace(
                name="Sales Discovery validator",
                value=78.0,
                comment="Needs stronger discovery",
                source="langfuse-evaluator",
                created_at="2026-03-03T00:00:00Z",
            ),
        ]
    )))

    scores = await fetcher.get_scores_for_trace("trace-123")

    assert len(scores) == 1
    assert scores[0].evaluator_name == "Sales Discovery validator"
    assert scores[0].score == pytest.approx(0.78)


@pytest.mark.asyncio
async def test_get_scores_for_trace_paginates_all_pages():
    fetcher = TraceFetcher(secret_key="sk-test", public_key="pk-test", base_url="https://cloud.langfuse.com")
    calls = []

    def _fake_get_many(*, trace_id, page, limit, request_options):
        calls.append((trace_id, page, limit))
        if page == 1:
            return SimpleNamespace(
                data=[
                    SimpleNamespace(
                        name="Evaluator A",
                        value=50.0,
                        comment="page 1",
                        source="langfuse-evaluator",
                        created_at="2026-03-03T00:00:00Z",
                    )
                ]
                * limit
            )
        return SimpleNamespace(
            data=[
                SimpleNamespace(
                    name="Evaluator B",
                    value=75.0,
                    comment="page 2",
                    source="langfuse-evaluator",
                    created_at="2026-03-03T00:00:01Z",
                )
            ]
        )

    fetcher._langfuse = SimpleNamespace()
    fetcher._langfuse.api = SimpleNamespace()
    fetcher._langfuse.api.scores = SimpleNamespace(get_many=_fake_get_many)

    scores = await fetcher.get_scores_for_trace("trace-123")

    assert len(scores) == 101
    assert calls == [("trace-123", 1, 100), ("trace-123", 2, 100)]


@pytest.mark.asyncio
async def test_fetch_traces_excludes_previously_processed_ids():
    fetcher = TraceFetcher(secret_key="sk-test", public_key="pk-test", base_url="https://cloud.langfuse.com")
    fetcher._langfuse = MagicMock()

    fetcher._langfuse.api.trace.list.return_value = SimpleNamespace(
        data=[
            SimpleNamespace(
                id="trace-used",
                name="pipecat-voice-call",
                input={},
                output={},
                metadata={"organization_id": "org-1"},
                tags=[],
                timestamp="2026-03-03T00:00:00Z",
            ),
            SimpleNamespace(
                id="trace-fresh",
                name="pipecat-voice-call",
                input={},
                output={},
                metadata={"organization_id": "org-1"},
                tags=[],
                timestamp="2026-03-03T00:00:10Z",
            ),
        ]
    )

    traces = await fetcher.fetch_traces(
        since_date=datetime.now(timezone.utc),
        until_date=datetime.now(timezone.utc),
        organization_id="org-1",
        limit=10,
        exclude_trace_ids={"trace-used"},
    )

    assert [t["id"] for t in traces] == ["trace-fresh"]


@pytest.mark.asyncio
async def test_fetch_traces_with_scores_applies_trace_quality_filter_as_or():
    fetcher = TraceFetcher(secret_key="sk-test", public_key="pk-test", base_url="https://cloud.langfuse.com")

    async def _fake_fetch_traces(**kwargs):
        return [
            {
                "id": "trace-golden",
                "name": "pipecat-voice-call",
                "input": {},
                "output": "golden output",
                "metadata": {"organization_id": "org-1"},
                "tags": ["trace_quality:golden"],
                "createdAt": "2026-03-03T00:00:00Z",
            },
            {
                "id": "trace-silver",
                "name": "pipecat-voice-call",
                "input": {},
                "output": "silver output",
                "metadata": {"organization_id": "org-1"},
                "tags": ["trace_quality:silver"],
                "createdAt": "2026-03-03T00:00:10Z",
            },
            {
                "id": "trace-bronze",
                "name": "pipecat-voice-call",
                "input": {},
                "output": "bronze output",
                "metadata": {"organization_id": "org-1"},
                "tags": ["trace_quality:bronze"],
                "createdAt": "2026-03-03T00:00:20Z",
            },
        ]

    async def _fake_get_scores_for_trace(trace_id):
        return []

    fetcher.fetch_traces = _fake_fetch_traces
    fetcher.get_scores_for_trace = _fake_get_scores_for_trace

    result = await fetcher.fetch_traces_with_scores(
        organization_id="org-1",
        prompt_name="prompt",
        since_date=datetime.now(timezone.utc),
        until_date=datetime.now(timezone.utc),
        tags=None,
        trace_quality_filter=["golden", "silver"],
    )

    assert result.total_traces == 2
