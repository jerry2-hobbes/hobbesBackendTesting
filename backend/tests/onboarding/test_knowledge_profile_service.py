from __future__ import annotations

import json
import uuid
from types import SimpleNamespace

import pytest

from onboarding.services.knowledge_profile_service import (
    AdminResolutionMatchProposal,
    AdminResolutionProposal,
    KnowledgeProfileService,
)


pytestmark = pytest.mark.unit


class _FakeOnboardingRepository:
    def __init__(self, interviewer=None, session=None):
        self._interviewer = interviewer
        self._session = session
        self.updated_interviewer = []
        self.updated_session = []

    async def get_interviewer_by_id(self, interviewer_id):
        return self._interviewer

    async def get_session_by_id(self, session_id, **kwargs):
        return self._session

    async def update_interviewer(self, interviewer_id, **kwargs):
        self.updated_interviewer.append(kwargs)
        return self._interviewer

    async def update_session(self, session_id, **kwargs):
        self.updated_session.append(kwargs)
        for key, value in kwargs.items():
            setattr(self._session, key, value)
        return self._session


class _FakeBatchRepository:
    def __init__(self):
        self.created = []
        self.updated = []

    async def create_batch(self, **kwargs):
        batch = SimpleNamespace(id=uuid.uuid4(), **kwargs)
        self.created.append(batch)
        return batch

    async def update_batch(self, batch_id, **kwargs):
        self.updated.append((batch_id, kwargs))


class _FakeProfileRepository:
    def __init__(self, profile=None):
        self.profile = profile
        self.created = []
        self.updated = []
        self.fail_next_update = False

    async def get_by_interviewer_id(self, interviewer_id, *, for_update=False):
        return self.profile

    async def create_profile(self, **kwargs):
        self.profile = SimpleNamespace(id=uuid.uuid4(), **kwargs)
        self.created.append(self.profile)
        return self.profile

    async def update_profile(self, profile_id, *, expected_version=None, **kwargs):
        if self.fail_next_update:
            self.fail_next_update = False
            return None
        if (
            expected_version is not None
            and self.profile is not None
            and int(getattr(self.profile, "version", 0) or 0) != int(expected_version)
        ):
            return None
        self.updated.append(kwargs)
        for key, value in kwargs.items():
            setattr(self.profile, key, value)
        return self.profile


class _FakePlanner:
    def __init__(self):
        self.calls = []

    def generate_rubric_from_facets(self, *args, **kwargs):
        self.calls.append({"args": args, "kwargs": kwargs})
        return {"topics": [], "initial_confidence": kwargs.get("existing_confidence", {})}


class _FakeMergeClient:
    def __init__(self, payload):
        self.payloads = list(payload) if isinstance(payload, list) else [payload]
        self.messages = self

    async def create(self, **kwargs):
        payload = self.payloads.pop(0)
        text = payload if isinstance(payload, str) else json.dumps(payload)
        return SimpleNamespace(
            content=[
                SimpleNamespace(
                    type="text",
                    text=text,
                )
            ]
        )


def _build_service(*, onboarding_repo, batch_repo, profile_repo, planner=None):
    service = KnowledgeProfileService.__new__(KnowledgeProfileService)
    service.db_session = SimpleNamespace()
    service.onboarding_repository = onboarding_repo
    service.batch_repository = batch_repo
    service.profile_repository = profile_repo
    service.planner = planner or _FakePlanner()
    service.merge_client = None
    return service


@pytest.mark.asyncio
async def test_seed_from_interviewer_creates_profile_and_batch() -> None:
    interviewer = SimpleNamespace(
        id=uuid.uuid4(),
        organization_id=uuid.uuid4(),
        created_by_user_id=uuid.uuid4(),
        facets={"product": {"name": "Acme"}},
        synthesis={"confidence_assessment": {"unknown": ["Pricing details"]}},
        interview_rubric={"initial_confidence": {"company_prompt_body": 0.6}},
    )
    onboarding_repo = _FakeOnboardingRepository(interviewer=interviewer)
    service = _build_service(
        onboarding_repo=onboarding_repo,
        batch_repo=_FakeBatchRepository(),
        profile_repo=_FakeProfileRepository(),
    )
    async def _fake_demo_strategy(_interviewer):
        return {"demo_flow_summary": "Start with setup", "selected_video_ids": []}
    async def _fake_video_source_map(_interviewer):
        return []
    service._build_demo_strategy = _fake_demo_strategy
    service._build_video_source_map = _fake_video_source_map

    profile, batch = await service.seed_from_interviewer(
        interviewer.id,
        created_by_user_id=interviewer.created_by_user_id,
        knowledge_asset_ids=[],
    )

    assert batch.status == "completed"
    assert profile.knowledge_profile["resolved_facets"]["product"]["name"] == "Acme"
    assert profile.knowledge_profile["demo_strategy"]["demo_flow_summary"] == "Start with setup"
    assert profile.open_questions == [{"question": "Pricing details", "source": "synthesis_unknown"}]
    assert any(
        update.get("prompt_status") == "stale"
        for update in onboarding_repo.updated_interviewer
    )
    assert onboarding_repo.updated_interviewer[-1]["prompt_impact_summary"]["impact_level"] == "required"


@pytest.mark.asyncio
async def test_merge_session_updates_canonical_profile_and_refreshes_rubric() -> None:
    interviewer = SimpleNamespace(
        id=uuid.uuid4(),
        organization_id=uuid.uuid4(),
        created_by_user_id=uuid.uuid4(),
        facets={"product": {"name": "Acme"}},
        synthesis={},
        knowledge_profile=None,
    )
    session = SimpleNamespace(
        id=uuid.uuid4(),
        interviewer_id=interviewer.id,
        interviewer=interviewer,
        ingestion_batch_id=uuid.uuid4(),
        review_summaries=[
            {
                "topic_id": "product_overview",
                "topic_name": "Product Overview",
                "summary": "The product automates onboarding.",
                "confirmed": True,
                "confidence_level": 0.9,
            }
        ],
        field_confidence={"company_prompt_body": 0.92},
        summary="Merged session summary",
    )
    profile = SimpleNamespace(
        id=uuid.uuid4(),
        interviewer_id=interviewer.id,
        organization_id=interviewer.organization_id,
        version=1,
        knowledge_profile={
            "resolved_facets": interviewer.facets,
            "synthesis": {},
            "confirmed_topic_summaries": {},
            "session_summaries": [],
        },
        confidence_by_area={"company_prompt_body": 0.4},
        open_questions=[],
        source_map={},
    )
    interviewer.knowledge_profile = profile

    onboarding_repo = _FakeOnboardingRepository(session=session)
    planner = _FakePlanner()
    service = _build_service(
        onboarding_repo=onboarding_repo,
        batch_repo=_FakeBatchRepository(),
        profile_repo=_FakeProfileRepository(profile=profile),
        planner=planner,
    )
    async def _fake_demo_strategy(_interviewer):
        return {"demo_flow_summary": "Start with setup", "selected_video_ids": []}
    service._build_demo_strategy = _fake_demo_strategy

    merged = await service.merge_session_into_profile(
        session.id,
        merge_reason="review_confirmed",
    )

    assert merged.version == 2
    assert "product_overview" in merged.knowledge_profile["confirmed_topic_summaries"]
    assert merged.knowledge_profile["demo_strategy"]["demo_flow_summary"] == "Start with setup"
    assert merged.confidence_by_area["company_prompt_body"] == pytest.approx(0.92)
    assert merged.confidence_by_area["product_overview"] == pytest.approx(0.92)
    assert session.merge_status == "merged"
    assert planner.calls
    assert onboarding_repo.updated_interviewer[-1]["interview_rubric"]["initial_confidence"]["company_prompt_body"] == pytest.approx(0.92)


@pytest.mark.asyncio
async def test_merge_session_rebuilds_topic_summaries_from_legacy_entries() -> None:
    interviewer = SimpleNamespace(
        id=uuid.uuid4(),
        organization_id=uuid.uuid4(),
        created_by_user_id=uuid.uuid4(),
        facets={"product": {"name": "Acme"}},
        synthesis={},
        knowledge_profile=None,
    )
    session = SimpleNamespace(
        id=uuid.uuid4(),
        interviewer_id=interviewer.id,
        interviewer=interviewer,
        ingestion_batch_id=None,
        review_summaries=None,
        field_confidence={"company_prompt_body": 0.8},
        summary="Legacy session summary",
        interview_rubric={
            "topics": [
                {
                    "id": "sales_process",
                    "name": "Sales Process",
                }
            ]
        },
        entries=[
            SimpleNamespace(
                speaker="user",
                topic_id="sales_process",
                content="We qualify first, show the demo, then book a follow-up.",
                extracted_insights={"qualification": "Role, use case, urgency"},
            )
        ],
    )
    profile = SimpleNamespace(
        id=uuid.uuid4(),
        interviewer_id=interviewer.id,
        organization_id=interviewer.organization_id,
        version=1,
        knowledge_profile={
            "resolved_facets": interviewer.facets,
            "synthesis": {},
            "confirmed_topic_summaries": {},
            "session_summaries": [],
        },
        confidence_by_area={},
        open_questions=[],
        source_map={},
    )
    interviewer.knowledge_profile = profile

    onboarding_repo = _FakeOnboardingRepository(session=session)
    service = _build_service(
        onboarding_repo=onboarding_repo,
        batch_repo=_FakeBatchRepository(),
        profile_repo=_FakeProfileRepository(profile=profile),
        planner=_FakePlanner(),
    )

    async def _fake_demo_strategy(_interviewer):
        return {"demo_flow_summary": "Start with setup", "selected_video_ids": []}

    service._build_demo_strategy = _fake_demo_strategy

    merged = await service.merge_session_into_profile(
        session.id,
        merge_reason="reingest_replay",
    )

    summary = merged.knowledge_profile["confirmed_topic_summaries"]["sales_process"]
    assert summary["source"] == "transcript_topic_summary"
    assert "qualify first" in summary["summary"].lower()


@pytest.mark.asyncio
async def test_merge_session_prefers_transcript_over_generated_review_summary() -> None:
    interviewer = SimpleNamespace(
        id=uuid.uuid4(),
        organization_id=uuid.uuid4(),
        created_by_user_id=uuid.uuid4(),
        facets={"product": {"name": "Acme"}},
        synthesis={},
        knowledge_profile=None,
    )
    session = SimpleNamespace(
        id=uuid.uuid4(),
        interviewer_id=interviewer.id,
        interviewer=interviewer,
        ingestion_batch_id=None,
        review_summaries=[
            {
                "topic_id": "pricing",
                "topic_name": "Pricing",
                "summary": "The pricing conversation was cut off before useful detail was captured.",
                "confirmed": True,
                "confidence_level": 0.4,
            }
        ],
        field_confidence={"pricing_summary": 0.8},
        summary="Generated review summary",
        interview_rubric={
            "topics": [
                {
                    "id": "pricing",
                    "name": "Pricing",
                    "target_fields": ["pricing_summary"],
                }
            ]
        },
        entries=[
            SimpleNamespace(
                speaker="user",
                topic_id="pricing",
                content="Our pricing is Starter at $400, Growth at $750, and Pro at $1300.",
                extracted_insights={},
            )
        ],
    )
    profile = SimpleNamespace(
        id=uuid.uuid4(),
        interviewer_id=interviewer.id,
        organization_id=interviewer.organization_id,
        version=1,
        knowledge_profile={
            "resolved_facets": interviewer.facets,
            "synthesis": {},
            "confirmed_topic_summaries": {},
            "session_summaries": [],
        },
        confidence_by_area={},
        open_questions=[],
        source_map={},
    )
    interviewer.knowledge_profile = profile

    onboarding_repo = _FakeOnboardingRepository(session=session)
    service = _build_service(
        onboarding_repo=onboarding_repo,
        batch_repo=_FakeBatchRepository(),
        profile_repo=_FakeProfileRepository(profile=profile),
        planner=_FakePlanner(),
    )

    async def _fake_demo_strategy(_interviewer):
        return {"demo_flow_summary": "", "selected_video_ids": []}

    service._build_demo_strategy = _fake_demo_strategy

    merged = await service.merge_session_into_profile(
        session.id,
        merge_reason="review_confirmed",
    )

    summary = merged.knowledge_profile["confirmed_topic_summaries"]["pricing"]
    assert summary["source"] == "transcript_topic_summary"
    assert "starter at $400" in summary["summary"].lower()
    assert "cut off" not in summary["summary"].lower()


@pytest.mark.asyncio
async def test_llm_merge_replaces_transcript_evidence_with_synthesized_summary() -> None:
    interviewer = SimpleNamespace(
        id=uuid.uuid4(),
        organization_id=uuid.uuid4(),
        created_by_user_id=uuid.uuid4(),
        facets={"product": {"name": "Acme"}},
        synthesis={},
        knowledge_profile=None,
    )
    session = SimpleNamespace(
        id=uuid.uuid4(),
        interviewer_id=interviewer.id,
        interviewer=interviewer,
        ingestion_batch_id=None,
        review_summaries=[],
        field_confidence={"pricing_summary": 0.8},
        summary="Generated review summary",
        interview_rubric={
            "topics": [
                {
                    "id": "pricing",
                    "name": "Pricing",
                    "target_fields": ["pricing_summary"],
                }
            ]
        },
        entries=[
            SimpleNamespace(
                speaker="user",
                topic_id="pricing",
                content="Our pricing is Starter at $400, Growth at $750, and Pro at $1300.",
                extracted_insights={},
            )
        ],
    )
    profile = SimpleNamespace(
        id=uuid.uuid4(),
        interviewer_id=interviewer.id,
        organization_id=interviewer.organization_id,
        version=1,
        knowledge_profile={
            "resolved_facets": interviewer.facets,
            "synthesis": {},
            "confirmed_topic_summaries": {},
            "session_summaries": [],
        },
        confidence_by_area={},
        open_questions=[],
        source_map={},
    )
    service = _build_service(
        onboarding_repo=_FakeOnboardingRepository(session=session),
        batch_repo=_FakeBatchRepository(),
        profile_repo=_FakeProfileRepository(profile=profile),
        planner=_FakePlanner(),
    )
    service.merge_client = _FakeMergeClient(
        [
            "Acme has three clear monthly pricing tiers: Starter at $400, Growth at $750, and Pro at $1300.",
            {
                "session_summary": "Pricing was clarified.",
                "confirmed_topics": [
                    {
                        "topic_id": "pricing",
                        "topic_name": "Pricing",
                        "summary": "Acme has three clear monthly pricing tiers: Starter at $400, Growth at $750, and Pro at $1300.",
                        "confidence_level": 0.9,
                        "resolved_open_question_keys": [],
                        "field_confidence_updates": {"pricing_summary": 0.9},
                    }
                ],
                "new_open_questions": [],
                "additional_field_confidence_updates": {},
            },
        ]
    )

    patch = await service._build_profile_patch(
        session,
        profile=profile,
        merge_reason="review_confirmed",
    )

    summary = patch["confirmed_topic_summaries"]["pricing"]
    assert summary["source"] == "transcript_topic_summary"
    assert summary["summary"].startswith("Acme has three clear monthly pricing tiers")
    assert "Interview transcript evidence" not in summary["summary"]


@pytest.mark.asyncio
async def test_invalid_synthesized_topic_summary_is_rejected() -> None:
    interviewer = SimpleNamespace(
        id=uuid.uuid4(),
        organization_id=uuid.uuid4(),
        created_by_user_id=uuid.uuid4(),
        facets={"product": {"name": "Acme"}},
        synthesis={},
        knowledge_profile=None,
    )
    session = SimpleNamespace(
        id=uuid.uuid4(),
        interviewer_id=interviewer.id,
        interviewer=interviewer,
        ingestion_batch_id=None,
        review_summaries=[],
        field_confidence={"pricing_summary": 0.8},
        summary="Generated review summary",
        interview_rubric={
            "topics": [
                {
                    "id": "pricing",
                    "name": "Pricing",
                    "target_fields": ["pricing_summary"],
                }
            ]
        },
        entries=[
            SimpleNamespace(
                speaker="user",
                topic_id="pricing",
                content="Our pricing is Starter at $400, Growth at $750, and Pro at $1300.",
                extracted_insights={},
            )
        ],
    )
    profile = SimpleNamespace(
        id=uuid.uuid4(),
        interviewer_id=interviewer.id,
        organization_id=interviewer.organization_id,
        version=1,
        knowledge_profile={
            "resolved_facets": interviewer.facets,
            "synthesis": {},
            "confirmed_topic_summaries": {},
            "session_summaries": [],
        },
        confidence_by_area={},
        open_questions=[],
        source_map={},
    )
    service = _build_service(
        onboarding_repo=_FakeOnboardingRepository(session=session),
        batch_repo=_FakeBatchRepository(),
        profile_repo=_FakeProfileRepository(profile=profile),
        planner=_FakePlanner(),
    )
    service.merge_client = _FakeMergeClient(
        [
            "| Tier | Price |\n|---|---|\n| Starter | $400 |",
            "| Tier | Price |\n|---|---|\n| Starter | $400 |",
            {
                "session_summary": None,
                "confirmed_topics": [],
                "new_open_questions": [],
                "additional_field_confidence_updates": {},
            },
        ]
    )

    patch = await service._build_profile_patch(
        session,
        profile=profile,
        merge_reason="review_confirmed",
    )

    summary = patch["confirmed_topic_summaries"]["pricing"]["summary"]
    assert summary.startswith("Interview transcript evidence:")
    issues = service.validate_profile_patch_summaries(patch)
    assert {issue["code"] for issue in issues if issue["severity"] == "error"} >= {
        "raw_transcript_evidence"
    }


@pytest.mark.asyncio
async def test_invalid_synthesized_topic_summary_is_repaired_when_retry_passes() -> None:
    interviewer = SimpleNamespace(
        id=uuid.uuid4(),
        organization_id=uuid.uuid4(),
        created_by_user_id=uuid.uuid4(),
        facets={"product": {"name": "Acme"}},
        synthesis={},
        knowledge_profile=None,
    )
    session = SimpleNamespace(
        id=uuid.uuid4(),
        interviewer_id=interviewer.id,
        interviewer=interviewer,
        ingestion_batch_id=None,
        review_summaries=[],
        field_confidence={"pricing_summary": 0.8},
        summary="Generated review summary",
        interview_rubric={
            "topics": [
                {
                    "id": "pricing",
                    "name": "Pricing",
                    "target_fields": ["pricing_summary"],
                }
            ]
        },
        entries=[
            SimpleNamespace(
                speaker="user",
                topic_id="pricing",
                content="Our pricing is Starter at $400, Growth at $750, and Pro at $1300.",
                extracted_insights={},
            )
        ],
    )
    profile = SimpleNamespace(
        id=uuid.uuid4(),
        interviewer_id=interviewer.id,
        organization_id=interviewer.organization_id,
        version=1,
        knowledge_profile={
            "resolved_facets": interviewer.facets,
            "synthesis": {},
            "confirmed_topic_summaries": {},
            "session_summaries": [],
        },
        confidence_by_area={},
        open_questions=[],
        source_map={},
    )
    service = _build_service(
        onboarding_repo=_FakeOnboardingRepository(session=session),
        batch_repo=_FakeBatchRepository(),
        profile_repo=_FakeProfileRepository(profile=profile),
        planner=_FakePlanner(),
    )
    service.merge_client = _FakeMergeClient(
        [
            "| Tier | Price |\n|---|---|\n| Starter | $400 |",
            "Acme pricing is simple and transparent: Starter is $400 per month, Growth is $750 per month, and Pro is $1300 per month. The agent should answer pricing questions directly and preserve these exact tier names and numbers.",
            {
                "session_summary": None,
                "confirmed_topics": [],
                "new_open_questions": [],
                "additional_field_confidence_updates": {},
            },
        ]
    )

    patch = await service._build_profile_patch(
        session,
        profile=profile,
        merge_reason="review_confirmed",
    )

    summary = patch["confirmed_topic_summaries"]["pricing"]["summary"]
    assert summary.startswith("Acme pricing is simple")
    assert not service.validate_profile_patch_summaries(patch)


def test_topic_summary_validation_flags_bad_shapes_and_long_warnings() -> None:
    service = _build_service(
        onboarding_repo=_FakeOnboardingRepository(),
        batch_repo=_FakeBatchRepository(),
        profile_repo=_FakeProfileRepository(),
    )
    patch = {
        "confirmed_topic_summaries": {
            "pricing": {
                "source": "transcript_topic_summary",
                "summary": "Interview transcript evidence:\nResponse 1: pricing was cut off",
            },
            "branding": {
                "source": "transcript_topic_summary",
                "summary": "| Outcome | Story |\n|---|---|\n| Speed | Fast |",
            },
            "technical": {
                "source": "transcript_topic_summary",
                "summary": "This summary trails off without final punctuation",
            },
            "product_overview": {
                "source": "transcript_topic_summary",
                "summary": "A" * 1900 + ".",
            },
        }
    }

    issues = service.validate_profile_patch_summaries(patch)
    codes = {issue["code"] for issue in issues}
    assert "raw_transcript_evidence" in codes
    assert "response_by_response" in codes
    assert "false_incomplete_language" in codes
    assert "markdown_table" in codes
    assert "mid_sentence" in codes
    assert any(issue["code"] == "long_summary" and issue["severity"] == "warning" for issue in issues)


@pytest.mark.asyncio
async def test_transcript_repair_replaces_stale_session_summary_and_updates_session() -> None:
    interviewer = SimpleNamespace(
        id=uuid.uuid4(),
        organization_id=uuid.uuid4(),
        created_by_user_id=uuid.uuid4(),
        facets={"product": {"name": "Acme"}},
        synthesis={},
        knowledge_profile=None,
    )
    session = SimpleNamespace(
        id=uuid.uuid4(),
        interviewer_id=interviewer.id,
        interviewer=interviewer,
        ingestion_batch_id=None,
        review_summaries=[
            {
                "topic_id": "pricing",
                "topic_name": "Pricing",
                "summary": "The conversation was cut off before pricing was captured.",
                "confirmed": True,
                "confidence_level": 0.4,
            }
        ],
        field_confidence={"pricing_summary": 0.9},
        summary="The conversation was cut off before pricing was captured.",
        interview_rubric={
            "topics": [
                {
                    "id": "pricing",
                    "name": "Pricing",
                    "target_fields": ["pricing_summary"],
                }
            ]
        },
        entries=[
            SimpleNamespace(
                speaker="user",
                topic_id="pricing",
                content="Pricing is transparent: Starter is $400 and Growth is $750.",
                extracted_insights={},
            )
        ],
    )
    profile = SimpleNamespace(
        id=uuid.uuid4(),
        interviewer_id=interviewer.id,
        organization_id=interviewer.organization_id,
        version=1,
        knowledge_profile={
            "resolved_facets": interviewer.facets,
            "synthesis": {},
            "confirmed_topic_summaries": {},
            "session_summaries": [],
        },
        confidence_by_area={},
        open_questions=[],
        source_map={},
    )
    onboarding_repo = _FakeOnboardingRepository(session=session)
    service = _build_service(
        onboarding_repo=onboarding_repo,
        batch_repo=_FakeBatchRepository(),
        profile_repo=_FakeProfileRepository(profile=profile),
        planner=_FakePlanner(),
    )
    service.merge_client = _FakeMergeClient(
        [
            "Pricing is transparent: Starter is $400 per month and Growth is $750 per month.",
            {
                "session_summary": "The conversation was cut off before pricing was captured.",
                "confirmed_topics": [],
                "new_open_questions": [],
                "additional_field_confidence_updates": {},
            },
        ]
    )

    async def _fake_demo_strategy(_interviewer):
        return {"demo_flow_summary": "", "selected_video_ids": []}

    service._build_demo_strategy = _fake_demo_strategy

    merged = await service.merge_session_into_profile(
        session.id,
        merge_reason="transcript_repair",
    )

    repaired_summary = merged.knowledge_profile["session_summaries"][-1]["summary"]
    assert repaired_summary.startswith("Canonical training context was rebuilt")
    assert "cut off" not in repaired_summary.lower()
    assert session.summary == repaired_summary
    assert onboarding_repo.updated_session[-1]["summary"] == repaired_summary


@pytest.mark.asyncio
async def test_merge_session_uses_human_edited_review_summary_as_override() -> None:
    interviewer = SimpleNamespace(
        id=uuid.uuid4(),
        organization_id=uuid.uuid4(),
        created_by_user_id=uuid.uuid4(),
        facets={"product": {"name": "Acme"}},
        synthesis={},
        knowledge_profile=None,
    )
    session = SimpleNamespace(
        id=uuid.uuid4(),
        interviewer_id=interviewer.id,
        interviewer=interviewer,
        ingestion_batch_id=None,
        review_summaries=[
            {
                "topic_id": "pricing",
                "topic_name": "Pricing",
                "summary": "Generated pricing summary.",
                "edited_summary": "Human corrected pricing summary.",
                "confirmed": True,
                "confidence_level": 0.9,
            }
        ],
        field_confidence={"pricing_summary": 0.9},
        summary="Generated review summary",
        interview_rubric={
            "topics": [
                {
                    "id": "pricing",
                    "name": "Pricing",
                    "target_fields": ["pricing_summary"],
                }
            ]
        },
        entries=[
            SimpleNamespace(
                speaker="user",
                topic_id="pricing",
                content="Raw answer that should be overridden.",
                extracted_insights={},
            )
        ],
    )
    profile = SimpleNamespace(
        id=uuid.uuid4(),
        interviewer_id=interviewer.id,
        organization_id=interviewer.organization_id,
        version=1,
        knowledge_profile={
            "resolved_facets": interviewer.facets,
            "synthesis": {},
            "confirmed_topic_summaries": {},
            "session_summaries": [],
        },
        confidence_by_area={},
        open_questions=[],
        source_map={},
    )
    interviewer.knowledge_profile = profile

    onboarding_repo = _FakeOnboardingRepository(session=session)
    service = _build_service(
        onboarding_repo=onboarding_repo,
        batch_repo=_FakeBatchRepository(),
        profile_repo=_FakeProfileRepository(profile=profile),
        planner=_FakePlanner(),
    )

    async def _fake_demo_strategy(_interviewer):
        return {"demo_flow_summary": "", "selected_video_ids": []}

    service._build_demo_strategy = _fake_demo_strategy

    merged = await service.merge_session_into_profile(
        session.id,
        merge_reason="review_confirmed",
    )

    summary = merged.knowledge_profile["confirmed_topic_summaries"]["pricing"]
    assert summary["source"] == "human_edited_review_summary"
    assert summary["summary"] == "Human corrected pricing summary."


@pytest.mark.asyncio
async def test_seed_from_interviewer_refreshes_canonical_profile_and_marks_prompt_stale() -> None:
    interviewer = SimpleNamespace(
        id=uuid.uuid4(),
        organization_id=uuid.uuid4(),
        created_by_user_id=uuid.uuid4(),
        facets={"pricing": {"model": "usage-based", "tiers_mentioned": ["pro"]}},
        synthesis={},
        interview_rubric={"initial_confidence": {"company_prompt_body": 0.6}},
        last_prompt_profile_version=1,
    )
    existing_profile = SimpleNamespace(
        id=uuid.uuid4(),
        interviewer_id=interviewer.id,
        organization_id=interviewer.organization_id,
        version=1,
        knowledge_profile={
            "resolved_facets": {"pricing": {"model": "contact sales"}},
            "synthesis": {},
            "demo_strategy": {},
            "confirmed_topic_summaries": {"sales_process": {"summary": "qualify then book"}},
            "session_summaries": [],
        },
        confidence_by_area={"company_prompt_body": 0.4},
        open_questions=[],
        source_map={},
    )
    interviewer.knowledge_profile = existing_profile

    onboarding_repo = _FakeOnboardingRepository(interviewer=interviewer)
    batch_repo = _FakeBatchRepository()
    profile_repo = _FakeProfileRepository(profile=existing_profile)
    service = _build_service(
        onboarding_repo=onboarding_repo,
        batch_repo=batch_repo,
        profile_repo=profile_repo,
    )

    async def _fake_demo_strategy(_interviewer):
        return {"demo_flow_summary": "", "selected_video_ids": []}

    async def _fake_video_source_map(_interviewer):
        return []

    service._build_demo_strategy = _fake_demo_strategy
    service._build_video_source_map = _fake_video_source_map

    profile, batch = await service.seed_from_interviewer(
        interviewer.id,
        created_by_user_id=interviewer.created_by_user_id,
        knowledge_asset_ids=[],
        trigger_type="asset_attach",
    )

    assert profile.version == 2
    assert profile.knowledge_profile["resolved_facets"]["pricing"]["model"] == "usage-based"
    assert "sales_process" in profile.knowledge_profile["confirmed_topic_summaries"]
    assert batch_repo.updated[-1][1]["prompt_impact"]["status"] == "stale"
    assert "pricing" in batch_repo.updated[-1][1]["canonical_diff"]["changed_domains"]
    assert any(
        update.get("prompt_status") == "stale"
        for update in onboarding_repo.updated_interviewer
    )


@pytest.mark.asyncio
async def test_resolve_open_questions_updates_profile_and_clears_matches() -> None:
    interviewer = SimpleNamespace(
        id=uuid.uuid4(),
        organization_id=uuid.uuid4(),
        created_by_user_id=uuid.uuid4(),
        facets={"sales_process": {"booking": "after qualification"}},
        synthesis={},
        interview_rubric={"initial_confidence": {"company_prompt_body": 0.4}},
        knowledge_profile=None,
        knowledge_asset_ids=[],
        last_prompt_profile_version=1,
    )
    profile = SimpleNamespace(
        id=uuid.uuid4(),
        interviewer_id=interviewer.id,
        organization_id=interviewer.organization_id,
        version=1,
        knowledge_profile={
            "resolved_facets": interviewer.facets,
            "synthesis": {},
            "confirmed_topic_summaries": {},
            "session_summaries": [],
        },
        confidence_by_area={"company_prompt_body": 0.4},
        open_questions=[
            {
                "question": "What discovery questions should the agent ask before booking?",
                "topic_id": "sales_process",
                "source": "synthesis_unknown",
            },
            {
                "question": "What are your pricing tiers?",
                "source": "synthesis_unknown",
            },
        ],
        source_map={},
    )
    interviewer.knowledge_profile = profile

    onboarding_repo = _FakeOnboardingRepository(interviewer=interviewer)
    batch_repo = _FakeBatchRepository()
    profile_repo = _FakeProfileRepository(profile=profile)
    planner = _FakePlanner()
    service = _build_service(
        onboarding_repo=onboarding_repo,
        batch_repo=batch_repo,
        profile_repo=profile_repo,
        planner=planner,
    )

    async def _fake_demo_strategy(_interviewer):
        return {"demo_flow_summary": "", "selected_video_ids": []}

    service._build_demo_strategy = _fake_demo_strategy

    updated_profile, batch = await service.resolve_open_questions(
        interviewer.id,
        created_by_user_id=interviewer.created_by_user_id,
        resolutions=[
            {
                "question": {
                    "question": "What discovery questions should the agent ask before booking?",
                    "topic_id": "sales_process",
                    "source": "synthesis_unknown",
                },
                "answer": "Ask about role, current workflow, pain point, and timing before offering a demo.",
            }
        ],
    )

    assert batch.trigger_type == "manual_resolution"
    assert updated_profile.version == 2
    assert len(updated_profile.open_questions) == 1
    assert updated_profile.open_questions[0]["question"] == "What are your pricing tiers?"
    summary = updated_profile.knowledge_profile["confirmed_topic_summaries"]["sales_process"]
    assert "role, current workflow" in summary["summary"]
    assert "Question:" not in summary["summary"]
    assert "Answer:" not in summary["summary"]
    assert updated_profile.confidence_by_area["sales_process"] == pytest.approx(0.95)
    assert updated_profile.confidence_by_area["company_prompt_body"] == pytest.approx(0.8)
    assert any(
        update.get("prompt_status") == "stale"
        for update in onboarding_repo.updated_interviewer
    )
    assert any(
        "sales_process" in (update.get("canonical_diff") or {}).get("changed_domains", [])
        for _, update in batch_repo.updated
    )
    assert planner.calls


@pytest.mark.asyncio
async def test_merge_session_raises_on_concurrent_profile_update() -> None:
    interviewer = SimpleNamespace(
        id=uuid.uuid4(),
        organization_id=uuid.uuid4(),
        created_by_user_id=uuid.uuid4(),
        facets={"product": {"name": "Acme"}},
        synthesis={},
        knowledge_profile=None,
    )
    session = SimpleNamespace(
        id=uuid.uuid4(),
        interviewer_id=interviewer.id,
        interviewer=interviewer,
        ingestion_batch_id=None,
        review_summaries=[
            {
                "topic_id": "product_overview",
                "topic_name": "Product Overview",
                "summary": "The product automates onboarding.",
                "confirmed": True,
                "confidence_level": 0.9,
            }
        ],
        field_confidence={"company_prompt_body": 0.92},
        summary="Merged session summary",
    )
    profile = SimpleNamespace(
        id=uuid.uuid4(),
        interviewer_id=interviewer.id,
        organization_id=interviewer.organization_id,
        version=1,
        knowledge_profile={
            "resolved_facets": interviewer.facets,
            "synthesis": {},
            "confirmed_topic_summaries": {},
            "session_summaries": [],
        },
        confidence_by_area={},
        open_questions=[],
        source_map={},
    )
    interviewer.knowledge_profile = profile

    onboarding_repo = _FakeOnboardingRepository(session=session)
    profile_repo = _FakeProfileRepository(profile=profile)
    profile_repo.fail_next_update = True
    service = _build_service(
        onboarding_repo=onboarding_repo,
        batch_repo=_FakeBatchRepository(),
        profile_repo=profile_repo,
        planner=_FakePlanner(),
    )

    async def _fake_demo_strategy(_interviewer):
        return {"demo_flow_summary": "Start with setup", "selected_video_ids": []}

    service._build_demo_strategy = _fake_demo_strategy

    with pytest.raises(Exception, match="changed during session merge"):
        await service.merge_session_into_profile(
            session.id,
            merge_reason="review_confirmed",
        )


@pytest.mark.asyncio
async def test_merge_session_uses_llm_resolved_open_question_keys() -> None:
    interviewer = SimpleNamespace(
        id=uuid.uuid4(),
        organization_id=uuid.uuid4(),
        created_by_user_id=uuid.uuid4(),
        facets={"product": {"name": "Acme"}},
        synthesis={},
        knowledge_profile=None,
    )
    session = SimpleNamespace(
        id=uuid.uuid4(),
        interviewer_id=interviewer.id,
        interviewer=interviewer,
        ingestion_batch_id=uuid.uuid4(),
        review_summaries=[],
        field_confidence={"company_prompt_body": 0.7},
        summary="Answered pricing question",
        interview_rubric={"topics": []},
        entries=[
            SimpleNamespace(
                speaker="user",
                content="Pricing is usage based with enterprise plans.",
                topic_id=None,
                extracted_insights={},
            )
        ],
    )
    pricing_question = {"question": "Do you have pricing tiers?", "source": "synthesis_unknown"}
    profile = SimpleNamespace(
        id=uuid.uuid4(),
        interviewer_id=interviewer.id,
        organization_id=interviewer.organization_id,
        version=1,
        knowledge_profile={
            "resolved_facets": interviewer.facets,
            "synthesis": {},
            "confirmed_topic_summaries": {},
            "session_summaries": [],
        },
        confidence_by_area={},
        open_questions=[pricing_question],
        source_map={},
    )
    interviewer.knowledge_profile = profile

    onboarding_repo = _FakeOnboardingRepository(session=session)
    service = _build_service(
        onboarding_repo=onboarding_repo,
        batch_repo=_FakeBatchRepository(),
        profile_repo=_FakeProfileRepository(profile=profile),
        planner=_FakePlanner(),
    )

    async def _fake_demo_strategy(_interviewer):
        return {"demo_flow_summary": "", "selected_video_ids": []}

    async def _fake_llm_patch(*, session, profile, deterministic_patch):
        return {
            **deterministic_patch,
            "confirmed_topic_summaries": {
                "customer_questions": {
                    "topic_name": "Customer Questions",
                    "summary": "Pricing is usage-based with enterprise plans available.",
                    "confirmed": True,
                    "confidence_level": 0.93,
                    "source": "llm_session_merge",
                    "session_id": str(session.id),
                    "updated_at": deterministic_patch["merged_at"],
                }
            },
            "resolved_open_question_keys": [service._open_question_key(pricing_question)],
            "open_questions": [],
        }

    service._build_demo_strategy = _fake_demo_strategy
    service._propose_session_merge_patch_with_llm = _fake_llm_patch

    merged = await service.merge_session_into_profile(
        session.id,
        merge_reason="review_confirmed",
    )

    assert merged.open_questions == []
    assert "customer_questions" in merged.knowledge_profile["confirmed_topic_summaries"]


@pytest.mark.asyncio
async def test_resolve_open_questions_uses_llm_semantic_matching() -> None:
    interviewer = SimpleNamespace(
        id=uuid.uuid4(),
        organization_id=uuid.uuid4(),
        created_by_user_id=uuid.uuid4(),
        facets={"technical": {"latency": "fast"}},
        synthesis={},
        interview_rubric={"initial_confidence": {"technical": 0.5}},
        knowledge_profile=None,
        knowledge_asset_ids=[],
        last_prompt_profile_version=1,
    )
    existing_question = {
        "question": "How fast are memory searches and retrieval?",
        "topic_id": "technical",
        "topic_name": "Technical Details",
        "source": "synthesis_unknown",
    }
    profile = SimpleNamespace(
        id=uuid.uuid4(),
        interviewer_id=interviewer.id,
        organization_id=interviewer.organization_id,
        version=1,
        knowledge_profile={
            "resolved_facets": interviewer.facets,
            "synthesis": {},
            "confirmed_topic_summaries": {},
            "session_summaries": [],
        },
        confidence_by_area={"technical": 0.5},
        open_questions=[existing_question],
        source_map={},
    )
    interviewer.knowledge_profile = profile

    onboarding_repo = _FakeOnboardingRepository(interviewer=interviewer)
    batch_repo = _FakeBatchRepository()
    service = _build_service(
        onboarding_repo=onboarding_repo,
        batch_repo=batch_repo,
        profile_repo=_FakeProfileRepository(profile=profile),
        planner=_FakePlanner(),
    )

    async def _fake_demo_strategy(_interviewer):
        return {"demo_flow_summary": "", "selected_video_ids": []}

    async def _fake_llm_match(*, existing_open_questions, resolutions):
        return AdminResolutionProposal(
            matches=[
                AdminResolutionMatchProposal(
                    input_question_key=service._open_question_key(resolutions[0]["question"]),
                    question_key=service._open_question_key(existing_open_questions[0]),
                    topic_id="technical",
                    topic_name="Technical Details",
                    resolution_summary="Retrieval and memory search performance is sub-200ms.",
                    field_confidence_updates={"technical": 0.97},
                )
            ]
        )

    service._build_demo_strategy = _fake_demo_strategy
    service._propose_admin_resolution_matches_with_llm = _fake_llm_match

    updated_profile, _ = await service.resolve_open_questions(
        interviewer.id,
        created_by_user_id=interviewer.created_by_user_id,
        resolutions=[
            {
                "question": {
                    "question": "What are the retrieval latency benchmarks?",
                    "source": "manual_review",
                },
                "answer": "Sub 200ms retrieval and search",
            }
        ],
    )

    assert updated_profile.open_questions == []
    assert (
        updated_profile.knowledge_profile["confirmed_topic_summaries"]["technical"]["summary"]
        == "Retrieval and memory search performance is sub-200ms."
    )
    assert updated_profile.confidence_by_area["technical"] == pytest.approx(0.97)


@pytest.mark.asyncio
async def test_merge_session_remaps_synthetic_topic_ids_to_canonical() -> None:
    """When a follow-up session uses synthetic topic IDs like ``open_question_0``,
    the merge should remap them back to canonical topic IDs via
    ``canonical_open_questions``."""
    interviewer = SimpleNamespace(
        id=uuid.uuid4(),
        organization_id=uuid.uuid4(),
        created_by_user_id=uuid.uuid4(),
        facets={"product": {"name": "Acme"}},
        synthesis={},
        knowledge_profile=None,
    )
    session = SimpleNamespace(
        id=uuid.uuid4(),
        interviewer_id=interviewer.id,
        interviewer=interviewer,
        ingestion_batch_id=uuid.uuid4(),
        review_summaries=[
            {
                "topic_id": "open_question_0",
                "topic_name": "Follow-up 1",
                "summary": "Pricing is usage-based with enterprise tiers.",
                "confirmed": True,
                "confidence_level": 0.85,
            },
            {
                "topic_id": "open_question_1",
                "topic_name": "Follow-up 2",
                "summary": "Main objection is vendor lock-in.",
                "confirmed": True,
                "confidence_level": 0.8,
            },
        ],
        field_confidence={"pricing_model": 0.85},
        summary="Follow-up session about pricing and objections",
        interview_rubric={
            "topics": [
                {
                    "id": "open_question_0",
                    "name": "Follow-up 1",
                    "questions": [{"question": "What are your pricing tiers?"}],
                },
                {
                    "id": "open_question_1",
                    "name": "Follow-up 2",
                    "questions": [{"question": "What objections do you hear most?"}],
                },
            ],
            "canonical_open_questions": [
                {
                    "question": "What are your pricing tiers?",
                    "topic_id": "pricing",
                    "source": "synthesis_unknown",
                },
                {
                    "question": "What objections do you hear most?",
                    "topic_id": "objections",
                    "source": "synthesis_unknown",
                },
            ],
        },
    )
    profile = SimpleNamespace(
        id=uuid.uuid4(),
        interviewer_id=interviewer.id,
        organization_id=interviewer.organization_id,
        version=1,
        knowledge_profile={
            "resolved_facets": interviewer.facets,
            "synthesis": {},
            "confirmed_topic_summaries": {},
            "session_summaries": [],
        },
        confidence_by_area={},
        open_questions=[
            {
                "question": "What are your pricing tiers?",
                "topic_id": "pricing",
                "source": "synthesis_unknown",
            },
            {
                "question": "What objections do you hear most?",
                "topic_id": "objections",
                "source": "synthesis_unknown",
            },
        ],
        source_map={},
    )
    interviewer.knowledge_profile = profile

    onboarding_repo = _FakeOnboardingRepository(session=session)
    service = _build_service(
        onboarding_repo=onboarding_repo,
        batch_repo=_FakeBatchRepository(),
        profile_repo=_FakeProfileRepository(profile=profile),
        planner=_FakePlanner(),
    )

    async def _fake_demo_strategy(_interviewer):
        return {"demo_flow_summary": "Start with setup", "selected_video_ids": []}

    service._build_demo_strategy = _fake_demo_strategy

    merged = await service.merge_session_into_profile(
        session.id,
        merge_reason="review_confirmed",
    )

    confirmed = merged.knowledge_profile["confirmed_topic_summaries"]
    # Synthetic IDs should NOT appear in the output
    assert "open_question_0" not in confirmed
    assert "open_question_1" not in confirmed
    # Canonical IDs should appear instead
    assert "pricing" in confirmed
    assert "objections" in confirmed
    assert "usage-based" in confirmed["pricing"]["summary"].lower()
    assert "vendor lock-in" in confirmed["objections"]["summary"].lower()


def test_open_questions_without_topic_id_grouped_into_single_followup() -> None:
    """Open questions without ``topic_id`` should be grouped under a single
    ``general_followup`` topic rather than creating N separate topics."""
    from onboarding.public_router import _build_focused_open_question_rubric

    interviewer = SimpleNamespace(
        interview_rubric={"initial_confidence": {}, "knowledge_gaps": [], "asset_summary": {}},
        knowledge_profile=SimpleNamespace(
            open_questions=[
                {"question": "What discovery questions do you ask?"},
                {"question": "How long is a typical sales cycle?"},
                {"question": "Who are the usual decision makers?"},
            ]
        ),
    )

    rubric = _build_focused_open_question_rubric(interviewer)

    topics = rubric.get("topics", [])
    # All three questions should be grouped under ONE topic
    assert len(topics) == 1
    topic = topics[0]
    assert topic["id"] == "general_followup"
    assert topic["name"] == "General Follow-ups"
    # Should have target_fields for confidence tracking
    assert topic["target_fields"] == ["company_prompt_body"]
    # All three questions should be in this single topic
    assert len(topic["questions"]) == 3
