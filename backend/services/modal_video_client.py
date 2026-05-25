"""
Modal video processing client.

Provides async interface to call Modal serverless functions for video conversion.
"""

import asyncio
import logging
import os
from typing import Optional

logger = logging.getLogger(__name__)

# Feature flag for Modal processing
MODAL_ENABLED = os.environ.get("MODAL_ENABLED", "false").lower() == "true"


class ModalVideoClientError(Exception):
    """Raised when Modal video processing fails."""
    pass


class ModalVideoClient:
    """
    Client for calling Modal video processing functions.

    Uses the Modal SDK to invoke serverless functions for rrweb-to-video conversion.
    """

    def __init__(self):
        self._modal_available = False
        self._function_from_urls = None
        self._initialize()

    def _initialize(self):
        """Initialize Modal SDK and lookup functions."""
        if not MODAL_ENABLED:
            logger.info("Modal video processing is disabled (MODAL_ENABLED=false)")
            return

        try:
            import modal
            self._modal_available = True

            # Lookup the deployed Modal functions using current API
            # These will be available after running: modal deploy modal_app/modal_app.py
            try:
                self._function_from_urls = modal.Function.from_name(
                    "hobbes-video-converter",
                    "process_from_urls",
                )
            except modal.exception.NotFoundError:
                logger.warning(
                    "Modal functions not found. Deploy with: "
                    "modal deploy modal_app/modal_app.py"
                )
                self._modal_available = False
                return

            logger.info("Modal video client initialized successfully")

        except ImportError:
            logger.warning("Modal SDK not installed - video processing will use local fallback")
            self._modal_available = False
        except Exception as e:
            logger.warning(f"Failed to initialize Modal client: {e}")
            self._modal_available = False

    @property
    def is_available(self) -> bool:
        """Check if Modal processing is available."""
        return MODAL_ENABLED and self._modal_available and self._function_from_urls is not None

    async def process_video_from_urls(
        self,
        events_url: str,
        audio_url: Optional[str] = None,
        width: int = 1920,
        height: int = 1080,
        fps: int = 15,
    ) -> bytes:
        """
        Process rrweb events to video using Modal, passing URLs instead of raw data.

        Modal downloads files directly from Supabase, avoiding large RPC payloads
        that cause OOM on the backend.

        Args:
            events_url: Public Supabase URL for events JSON
            audio_url: Optional public Supabase URL for audio file
            width: Output video width
            height: Output video height
            fps: Frames per second

        Returns:
            MP4 video bytes

        Raises:
            ModalVideoClientError: If processing fails
        """
        if not self.is_available:
            raise ModalVideoClientError(
                "Modal is not available. Set MODAL_ENABLED=true and deploy the Modal app."
            )

        try:
            logger.info(
                f"Calling Modal (URL-based) for video conversion ({width}x{height} @ {fps}fps)"
            )

            video_bytes = await asyncio.to_thread(
                self._function_from_urls.remote,
                events_url=events_url,
                audio_url=audio_url,
                width=width,
                height=height,
                fps=fps,
            )

            logger.info(f"Modal returned {len(video_bytes)} bytes")
            return video_bytes

        except Exception as e:
            logger.exception(f"Modal video processing (URL-based) failed: {e}")
            raise ModalVideoClientError(f"Modal processing failed: {e}")


# Singleton instance
_modal_client: Optional[ModalVideoClient] = None


def get_modal_video_client() -> ModalVideoClient:
    """Get or create the Modal video client singleton."""
    global _modal_client

    if _modal_client is None:
        _modal_client = ModalVideoClient()

    return _modal_client
