"""
Segment clip generation service.

Creates trimmed, streamable MP4 clips for individual video segments and uploads
them to storage for low-latency playback.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import tempfile
from pathlib import Path
from typing import Optional, Tuple
from uuid import UUID

from storage.service import storage_service, StorageService

logger = logging.getLogger(__name__)


class SegmentClipService:
    """Generate and upload per-segment MP4 clips."""

    STORAGE_PREFIX = "video_clips"

    def __init__(self, storage: Optional[StorageService] = None, ffmpeg_path: Optional[str] = None):
        self.storage = storage or storage_service
        self.ffmpeg_path = ffmpeg_path or shutil.which("ffmpeg")
        if not self.ffmpeg_path:
            raise RuntimeError("ffmpeg is required for segment clip generation")

    async def generate_clip(
        self,
        video_url: str,
        start_time_seconds: float,
        end_time_seconds: float,
        output_path: Optional[str] = None,
    ) -> str:
        """Generate a normalized MP4 clip for a segment."""
        if end_time_seconds <= start_time_seconds:
            raise ValueError("Segment end time must be greater than start time")

        if output_path is None:
            temp_file = tempfile.NamedTemporaryFile(suffix=".mp4", delete=False)
            output_path = temp_file.name
            temp_file.close()

        duration_seconds = max(end_time_seconds - start_time_seconds, 0.1)

        cmd = [
            self.ffmpeg_path,
            "-y",
            "-ss", f"{start_time_seconds:.3f}",
            "-i", video_url,
            "-t", f"{duration_seconds:.3f}",
            "-c:v", "libx264",
            "-preset", "fast",
            "-crf", "23",
            "-pix_fmt", "yuv420p",
            "-c:a", "aac",
            "-b:a", "128k",
            "-movflags", "+faststart",
            output_path,
        ]

        logger.info(
            "[SEGMENT_CLIP] Generating clip %.1fs-%.1fs from %s",
            start_time_seconds,
            end_time_seconds,
            video_url[:160],
        )

        process = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=600)

        if process.returncode != 0:
            raise RuntimeError(
                f"ffmpeg failed with code {process.returncode}: {(stderr or stdout).decode(errors='ignore')}"
            )

        if not Path(output_path).exists():
            raise RuntimeError("ffmpeg did not create a clip file")

        return output_path

    def build_storage_path(
        self,
        organization_id: UUID,
        video_id: UUID,
        segment_id: UUID,
    ) -> str:
        return f"{self.STORAGE_PREFIX}/{organization_id}/{video_id}/{segment_id}.mp4"

    async def upload_clip(
        self,
        local_path: str,
        organization_id: UUID,
        video_id: UUID,
        segment_id: UUID,
        bucket_name: Optional[str] = None,
    ) -> Tuple[str, str]:
        """Upload a generated clip and return storage path + public URL."""
        storage_path = self.build_storage_path(organization_id, video_id, segment_id)

        with open(local_path, "rb") as file_obj:
            clip_bytes = file_obj.read()

        public_url = await self.storage.upload_bytes(
            bucket=bucket_name or self.storage.bucket_name,
            file_path=storage_path,
            data=clip_bytes,
            content_type="video/mp4",
            cache_control="31536000",
        )

        return storage_path, public_url

    async def generate_and_upload_clip(
        self,
        video_url: str,
        start_time_seconds: float,
        end_time_seconds: float,
        organization_id: UUID,
        video_id: UUID,
        segment_id: UUID,
        bucket_name: Optional[str] = None,
    ) -> Tuple[str, str]:
        """Convenience wrapper for generating and uploading a clip."""
        local_path = await self.generate_clip(
            video_url=video_url,
            start_time_seconds=start_time_seconds,
            end_time_seconds=end_time_seconds,
        )
        try:
            return await self.upload_clip(
                local_path=local_path,
                organization_id=organization_id,
                video_id=video_id,
                segment_id=segment_id,
                bucket_name=bucket_name,
            )
        finally:
            try:
                Path(local_path).unlink()
            except FileNotFoundError:
                pass
            except Exception as exc:
                logger.warning("[SEGMENT_CLIP] Failed to remove temp clip %s: %s", local_path, exc)
