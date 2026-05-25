from __future__ import annotations

from types import SimpleNamespace
import uuid

import pytest

from voice_pipeline.services.prompt_review_service import (
    PROMPT_REVIEW_DECISION_APPROVE,
    PROMPT_REVIEW_DECISION_REPLACE_MATCHED,
    PROMPT_REVIEW_ACTION_DUPLICATE,
    PROMPT_REVIEW_ACTION_NEW,
    PROMPT_REVIEW_KEY,
    PROMPT_REVIEW_STATUS_APPROVED,
    PROMPT_REVIEW_STATUS_PENDING,
    PromptReviewRecommendationService,
    build_review_decision,
    is_prompt_approved_for_catalog,
    merge_prompt_review,
)


def _segment(
    *,
    label: str,
    description: str = "",
    transcript: str = "",
    tags: list[str] | None = None,
    custom_metadata: dict | None = None,
):
    return SimpleNamespace(
        id=uuid.uuid4(),
        label=label,
        description=description,
        speech_transcript=transcript,
        tags=tags or [],
        custom_metadata=custom_metadata or {},
    )


@pytest.mark.asyncio
async def test_prompt_review_recommendation_detects_possible_duplicate() -> None:
    service = PromptReviewRecommendationService()
    existing = _segment(
        label="Dashboard Overview",
        description="Walk through the dashboard metrics and ask Hobbes overview.",
        tags=["dashboard", "overview"],
    )
    new = _segment(
        label="Dashboard Overview",
        description="Walk through dashboard metrics and the ask hobbes overview.",
        tags=["dashboard", "overview"],
    )

    updates = await service.build_review_updates(
        new_segments=[new],
        existing_segments=[existing],
    )

    payload = updates[str(new.id)]
    assert payload["status"] == PROMPT_REVIEW_STATUS_PENDING
    assert payload["recommended_action"] == PROMPT_REVIEW_ACTION_DUPLICATE
    assert payload["matched_segment_id"] == str(existing.id)


@pytest.mark.asyncio
async def test_prompt_review_recommendation_detects_new_candidate() -> None:
    service = PromptReviewRecommendationService()
    existing = _segment(
        label="Dashboard Overview",
        description="Walk through dashboard metrics.",
        tags=["dashboard"],
    )
    new = _segment(
        label="Knowledge Gaps Drilldown",
        description="Explore the knowledge gaps view and its filters.",
        tags=["knowledge-gaps", "filters"],
    )

    updates = await service.build_review_updates(
        new_segments=[new],
        existing_segments=[existing],
    )

    payload = updates[str(new.id)]
    assert payload["recommended_action"] == PROMPT_REVIEW_ACTION_NEW
    assert payload["matched_segment_id"] is None


class _FakeStructuredResponse:
    def __init__(self, parsed):
        self.parsed = parsed


class _FakeLLMClient:
    def __init__(self, parsed):
        self.parsed = parsed
        self.prompts: list[str] = []

    async def generate_pydantic(self, prompt, schema_model, **kwargs):
        self.prompts.append(prompt)
        return _FakeStructuredResponse(schema_model(**self.parsed))


@pytest.mark.asyncio
async def test_prompt_review_recommendation_prefers_llm_match_when_available() -> None:
    existing = _segment(
        label="Dashboard Overview",
        description="Walk through dashboard metrics.",
        tags=["dashboard"],
    )
    new = _segment(
        label="Overview Walkthrough",
        description="Covers the main dashboard overview and KPI tour.",
        tags=["dashboard", "overview"],
    )
    fake_llm = _FakeLLMClient(
        {
            "recommended_action": "possible_replacement",
            "matched_segment_id": str(existing.id),
            "confidence": 0.84,
            "reason": "Same dashboard overview flow, but likely a refreshed walkthrough.",
        }
    )
    service = PromptReviewRecommendationService(llm_client=fake_llm)

    updates = await service.build_review_updates(
        new_segments=[new],
        existing_segments=[existing],
    )

    payload = updates[str(new.id)]
    assert payload["recommended_action"] == "possible_replacement"
    assert payload["matched_segment_id"] == str(existing.id)
    assert payload["matched_segment_label"] == existing.label
    assert payload["confidence"] == 0.84
    assert fake_llm.prompts


def test_prompt_catalog_approval_keeps_legacy_segments_visible() -> None:
    assert is_prompt_approved_for_catalog({})
    assert is_prompt_approved_for_catalog(None)
    assert not is_prompt_approved_for_catalog(
        merge_prompt_review({}, {"status": PROMPT_REVIEW_STATUS_PENDING})
    )
    assert is_prompt_approved_for_catalog(
        merge_prompt_review({}, {"status": "prompt_approved"})
    )


def test_merge_prompt_review_overwrites_review_key_only() -> None:
    merged = merge_prompt_review(
        {"playlist_group": "general", PROMPT_REVIEW_KEY: {"status": "old"}},
        {"status": PROMPT_REVIEW_STATUS_PENDING},
    )
    assert merged["playlist_group"] == "general"
    assert merged[PROMPT_REVIEW_KEY]["status"] == PROMPT_REVIEW_STATUS_PENDING


def test_build_review_decision_marks_segment_prompt_approved() -> None:
    updated = build_review_decision(
        {"recommended_action": "new_candidate"},
        decision=PROMPT_REVIEW_DECISION_APPROVE,
        reviewer_id="user-123",
    )
    assert updated["status"] == PROMPT_REVIEW_STATUS_APPROVED
    assert updated["review_decision"] == PROMPT_REVIEW_DECISION_APPROVE
    assert updated["reviewed_by"] == "user-123"
    assert updated["reviewed_at"]


def test_build_review_decision_marks_replace_as_prompt_approved() -> None:
    updated = build_review_decision(
        {"matched_segment_id": str(uuid.uuid4())},
        decision=PROMPT_REVIEW_DECISION_REPLACE_MATCHED,
        reviewer_id="user-456",
    )
    assert updated["status"] == PROMPT_REVIEW_STATUS_APPROVED
    assert updated["review_decision"] == PROMPT_REVIEW_DECISION_REPLACE_MATCHED
