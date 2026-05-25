from types import SimpleNamespace
from uuid import uuid4

import pytest

from onboarding.services.interviewer_service import InterviewerService


@pytest.mark.asyncio
async def test_validate_selected_video_ids_all_owned(monkeypatch):
    org_id = uuid4()
    video_id = uuid4()

    class FakeVideoRepo:
        def __init__(self, _session):
            pass

        async def get_by_ids(self, lookup_ids):
            return [
                SimpleNamespace(id=lookup_id, organization_id=org_id)
                for lookup_id in lookup_ids
                if lookup_id == video_id
            ]

    monkeypatch.setattr(
        "onboarding.services.interviewer_service.OrganizationVideoRepository",
        FakeVideoRepo,
    )
    monkeypatch.setattr(
        "onboarding.services.interviewer_service.OnboardingRepository",
        lambda _session: SimpleNamespace(),
    )
    monkeypatch.setattr(
        "onboarding.services.interviewer_service.InterviewPlannerService",
        lambda _session: SimpleNamespace(),
    )

    service = InterviewerService(db_session=object())
    validated = await service._validate_selected_video_ids(org_id, [video_id])
    assert validated == [video_id]


@pytest.mark.asyncio
async def test_validate_selected_video_ids_rejects_non_org_video(monkeypatch):
    org_id = uuid4()
    other_org_id = uuid4()
    video_id = uuid4()

    class FakeVideoRepo:
        def __init__(self, _session):
            pass

        async def get_by_ids(self, lookup_ids):
            return [
                SimpleNamespace(id=lookup_id, organization_id=other_org_id)
                for lookup_id in lookup_ids
                if lookup_id == video_id
            ]

    monkeypatch.setattr(
        "onboarding.services.interviewer_service.OrganizationVideoRepository",
        FakeVideoRepo,
    )
    monkeypatch.setattr(
        "onboarding.services.interviewer_service.OnboardingRepository",
        lambda _session: SimpleNamespace(),
    )
    monkeypatch.setattr(
        "onboarding.services.interviewer_service.InterviewPlannerService",
        lambda _session: SimpleNamespace(),
    )

    service = InterviewerService(db_session=object())
    with pytest.raises(ValueError, match=str(video_id)):
        await service._validate_selected_video_ids(org_id, [video_id])
