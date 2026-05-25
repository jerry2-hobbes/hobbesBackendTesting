from __future__ import annotations

import logging

import pytest

from video_segmentation.services import video_frame_service

pytestmark = pytest.mark.unit


@pytest.mark.asyncio
async def test_transcribe_audio_skips_when_cartesia_package_missing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    audio_path = tmp_path / "sample.wav"
    audio_path.write_bytes(b"test")

    monkeypatch.setenv("CARTESIA_API_KEY", "cartesia-key")
    monkeypatch.setattr(video_frame_service, "Cartesia", None)
    caplog.set_level(logging.ERROR)

    result = await video_frame_service.transcribe_audio(str(audio_path))

    assert result == {"words": [], "segments": []}
    assert "cartesia package is not installed" in caplog.text
