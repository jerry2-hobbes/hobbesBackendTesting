from __future__ import annotations

import pytest

from video_segmentation.services.gemini_metadata_service import GeminiMetadataService

pytestmark = pytest.mark.unit


def test_build_metadata_prompt_includes_user_instructions() -> None:
    service = GeminiMetadataService.__new__(GeminiMetadataService)

    prompt = service._build_metadata_prompt(
        'Segment 0 (ID: seg-1): 0:00 - 0:10\n  Narration: "Overview of the dashboard"',
        include_overview=False,
        metadata_instructions="Use customer-friendly labels and emphasize permissions.",
    )

    assert "USER-PROVIDED METADATA INSTRUCTIONS" in prompt
    assert "Use customer-friendly labels and emphasize permissions." in prompt


def test_build_metadata_prompt_omits_user_instructions_section_when_missing() -> None:
    service = GeminiMetadataService.__new__(GeminiMetadataService)

    prompt = service._build_metadata_prompt(
        'Segment 0 (ID: seg-1): 0:00 - 0:10\n  Narration: "Overview of the dashboard"',
        include_overview=False,
        metadata_instructions=None,
    )

    assert "USER-PROVIDED METADATA INSTRUCTIONS" not in prompt
