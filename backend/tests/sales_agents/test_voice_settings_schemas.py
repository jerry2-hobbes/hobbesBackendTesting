from __future__ import annotations

import pytest
from pydantic import ValidationError

from sales_agents.schemas import VoiceSettings

pytestmark = pytest.mark.unit


def test_voice_settings_accepts_full_cartesia_emotion_list_entry() -> None:
    settings = VoiceSettings(
        voice_id="voice-123",
        emotion="joking/comedic",
    )

    assert settings.emotion == "joking/comedic"


def test_voice_settings_rejects_removed_metadata_fields() -> None:
    with pytest.raises(ValidationError):
        VoiceSettings(
            voice_id="voice-123",
            catalog_name="Katie",
        )

