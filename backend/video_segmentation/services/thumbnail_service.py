"""
Thumbnail Generation Service.

Generates thumbnail images from video segments using ffmpeg.
Stores thumbnails in Supabase Storage and provides signed URLs.
"""

import asyncio
import logging
import subprocess
import tempfile
from pathlib import Path
from typing import Optional, Tuple
from uuid import UUID

from services.storage_service import SupabaseStorageService as StorageService

logger = logging.getLogger(__name__)


class ThumbnailService:
    """
    Service for generating and managing video segment thumbnails.

    Uses ffmpeg to extract frames at specified timestamps,
    stores them in Supabase Storage.
    """

    # Thumbnail configuration
    THUMBNAIL_WIDTH = 640  # Reasonable width for previews
    THUMBNAIL_QUALITY = 2  # JPEG quality (1-31, lower is better)
    STORAGE_BUCKET = "hobbes-storage"
    THUMBNAIL_PREFIX = "thumbnails"

    def __init__(self, storage_service: Optional[StorageService] = None):
        """
        Initialize the thumbnail service.

        Args:
            storage_service: Optional storage service instance
        """
        self.storage = storage_service

    async def generate_thumbnail(
        self,
        video_path: str,
        timestamp_seconds: float,
        output_path: Optional[str] = None,
    ) -> str:
        """
        Extract a frame from video at specified timestamp.

        Args:
            video_path: Path to video file (local or URL)
            timestamp_seconds: Time in seconds to extract frame
            output_path: Optional output path (auto-generated if not provided)

        Returns:
            Path to generated thumbnail image

        Raises:
            subprocess.CalledProcessError: If ffmpeg fails
            FileNotFoundError: If video not found
        """
        if output_path is None:
            # Create temp file for output
            temp_file = tempfile.NamedTemporaryFile(
                suffix=".jpg",
                delete=False
            )
            output_path = temp_file.name
            temp_file.close()

        logger.info(
            "[THUMBNAIL] Extracting frame at %.1fs from %s",
            timestamp_seconds,
            video_path[:100]
        )

        # Build ffmpeg command
        # -ss before -i for fast seeking
        # -vframes 1 to extract single frame
        # -vf scale to resize
        # -q:v for JPEG quality
        # -strict unofficial to handle non-standard YUV colorspace
        cmd = [
            "ffmpeg",
            "-ss", str(timestamp_seconds),
            "-i", video_path,
            "-vframes", "1",
            "-vf", f"scale={self.THUMBNAIL_WIDTH}:-1",
            "-q:v", str(self.THUMBNAIL_QUALITY),
            "-strict", "unofficial",
            "-y",  # Overwrite output
            output_path
        ]

        # Run ffmpeg in thread pool to avoid blocking
        try:
            await asyncio.to_thread(
                subprocess.run,
                cmd,
                check=True,
                capture_output=True,
                timeout=30,  # 30 second timeout
            )
            logger.info("[THUMBNAIL] Generated thumbnail: %s", output_path)
            return output_path

        except subprocess.CalledProcessError as e:
            logger.error(
                "[THUMBNAIL] ffmpeg failed: %s\nstderr: %s",
                e.returncode,
                e.stderr.decode() if e.stderr else "no output"
            )
            raise
        except subprocess.TimeoutExpired:
            logger.error("[THUMBNAIL] ffmpeg timed out after 30s")
            raise

    async def generate_segment_thumbnail(
        self,
        video_url: str,
        start_time_seconds: float,
        end_time_seconds: float,
    ) -> str:
        """
        Generate thumbnail for a segment at its midpoint.

        Args:
            video_url: URL to video file
            start_time_seconds: Segment start time
            end_time_seconds: Segment end time

        Returns:
            Path to generated thumbnail
        """
        # Use midpoint of segment for thumbnail
        midpoint = (start_time_seconds + end_time_seconds) / 2
        return await self.generate_thumbnail(video_url, midpoint)

    async def upload_thumbnail(
        self,
        local_path: str,
        organization_id: UUID,
        video_id: UUID,
        segment_id: UUID,
    ) -> Tuple[str, str]:
        """
        Upload thumbnail to Supabase Storage.

        Args:
            local_path: Path to local thumbnail file
            organization_id: Organization ID
            video_id: Video ID
            segment_id: Segment ID

        Returns:
            Tuple of (storage_path, signed_url)
        """
        if self.storage is None:
            raise ValueError("StorageService not configured")

        # Build storage path
        storage_path = (
            f"{self.THUMBNAIL_PREFIX}/{organization_id}/{video_id}/{segment_id}.jpg"
        )

        # Read thumbnail file
        with open(local_path, "rb") as f:
            thumbnail_data = f.read()

        logger.info(
            "[THUMBNAIL] Uploading to storage: %s (%d bytes)",
            storage_path,
            len(thumbnail_data)
        )

        try:
            # Upload bytes to Supabase
            public_url = await self.storage.upload_bytes(
                bucket=self.STORAGE_BUCKET,
                file_path=storage_path,
                data=thumbnail_data,
                content_type="image/jpeg",
            )

            # Get signed URL for the thumbnail (or use public URL)
            signed_url = await self.storage.get_signed_url(
                bucket=self.STORAGE_BUCKET,
                file_path=storage_path,
                expires_in=3600 * 24 * 7,  # 7 days
            )

            logger.info("[THUMBNAIL] Uploaded successfully: %s", storage_path)
            return storage_path, signed_url

        except Exception as e:
            logger.error("[THUMBNAIL] Upload failed: %s", str(e))
            raise

    async def generate_and_upload_thumbnail(
        self,
        video_url: str,
        start_time_seconds: float,
        end_time_seconds: float,
        organization_id: UUID,
        video_id: UUID,
        segment_id: UUID,
    ) -> Tuple[str, str]:
        """
        Generate and upload thumbnail for a segment.

        Convenience method that combines generation and upload.

        Args:
            video_url: URL to video file
            start_time_seconds: Segment start time
            end_time_seconds: Segment end time
            organization_id: Organization ID
            video_id: Video ID
            segment_id: Segment ID

        Returns:
            Tuple of (storage_path, signed_url)
        """
        # Generate thumbnail
        local_path = await self.generate_segment_thumbnail(
            video_url=video_url,
            start_time_seconds=start_time_seconds,
            end_time_seconds=end_time_seconds,
        )

        try:
            # Upload to storage
            storage_path, signed_url = await self.upload_thumbnail(
                local_path=local_path,
                organization_id=organization_id,
                video_id=video_id,
                segment_id=segment_id,
            )
            return storage_path, signed_url

        finally:
            # Clean up local file
            try:
                Path(local_path).unlink()
            except Exception:
                pass  # Ignore cleanup errors

    async def generate_thumbnails_batch(
        self,
        video_url: str,
        segments: list,
        organization_id: UUID,
        video_id: UUID,
        concurrency: int = 3,
    ) -> list:
        """
        Generate thumbnails for multiple segments.

        Args:
            video_url: URL to video file
            segments: List of segment dicts with start_time_seconds, end_time_seconds, id
            organization_id: Organization ID
            video_id: Video ID
            concurrency: Max concurrent thumbnail generations

        Returns:
            List of results with segment_id, storage_path, signed_url
        """
        import asyncio

        results = []
        semaphore = asyncio.Semaphore(concurrency)

        async def process_segment(segment):
            async with semaphore:
                segment_id = segment.get("id")
                try:
                    storage_path, signed_url = await self.generate_and_upload_thumbnail(
                        video_url=video_url,
                        start_time_seconds=segment["start_time_seconds"],
                        end_time_seconds=segment["end_time_seconds"],
                        organization_id=organization_id,
                        video_id=video_id,
                        segment_id=segment_id,
                    )
                    return {
                        "segment_id": str(segment_id),
                        "storage_path": storage_path,
                        "signed_url": signed_url,
                        "success": True,
                    }
                except Exception as e:
                    logger.error(
                        "[THUMBNAIL] Failed for segment %s: %s",
                        segment_id,
                        str(e)
                    )
                    return {
                        "segment_id": str(segment_id),
                        "error": str(e),
                        "success": False,
                    }

        # Process all segments concurrently (with limit)
        tasks = [process_segment(seg) for seg in segments]
        results = await asyncio.gather(*tasks)

        success_count = sum(1 for r in results if r.get("success"))
        logger.info(
            "[THUMBNAIL] Batch complete: %d/%d succeeded",
            success_count,
            len(segments)
        )

        return results

    async def refresh_signed_url(
        self,
        storage_path: str,
        expires_in: int = 3600 * 24 * 7,
    ) -> str:
        """
        Get a new signed URL for an existing thumbnail.

        Args:
            storage_path: Path in storage bucket
            expires_in: URL validity in seconds (default 7 days)

        Returns:
            New signed URL
        """
        if self.storage is None:
            raise ValueError("StorageService not configured")

        return await self.storage.get_signed_url(
            bucket=self.STORAGE_BUCKET,
            path=storage_path,
            expires_in=expires_in,
        )
