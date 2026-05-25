"""
Voice service module for browser WebSocket sessions with multimodal context.

This package exposes the FastAPI router and shared configuration so that the
main application can mount the endpoints and downstream consumers can access
the centralised settings object.

Imports of ``router`` and voice-related modules are lazy so that lightweight
consumers (e.g. the segmentation Lambda) can import submodules like
``voice_pipeline.workflow_steps`` without pulling in pipecat/onnxruntime.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .config import phone_config, PhoneConfig

if TYPE_CHECKING:
    from fastapi import APIRouter


def __getattr__(name: str):
    if name == "router":
        from .api import router
        return router
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = ["router", "phone_config", "PhoneConfig"]
