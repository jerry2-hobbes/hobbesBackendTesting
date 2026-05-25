from __future__ import annotations

import pytest

from integrations.cartesia_router import _build_cache_path

pytestmark = pytest.mark.unit


def test_preview_cache_path_changes_with_pronunciation_version() -> None:
    base_kwargs = {
        "voice_id": "voice-1",
        "speed": 0.9,
        "emotion": "confident",
        "text": "Sample",
    }

    without_pronunciation = _build_cache_path(
        pronunciation_version=None,
        **base_kwargs,
    )
    with_pronunciation = _build_cache_path(
        pronunciation_version="2026-03-21T10:00:00+00:00",
        **base_kwargs,
    )

    assert without_pronunciation != with_pronunciation
