"""
Recording Processing Service.

Converts rrweb JSON recordings + audio into MP4 videos.

Supports two processing modes:
1. Modal (serverless): Set MODAL_ENABLED=true to use Modal.com for video conversion
2. Local (fallback): Uses local rrvideo/ffmpeg subprocess

Modal is preferred for reliability and scalability.
"""

import asyncio
import json
import logging
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Optional
from uuid import UUID, uuid4

import aiofiles

from services.modal_video_client import get_modal_video_client, MODAL_ENABLED
from services.storage_service import SupabaseStorageService

logger = logging.getLogger(__name__)

# Storage path templates
STORAGE_BUCKET = "hobbes-storage"
PRODUCT_VIDEOS_PATH = "product_videos/{organization_id}/{video_id}.{ext}"
DOM_RECORDINGS_PATH = "dom_recordings/{organization_id}/{video_id}.json"
AUDIO_RECORDINGS_PATH = "dom_recordings_audio/{organization_id}/{video_id}.{ext}"


class RecordingProcessingError(Exception):
    """Raised when recording processing fails."""
    pass


class RecordingProcessingService:
    """
    Service for processing rrweb recordings into MP4 videos.

    Supports two modes:
    - Modal (MODAL_ENABLED=true): Serverless processing via Modal.com
    - Local (fallback): Uses rrvideo/ffmpeg subprocess
    """

    def __init__(self, storage_service: SupabaseStorageService):
        self.storage_service = storage_service
        self._modal_client = get_modal_video_client()
        self._rrvideo_path = shutil.which("rrvideo")
        self._ffmpeg_path = shutil.which("ffmpeg")
        # Custom converter that avoids rrvideo's pipe deadlock issues
        self._custom_converter = Path(__file__).parent.parent.parent / "scripts" / "rrweb-to-video.js"

        if MODAL_ENABLED and self._modal_client.is_available:
            logger.info("Using Modal for video processing")
        elif not self._ffmpeg_path:
            logger.warning("ffmpeg not found in PATH - audio merging will fail")
        elif self._custom_converter.exists():
            logger.info("Using custom rrweb-to-video converter (local)")
        elif not self._rrvideo_path:
            logger.warning("No video converter available")

    async def upload_source_files(
        self,
        organization_id: UUID,
        video_id: UUID,
        events_json: str,
        audio_data: Optional[bytes] = None,
        audio_content_type: Optional[str] = None,
        audio_filename: Optional[str] = None,
    ) -> dict:
        """
        Upload source DOM recording and audio to storage (fast).

        Call this synchronously before returning the HTTP response.
        Returns source paths/URLs for the DB record.
        """
        # Validate JSON
        try:
            events = json.loads(events_json)
            if not isinstance(events, list) or len(events) == 0:
                raise RecordingProcessingError("Invalid events JSON: must be a non-empty array")
            logger.info(f"Validated {len(events)} rrweb events for {video_id}")
        except json.JSONDecodeError as e:
            raise RecordingProcessingError(f"Invalid JSON: {e}")

        # Upload source DOM JSON
        source_json_path = DOM_RECORDINGS_PATH.format(
            organization_id=organization_id, video_id=video_id
        )
        source_json_url = await self.storage_service.upload_bytes(
            bucket=STORAGE_BUCKET,
            file_path=source_json_path,
            data=events_json.encode("utf-8"),
            content_type="application/json",
        )
        logger.info(f"Uploaded source DOM recording to {source_json_path}")

        # Upload source audio
        source_audio_path = None
        allowed_audio_extensions = {"webm", "mp3", "wav", "ogg", "m4a"}
        if audio_data:
            audio_ext = "webm"
            if audio_filename and "." in audio_filename:
                ext = audio_filename.rsplit(".", 1)[-1].lower()
                if ext in allowed_audio_extensions:
                    audio_ext = ext
            elif audio_content_type and "mpeg" in audio_content_type:
                audio_ext = "mp3"
            elif audio_content_type and "mp3" in audio_content_type:
                audio_ext = "mp3"

            source_audio_path = AUDIO_RECORDINGS_PATH.format(
                organization_id=organization_id, video_id=video_id, ext=audio_ext
            )
            source_audio_url = await self.storage_service.upload_bytes(
                bucket=STORAGE_BUCKET,
                file_path=source_audio_path,
                data=audio_data,
                content_type=audio_content_type or "audio/webm",
            )
            logger.info(f"Uploaded source audio to {source_audio_path}")

        return {
            "source_dom_recording_url": source_json_url,
            "source_dom_recording_path": source_json_path,
            "source_dom_audio_path": source_audio_path,
            "source_audio_url": source_audio_url if audio_data else None,
        }

    async def convert_and_upload_video(
        self,
        organization_id: UUID,
        video_id: UUID,
        source_events_url: str,
        source_audio_url: Optional[str] = None,
        title: Optional[str] = None,
        resolution: tuple[int, int] = (1280, 720),
        fps: int = 15,
    ) -> dict:
        """
        Convert rrweb events to MP4 and upload (slow).

        Run this as a background task after returning the HTTP response.
        Accepts Supabase URLs instead of raw data to avoid holding large
        payloads in backend memory.

        Args:
            source_events_url: Public Supabase URL for events JSON
            source_audio_url: Optional public Supabase URL for audio file

        Returns video storage details for updating the DB record.
        """
        temp_dir = None

        try:
            temp_dir = tempfile.mkdtemp(prefix="hobbes_recording_")
            logger.info(f"Converting recording {video_id} in {temp_dir}")

            width, height = resolution

            # Use Modal if available, otherwise fall back to local processing
            if self._modal_client.is_available:
                logger.info(f"Processing via Modal URL-based ({width}x{height} @ {fps}fps)")
                video_bytes = await self._modal_client.process_video_from_urls(
                    events_url=source_events_url,
                    audio_url=source_audio_url,
                    width=width,
                    height=height,
                    fps=fps,
                )
                final_file = Path(temp_dir) / "output.mp4"
                final_file.write_bytes(video_bytes)
            else:
                # Local fallback: download files from Supabase URLs
                logger.info(f"Processing locally ({width}x{height} @ {fps}fps)")
                import httpx

                async with httpx.AsyncClient() as client:
                    logger.info("Downloading events JSON for local processing...")
                    resp = await client.get(source_events_url, timeout=300)
                    resp.raise_for_status()
                    events_json = resp.text

                events_file = Path(temp_dir) / "events.json"
                events_file.write_text(events_json)

                video_file = Path(temp_dir) / "video.mp4"
                await self._run_rrvideo(events_file, video_file, resolution, fps)

                if source_audio_url:
                    async with httpx.AsyncClient() as client:
                        logger.info("Downloading audio for local processing...")
                        resp = await client.get(source_audio_url, timeout=300)
                        resp.raise_for_status()
                        audio_data = resp.content

                    audio_file = Path(temp_dir) / "audio.webm"
                    audio_file.write_bytes(audio_data)

                    output_file = Path(temp_dir) / "output.mp4"
                    await self._merge_audio_video(video_file, audio_file, output_file)
                    final_file = output_file
                else:
                    final_file = video_file

            # Upload final video to Supabase
            file_size = final_file.stat().st_size
            storage_path = PRODUCT_VIDEOS_PATH.format(
                organization_id=organization_id, video_id=video_id, ext="mp4"
            )

            logger.info(f"Uploading {file_size} bytes to {storage_path}")

            async with aiofiles.open(final_file, "rb") as f:
                video_bytes = await f.read()

            supabase_url = await self.storage_service.upload_bytes(
                bucket=STORAGE_BUCKET,
                file_path=storage_path,
                data=video_bytes,
                content_type="video/mp4",
            )

            logger.info(f"Recording {video_id} converted successfully")

            return {
                "video_id": str(video_id),
                "storage_path": storage_path,
                "supabase_url": supabase_url,
                "file_size": file_size,
                "mime_type": "video/mp4",
                "title": title or f"Recording {video_id}",
            }

        except RecordingProcessingError:
            raise
        except Exception as e:
            logger.exception(f"Failed to convert recording {video_id}")
            raise RecordingProcessingError(f"Conversion failed: {e}")
        finally:
            if temp_dir and os.path.exists(temp_dir):
                try:
                    shutil.rmtree(temp_dir)
                except Exception as e:
                    logger.warning(f"Failed to cleanup temp dir {temp_dir}: {e}")

    async def _run_rrvideo(
        self,
        events_file: Path,
        output_file: Path,
        resolution: tuple[int, int],
        fps: int,
    ) -> None:
        """
        Convert rrweb events to video (LOCAL FALLBACK).

        This is only used when Modal is not available (MODAL_ENABLED=false).
        Uses custom converter or rrvideo CLI.
        """
        width, height = resolution

        # Prefer custom converter - it captures frames to disk, avoiding pipe deadlock
        if self._custom_converter.exists():
            await self._run_custom_converter(events_file, output_file, width, height, fps)
        elif self._rrvideo_path:
            await self._run_rrvideo_cli(events_file, output_file)
        else:
            raise RecordingProcessingError("No video converter available")

    async def _run_custom_converter(
        self,
        events_file: Path,
        output_file: Path,
        width: int,
        height: int,
        fps: int,
    ) -> None:
        """
        Run our custom rrweb-to-video converter.
        Captures frames to disk then encodes, avoiding pipe deadlocks.
        """
        import time

        cmd = [
            "node",
            "--max-old-space-size=4096",
            str(self._custom_converter),
            "--input", str(events_file),
            "--output", str(output_file),
            "--fps", str(fps),
            "--width", str(width),
            "--height", str(height),
        ]

        logger.info(f"Running custom converter: node rrweb-to-video.js")

        env = {
            **os.environ,
            "PUPPETEER_SKIP_CHROMIUM_DOWNLOAD": "true",
            "PUPPETEER_EXECUTABLE_PATH": os.environ.get(
                "PUPPETEER_EXECUTABLE_PATH", "/usr/bin/chromium"
            ),
        }

        process = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=env,
        )

        start_time = time.time()
        max_timeout = 1800  # 30 minutes
        last_progress = 0

        try:
            while True:
                try:
                    line = await asyncio.wait_for(
                        process.stdout.readline(),
                        timeout=60  # 1 minute without output = problem
                    )
                    if not line:
                        break

                    text = line.decode(errors="replace").strip()

                    # Parse progress messages
                    if text.startswith("PROGRESS:"):
                        parts = text.split(":", 2)
                        if len(parts) >= 2:
                            try:
                                percent = int(parts[1])
                                msg = parts[2] if len(parts) > 2 else ""
                                if percent > last_progress:
                                    logger.info(f"rrweb-to-video progress: {percent}% - {msg}")
                                    last_progress = percent
                            except ValueError:
                                pass
                    elif text.startswith("ERROR:"):
                        logger.error(f"rrweb-to-video: {text}")
                    elif text.startswith("SUCCESS:"):
                        logger.info(f"rrweb-to-video: {text}")
                    elif text.startswith("EVENTS:") or text.startswith("DURATION:") or text.startswith("FRAMES:"):
                        logger.info(f"rrweb-to-video: {text}")

                except asyncio.TimeoutError:
                    elapsed = time.time() - start_time
                    if elapsed > max_timeout:
                        logger.error(f"Custom converter timeout after {int(elapsed)}s")
                        process.kill()
                        raise RecordingProcessingError("Video conversion timed out after 30 minutes")
                    logger.info(f"rrweb-to-video still running... {int(elapsed)}s elapsed")

            await process.wait()

            if process.returncode != 0:
                raise RecordingProcessingError(f"Custom converter failed with code {process.returncode}")

            if not output_file.exists():
                raise RecordingProcessingError("Custom converter did not produce output file")

            logger.info(f"rrweb-to-video completed: {output_file.stat().st_size} bytes")

        except asyncio.CancelledError:
            process.kill()
            raise

    async def _run_rrvideo_cli(
        self,
        events_file: Path,
        output_file: Path,
    ) -> None:
        """
        Fallback: Run original rrvideo CLI.
        Has known pipe deadlock issues with long recordings.
        """
        import time

        config_file = "/etc/rrvideo.config.json"
        cmd = [
            self._rrvideo_path,
            "--input", str(events_file),
            "--output", str(output_file),
        ]

        if os.path.exists(config_file):
            cmd.extend(["--config", config_file])

        logger.info(f"Running rrvideo CLI (fallback): {' '.join(cmd)}")

        process = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env={
                **os.environ,
                "PUPPETEER_SKIP_CHROMIUM_DOWNLOAD": "true",
                "PUPPETEER_EXECUTABLE_PATH": os.environ.get(
                    "PUPPETEER_EXECUTABLE_PATH", "/usr/bin/chromium"
                ),
            },
        )

        # Simple timeout-based approach for fallback
        try:
            stdout, stderr = await asyncio.wait_for(
                process.communicate(),
                timeout=1800  # 30 minutes
            )

            if process.returncode != 0:
                error_msg = stderr.decode() if stderr else "Unknown error"
                logger.error(f"rrvideo failed: {error_msg}")
                raise RecordingProcessingError(f"rrvideo failed: {error_msg}")

            if not output_file.exists():
                raise RecordingProcessingError("rrvideo did not produce output file")

            logger.info(f"rrvideo completed: {output_file.stat().st_size} bytes")

        except asyncio.TimeoutError:
            process.kill()
            raise RecordingProcessingError("rrvideo timed out after 30 minutes")

    async def _merge_audio_video(
        self,
        video_file: Path,
        audio_file: Path,
        output_file: Path,
    ) -> None:
        """
        Merge video and audio using ffmpeg.
        """
        if not self._ffmpeg_path:
            raise RecordingProcessingError("ffmpeg is not installed")

        # ffmpeg command to merge video and audio
        # -i video: input video
        # -i audio: input audio
        # -c:v copy: copy video stream (no re-encoding)
        # -c:a aac: encode audio to AAC
        # -shortest: end when shortest input ends
        cmd = [
            self._ffmpeg_path,
            "-y",  # Overwrite output
            "-i", str(video_file),
            "-i", str(audio_file),
            "-c:v", "libx264",  # Re-encode to H.264 for better compatibility
            "-preset", "fast",
            "-crf", "23",
            "-c:a", "aac",
            "-b:a", "128k",
            "-shortest",
            "-movflags", "+faststart",  # Enable streaming
            str(output_file),
        ]

        logger.info(f"Running ffmpeg: {' '.join(cmd)}")

        try:
            process = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )

            stdout, stderr = await asyncio.wait_for(
                process.communicate(),
                timeout=600,  # 10 minute timeout
            )

            if process.returncode != 0:
                error_msg = stderr.decode() if stderr else "Unknown error"
                logger.error(f"ffmpeg failed: {error_msg}")
                raise RecordingProcessingError(f"ffmpeg merge failed: {error_msg}")

            if not output_file.exists():
                raise RecordingProcessingError("ffmpeg did not produce output file")

            logger.info(f"ffmpeg completed: {output_file.stat().st_size} bytes")

        except asyncio.TimeoutError:
            raise RecordingProcessingError("ffmpeg timed out after 10 minutes")


# Singleton instance
_recording_processing_service: Optional[RecordingProcessingService] = None


def get_recording_processing_service() -> RecordingProcessingService:
    """Get or create the recording processing service singleton."""
    global _recording_processing_service

    if _recording_processing_service is None:
        from services.storage_service import storage_service
        _recording_processing_service = RecordingProcessingService(storage_service)

    return _recording_processing_service
