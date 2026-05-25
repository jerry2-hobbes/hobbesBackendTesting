from __future__ import annotations

from types import SimpleNamespace

import pytest

from scripts.rebuild_interview_session_profile_from_transcript import _build_repair_patch


pytestmark = pytest.mark.unit


class _FakeKnowledgeProfileService:
    def __init__(self):
        self.calls = []

    async def _build_profile_patch(self, session, *, profile, merge_reason):
        self.calls.append(
            {
                "session": session,
                "profile": profile,
                "merge_reason": merge_reason,
            }
        )
        return {"merge_reason": merge_reason, "confirmed_topic_summaries": {}}


@pytest.mark.asyncio
async def test_repair_script_builds_patch_through_canonical_service_path() -> None:
    service = _FakeKnowledgeProfileService()
    session = SimpleNamespace(id="session-id")
    profile = SimpleNamespace(id="profile-id")

    dry_run_patch = await _build_repair_patch(
        service,
        session,
        profile,
        apply=False,
    )
    apply_patch = await _build_repair_patch(
        service,
        session,
        profile,
        apply=True,
    )

    assert dry_run_patch["merge_reason"] == "transcript_repair_dry_run"
    assert apply_patch["merge_reason"] == "transcript_repair"
    assert service.calls == [
        {
            "session": session,
            "profile": profile,
            "merge_reason": "transcript_repair_dry_run",
        },
        {
            "session": session,
            "profile": profile,
            "merge_reason": "transcript_repair",
        },
    ]
