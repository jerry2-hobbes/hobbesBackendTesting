from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from evals.evaluator_builder_agent import EvaluatorBuilderAgent
from evals.training_eval_context_service import (
    TrainingEvalContextService,
    build_training_context_metadata,
)


@pytest.mark.asyncio
async def test_training_eval_context_loads_primary_interviewer(monkeypatch):
    org_id = uuid.uuid4()
    interviewer_id = uuid.uuid4()
    profile_id = uuid.uuid4()
    asset_id = uuid.uuid4()
    video_id = uuid.uuid4()

    interviewer = SimpleNamespace(
        id=interviewer_id,
        organization_id=org_id,
        name="Acme training",
        description="Primary onboarding workspace",
        processing_status="completed",
        prompt_status="up_to_date",
        last_prompt_profile_version=7,
        website_url="https://acme.test",
        knowledge_base_url="https://docs.acme.test",
        synthesis={
            "company_profile": {"name": "Acme", "primary_value": "Reduce support tickets"},
            "goals": ["Help qualified visitors book demos"],
        },
        facets={"audience": {"primary": "RevOps leaders"}},
        interview_rubric={"topics": ["goals", "buyers"]},
        video_overview={"summary": "Product demo overview"},
        knowledge_asset_ids=[asset_id],
        selected_video_ids=[str(video_id)],
        knowledge_profile=SimpleNamespace(
            id=profile_id,
            version=3,
            knowledge_profile={"confirmed_topic_summaries": {"pricing": "Usage based"}},
            confidence_by_area={"pricing": 0.8},
            open_questions=["What integrations matter most?"],
        ),
    )
    asset = SimpleNamespace(
        id=asset_id,
        asset_type="url",
        title="Homepage",
        filename=None,
        url="https://acme.test",
        url_type="landing_page",
        summary="Acme helps teams automate support workflows.",
        facets={"product": {"category": "support automation"}},
    )
    video = SimpleNamespace(
        id=video_id,
        organization_id=org_id,
        title="Demo",
        original_filename="demo.mp4",
        description="Walkthrough of Acme workflows.",
        status="ready",
        video_metadata={"duration": 120},
    )

    class _OnboardingRepo:
        def __init__(self, _session):
            pass

        async def get_primary_interviewer_by_organization(self, organization_id):
            assert organization_id == org_id
            return interviewer

    class _AssetRepo:
        def __init__(self, _session):
            pass

        async def get_by_ids(self, asset_ids, organization_id):
            assert asset_ids == [asset_id]
            assert organization_id == org_id
            return [asset]

    class _VideoRepo:
        def __init__(self, _session):
            pass

        async def get_by_ids(self, video_ids):
            assert video_ids == [video_id]
            return [video]

    monkeypatch.setattr(
        "db.repositories.onboarding_repository.OnboardingRepository",
        _OnboardingRepo,
    )
    monkeypatch.setattr(
        "db.repositories.knowledge_asset_repository.KnowledgeAssetRepository",
        _AssetRepo,
    )
    monkeypatch.setattr(
        "db.repositories.organization_video_repository.OrganizationVideoRepository",
        _VideoRepo,
    )

    context = await TrainingEvalContextService(SimpleNamespace()).build_context(
        organization_id=str(org_id),
    )

    assert context["source"] == "onboarding_interviewer"
    assert context["interviewer_id"] == str(interviewer_id)
    assert context["knowledge_profile"]["id"] == str(profile_id)
    assert context["knowledge_profile"]["version"] == 3
    assert context["synthesis"]["company_profile"]["primary_value"] == "Reduce support tickets"
    assert context["assets"][0]["title"] == "Homepage"
    assert context["videos"][0]["title"] == "Demo"


def test_training_context_metadata_records_provenance():
    context = {
        "interviewer_id": "interviewer-1",
        "last_prompt_profile_version": 4,
        "knowledge_profile": {"id": "profile-1", "version": 2},
    }

    metadata = build_training_context_metadata(
        training_context=context,
        optimization_goal="Increase demo bookings",
        desired_outcome="Qualified visitors book a meeting",
        target_audience="RevOps leaders",
    )

    assert metadata == {
        "source": "training_context",
        "interviewer_id": "interviewer-1",
        "knowledge_profile_id": "profile-1",
        "knowledge_profile_version": 2,
        "training_snapshot_version": 4,
        "optimization_goal": "Increase demo bookings",
        "desired_outcome": "Qualified visitors book a meeting",
        "target_audience": "RevOps leaders",
    }


def test_builder_prompt_includes_goal_and_training_context():
    prompt = EvaluatorBuilderAgent._build_meta_prompt(
        "Evaluate whether the agent helps qualified visitors book a demo.",
        "Demo booking",
        training_context={
            "interviewer_id": "interviewer-1",
            "synthesis": {"goals": ["Book demos for qualified buyers"]},
        },
        optimization_goal="Increase qualified demo bookings",
        desired_outcome="Visitor books a meeting when fit is strong",
        target_audience="Operations leaders",
    )

    assert "Goal Context" in prompt
    assert "Increase qualified demo bookings" in prompt
    assert "Onboarding / Training Context" in prompt
    assert "Book demos for qualified buyers" in prompt
    assert "goal-level criterion" in prompt
    assert "diagnostic_tags" in prompt
