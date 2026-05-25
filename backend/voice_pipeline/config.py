"""Configuration helpers for the voice pipeline."""
from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from typing import Optional

from dotenv import load_dotenv

# Ensure environment variables are loaded when running locally.
load_dotenv()
DEFAULT_CARTESIA_VOICE_ID = "9626c31c-bec5-4cca-baa8-f8ba9e84c8bc"


@dataclass(frozen=True)
class PhoneConfig:
    """Centralised configuration for the browser voice pipeline."""

    # Real-time audio + LLM providers
    deepgram_api_key: Optional[str]
    elevenlabs_api_key: Optional[str]
    openai_api_key: Optional[str]
    google_project_id: Optional[str]

    # Calendar booking
    cal_com_link: Optional[str]

    # General service configuration
    default_voice_id: str
    enable_debug_logging: bool

    @classmethod
    def load(cls) -> "PhoneConfig":
        """Create a config object from environment variables."""
        return cls(
            deepgram_api_key=os.getenv("DEEPGRAM_API_KEY"),
            elevenlabs_api_key=os.getenv("ELEVEN_LABS_API_KEY"),
            openai_api_key=os.getenv("OPENAI_API_KEY"),
            google_project_id=os.getenv("GOOGLE_PROJECT_ID"),
            cal_com_link=os.getenv("CAL_COM_LINK"),
            default_voice_id=os.getenv("PHONE_DEFAULT_VOICE_ID", DEFAULT_CARTESIA_VOICE_ID),
            enable_debug_logging=os.getenv("PHONE_AGENT_DEBUG", "false").lower() in {"1", "true", "yes"},
        )


@lru_cache(maxsize=1)
def get_phone_config() -> PhoneConfig:
    """Return a memoized config instance."""
    return PhoneConfig.load()


# Convenience alias for modules that prefer attribute-style access.
phone_config = get_phone_config()
