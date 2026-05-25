"""
API router for processing rrweb recordings into videos.

Handles uploading rrweb JSON + audio and converting to MP4 videos.
Source files are uploaded synchronously; video conversion runs in the background.
"""
import logging
from typing import Optional
from uuid import UUID, uuid4

from fastapi import APIRouter, File, UploadFile, HTTPException, Form, BackgroundTasks, Depends
from pydantic import BaseModel, Field

# File upload limits (large to support 40+ minute recordings)
MAX_EVENTS_JSON_SIZE = 2 * 1024 * 1024 * 1024  # 2GB max for events JSON
MAX_AUDIO_SIZE = 2 * 1024 * 1024 * 1024  # 2GB max for audio
ALLOWED_AUDIO_TYPES = {"audio/webm", "audio/mpeg", "audio/mp3", "video/webm"}

from db.postgres.postgres_session import get_postgres_session
from db.repositories.organization_video_repository import OrganizationVideoRepository
from voice_pipeline.services.recording.recording_processing_service import (
    get_recording_processing_service,
    RecordingProcessingError,
    PRODUCT_VIDEOS_PATH,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/recordings", tags=["recordings"])


# =============================================================================
# Request/Response Models
# =============================================================================

class ProcessRecordingResponse(BaseModel):
    """Response from processing a recording."""
    video_id: str
    status: str
    message: str
    video_url: Optional[str] = None


class RecordingStatusResponse(BaseModel):
    """Response for recording status check."""
    video_id: str
    status: str
    video_url: Optional[str] = None
    error_message: Optional[str] = None


# =============================================================================
# Background Task: Video Conversion + Pipeline
# =============================================================================

async def _background_convert_and_process(
    video_id: UUID,
    organization_id: UUID,
    source_events_url: str,
    source_audio_url: Optional[str],
    title: Optional[str],
    auto_segment: bool,
):
    """
    Background task: convert rrweb to MP4, upload, update DB, then segment.

    Receives Supabase URLs (small strings) instead of raw data, so the large
    events_json and audio_data can be freed when the request handler returns.
    """
    try:
        service = get_recording_processing_service()
        result = await service.convert_and_upload_video(
            organization_id=organization_id,
            video_id=video_id,
            source_events_url=source_events_url,
            source_audio_url=source_audio_url,
            title=title,
        )

        # Update DB record with final video path.
        # If auto-segmentation will follow, mark as "segmenting" so the
        # platform doesn't show the video as ready before segments exist.
        target_status = "segmenting" if auto_segment else "ready"
        async with get_postgres_session() as session:
            video_repo = OrganizationVideoRepository(session)
            await video_repo.update_video_ready(
                video_id=video_id,
                supabase_storage_path=result["storage_path"],
                file_size_bytes=result["file_size"],
                mime_type=result["mime_type"],
                status=target_status,
            )
            await session.commit()

        logger.info(f"[RECORDING] Video {video_id} conversion complete (status={target_status})")

        # Run auto-segmentation pipeline
        if auto_segment:
            from voice_pipeline.videos_router import _background_auto_segment
            logger.info("[RECORDING] Triggering auto-segmentation for video %s", video_id)
            await _background_auto_segment(
                video_id=video_id,
                organization_id=organization_id,
                min_segment_duration=7,
                max_segment_duration=20,
                target_segment_duration=13,
                generate_thumbnails=True,
                custom_instructions=None,
            )

    except Exception as e:
        logger.exception(f"[RECORDING] Background processing failed for {video_id}: {e}")
        try:
            async with get_postgres_session() as session:
                video_repo = OrganizationVideoRepository(session)
                await video_repo.update_status(video_id, "failed", str(e))
                await session.commit()
        except Exception as db_err:
            logger.exception(f"[RECORDING] Failed to update error status for {video_id}: {db_err}")


# =============================================================================
# API Endpoints
# =============================================================================

@router.post("/process", response_model=ProcessRecordingResponse)
async def process_recording(
    background_tasks: BackgroundTasks,
    organization_id: str = Form(..., description="Organization ID"),
    events_json: UploadFile = File(..., description="rrweb events JSON file"),
    audio: Optional[UploadFile] = File(None, description="Audio file (webm/mp3)"),
    title: Optional[str] = Form(None, description="Video title"),
    auto_segment: bool = Form(True, description="Automatically segment the video"),
):
    """
    Process an rrweb recording into an MP4 video.

    1. Validates and reads uploaded files
    2. Uploads source DOM JSON + audio to storage (synchronous)
    3. Creates organization_video DB record with status "processing"
    4. Returns immediately with video_id
    5. Background: converts to MP4, uploads video, updates DB to "ready"
    6. Background: optionally triggers auto-segmentation pipeline

    Use GET /status/{video_id} to poll for completion.
    """
    try:
        org_id = UUID(organization_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid organization_id")

    # Read and validate uploaded files
    try:
        events_content = await events_json.read()
        if len(events_content) > MAX_EVENTS_JSON_SIZE:
            raise HTTPException(
                status_code=400,
                detail=f"Events JSON too large. Maximum size is {MAX_EVENTS_JSON_SIZE // (1024*1024)}MB"
            )
        events_str = events_content.decode("utf-8")
    except HTTPException:
        raise
    except Exception as e:
        logger.warning(f"Failed to read events JSON: {e}")
        raise HTTPException(status_code=400, detail="Failed to read events JSON file")

    audio_data = None
    audio_content_type = None
    if audio:
        audio_content_type = audio.content_type
        if audio_content_type and audio_content_type not in ALLOWED_AUDIO_TYPES:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid audio type. Allowed types: {', '.join(ALLOWED_AUDIO_TYPES)}"
            )
        try:
            audio_data = await audio.read()
            if len(audio_data) > MAX_AUDIO_SIZE:
                raise HTTPException(
                    status_code=400,
                    detail=f"Audio file too large. Maximum size is {MAX_AUDIO_SIZE // (1024*1024)}MB"
                )
        except HTTPException:
            raise
        except Exception as e:
            logger.warning(f"Failed to read audio file: {e}")
            raise HTTPException(status_code=400, detail="Failed to read audio file")

    # Generate video_id upfront so we can create the DB record before conversion
    video_id = uuid4()

    # Upload source files synchronously (fast — just storage writes)
    try:
        service = get_recording_processing_service()
        source_result = await service.upload_source_files(
            organization_id=org_id,
            video_id=video_id,
            events_json=events_str,
            audio_data=audio_data,
            audio_content_type=audio_content_type,
            audio_filename=audio.filename if audio else None,
        )
    except RecordingProcessingError as e:
        logger.error(f"Source upload failed: {e}")
        raise HTTPException(status_code=500, detail="Failed to upload recording files. Please try again.")

    # Pre-compute the final video storage path
    video_storage_path = PRODUCT_VIDEOS_PATH.format(
        organization_id=org_id, video_id=video_id, ext="mp4"
    )

    # Create DB record with status "processing" — video file doesn't exist yet
    try:
        async with get_postgres_session() as session:
            video_repo = OrganizationVideoRepository(session)

            video = await video_repo.create_video(
                organization_id=org_id,
                original_filename=title or "recording.mp4",
                title=title or f"Recording {video_id}",
                supabase_storage_path=video_storage_path,
                supabase_bucket_name="hobbes-storage",
                video_id=video_id,
                source_dom_recording_url=source_result.get("source_dom_recording_url"),
                source_dom_recording_path=source_result.get("source_dom_recording_path"),
                source_dom_audio_path=source_result.get("source_dom_audio_path"),
            )

            await session.commit()

            logger.info(f"Created organization_video record: {video_id} (processing)")

    except Exception as e:
        logger.exception(f"Failed to create video record: {e}")
        raise HTTPException(status_code=500, detail="Failed to save video record. Please try again.")

    # Push video conversion + segmentation to background.
    # Pass URLs (small strings) instead of raw data so events_str and
    # audio_data are freed when this request handler returns.
    background_tasks.add_task(
        _background_convert_and_process,
        video_id=video_id,
        organization_id=org_id,
        source_events_url=source_result["source_dom_recording_url"],
        source_audio_url=source_result.get("source_audio_url"),
        title=title,
        auto_segment=auto_segment,
    )

    return ProcessRecordingResponse(
        video_id=str(video_id),
        status="processing",
        message="Recording uploaded. Video conversion started in background.",
    )


@router.get("/status/{video_id}", response_model=RecordingStatusResponse)
async def get_recording_status(video_id: str):
    """
    Get the processing status of a recording.

    Returns the current status and video URL if ready.
    """
    try:
        vid = UUID(video_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid video_id")

    try:
        async with get_postgres_session() as session:
            video_repo = OrganizationVideoRepository(session)
            video = await video_repo.get_by_id(vid)

            if not video:
                raise HTTPException(status_code=404, detail="Video not found")

            # Get video URL if ready
            video_url = None
            if video.status == "ready" and video.supabase_storage_path:
                from storage.service import storage_service
                video_url = await storage_service.get_signed_url(
                    bucket_name=video.supabase_bucket_name or "hobbes-storage",
                    path=video.supabase_storage_path,
                    expires_in=3600,
                )

            return RecordingStatusResponse(
                video_id=str(video.id),
                status=video.status,
                video_url=video_url,
                error_message=video.error_message,
            )

    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"Failed to get recording status: {e}")
        raise HTTPException(status_code=500, detail="Failed to get recording status. Please try again.")
