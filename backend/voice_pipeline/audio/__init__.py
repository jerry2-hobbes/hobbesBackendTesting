"""
Audio processing utilities for browser voice pipeline sessions.

This subpackage contains voice agents that bridge WebSocket connections
with AI services using Pipecat's modular STT/LLM/TTS pipeline.

Pipecat and its dependencies (onnxruntime, cartesia) are optional —
they are only installed in the ECS image, not in the segmentation Lambda.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .pipecat_voice_agent import PipecatVoiceAgent


def __getattr__(name: str):
    if name == "PipecatVoiceAgent":
        from .pipecat_voice_agent import PipecatVoiceAgent
        return PipecatVoiceAgent
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = ["PipecatVoiceAgent"]
