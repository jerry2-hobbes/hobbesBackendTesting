"""
API router for organization video upload and management.

NOTE: This router uses local PostgreSQL storage for segmentation (no CloudGlue dependency).
"""

from __future__ import annotations

import asyncio
import logging
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, UploadFile

from auth.dependencies import ensure_user_org_access, get_current_user
from auth.schemas import UserResponse
from common.error_utils import describe_exception
from db.postgres.postgres_session import get_postgres_session
from db.repositories.demo_recording_session_repository import DemoRecordingSessionRepository
from db.repositories.onboarding_repository import OnboardingRepository
from db.repositories.organization_video_repository import OrganizationVideoRepository
from db.repositories.video_segment_repository import VideoSegmentRepository
from db.utils import is_connection_closed_error
from storage.service import storage_service
from voice_pipeline.content_variants import (
    apply_video_playlist_metadata,
    resolve_segment_playlist_group,
    resolve_segment_playlist_policy,
)
from voice_pipeline.services.prompt_review_service import (
    PROMPT_REVIEW_STATUS_IGNORED,
    PROMPT_REVIEW_STATUS_LIBRARY_ONLY,
    PROMPT_REVIEW_STATUS_PENDING,
    get_prompt_review,
)
from video_segmentation.services.gemini_segment_suggestion_service import GeminiSegmentSuggestionService
from video_segmentation.services.local_segmentation_service import LocalSegmentationService
from video_segmentation.services.thumbnail_service import ThumbnailService
from video_segmentation.segmentation_router_support import get_signed_thumbnail_url, get_signed_thumbnail_urls
from voice_pipeline.videos_router_jobs import background_auto_segment as run_background_auto_segment
from voice_pipeline.videos_router_models import (
    ConfirmUploadRequest,
    RequestUploadRequest,
    RequestUploadResponse,
    UpdateVideoPlaylistControlsRequest,
    VideoListResponse,
    VideoStatusResponse,
    VideoUploadResponse,
)
from voice_pipeline.videos_router_support import (
    UNSET,
    extract_video_playlist_controls,
    get_signed_video_url,
    get_video_url_for_processing,
    merge_video_segmentation_sources,
    merge_video_playlist_controls,
    refresh_video_prompt_snapshot,
    update_segmentation_status,
    update_video_status,
    validate_video_file as validate_video_file_impl,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/videos", tags=["videos"])

_UNSET = UNSET


def _merge_video_playlist_controls(
    video_metadata: Optional[dict],
    *,
    playlist_policy: object = _UNSET,
    playlist_group: object = _UNSET,
) -> dict:
    return merge_video_playlist_controls(
        video_metadata,
        playlist_policy=playlist_policy,
        playlist_group=playlist_group,
    )


def _extract_video_playlist_controls(video_metadata: Optional[dict]) -> tuple[Optional[str], Optional[str]]:
    return extract_video_playlist_controls(video_metadata)


async def _refresh_video_prompt_snapshot(organization_id: UUID) -> None:
    await refresh_video_prompt_snapshot(logger, organization_id)


async def _get_signed_video_url(storage_path: Optional[str]) -> Optional[str]:
    return await get_signed_video_url(logger, storage_path)


async def _get_signed_thumbnail_url(storage_path: Optional[str]) -> Optional[str]:
    return await get_signed_thumbnail_url(logger, storage_path)


async def _get_signed_thumbnail_urls(storage_paths: list[Optional[str]]) -> dict[str, str]:
    return await get_signed_thumbnail_urls(logger, storage_paths)


async def _update_video_status(
    session,
    video_id: UUID,
    status: str,
    error_message: object = _UNSET,
) -> None:
    await update_video_status(
        session,
        video_id,
        status,
        error_message=error_message,
    )


async def _update_segmentation_status(
    session,
    segmentation_id: UUID,
    status: str,
    error_message: object = _UNSET,
    name: object = _UNSET,
) -> None:
    await update_segmentation_status(
        session,
        segmentation_id,
        status,
        error_message=error_message,
        name=name,
    )


def _get_video_url_for_processing(video) -> Optional[str]:
    return get_video_url_for_processing(video)


def validate_video_file(file: UploadFile) -> None:
    validate_video_file_impl(file)


async def _serialize_video_status(video) -> VideoStatusResponse:
    playlist_policy, playlist_group = _extract_video_playlist_controls(video.video_metadata)
    storage_url = await _get_signed_video_url(video.supabase_storage_path)
    source_dom_recording_url = await _get_signed_video_url(video.source_dom_recording_path)
    source_dom_audio_url = await _get_signed_video_url(video.source_dom_audio_path)

    return VideoStatusResponse(
        video_id=str(video.id),
        organization_id=str(video.organization_id),
        filename=video.original_filename,
        title=video.title,
        description=video.description,
        status=video.status,
        error_message=video.error_message,
        storage_path=video.supabase_storage_path,
        storage_url=storage_url,
        source_dom_recording_url=source_dom_recording_url or video.source_dom_recording_url,
        source_dom_audio_url=source_dom_audio_url,
        duration_seconds=video.duration_seconds,
        file_size_bytes=video.file_size_bytes,
        mime_type=video.mime_type,
        playlist_policy=playlist_policy,
        playlist_group=playlist_group,
        created_at=video.created_at.isoformat(),
        updated_at=video.updated_at.isoformat(),
    )


async def _background_auto_segment(
    video_id: UUID,
    organization_id: UUID,
    min_segment_duration: int,
    max_segment_duration: int,
    target_segment_duration: int,
    generate_thumbnails: bool,
    custom_instructions: Optional[str] = None,
    metadata_instructions: Optional[str] = None,
) -> None:
    from services.storage_service import SupabaseStorageService
    from video_segmentation.services.segment_clip_service import SegmentClipService
    from db.repositories.video_segmentation_repository import VideoSegmentationRepository

    await run_background_auto_segment(
        video_id=video_id,
        organization_id=organization_id,
        min_segment_duration=min_segment_duration,
        max_segment_duration=max_segment_duration,
        target_segment_duration=target_segment_duration,
        generate_thumbnails=generate_thumbnails,
        custom_instructions=custom_instructions,
        metadata_instructions=metadata_instructions,
        logger=logger,
        get_postgres_session_factory=get_postgres_session,
        organization_video_repository_cls=OrganizationVideoRepository,
        video_segmentation_repository_cls=VideoSegmentationRepository,
        video_segment_repository_cls=VideoSegmentRepository,
        gemini_segment_suggestion_service_cls=GeminiSegmentSuggestionService,
        local_segmentation_service_cls=LocalSegmentationService,
        thumbnail_service_cls=ThumbnailService,
        segment_clip_service_factory=SegmentClipService,
        storage_service_factory=SupabaseStorageService,
        update_video_status_func=_update_video_status,
        update_segmentation_status_func=_update_segmentation_status,
        get_video_url_for_processing_func=_get_video_url_for_processing,
        is_connection_closed_error_func=is_connection_closed_error,
        describe_exception_func=describe_exception,
    )


@router.post("/request-upload", response_model=RequestUploadResponse)
async def request_upload_url(
    request: RequestUploadRequest,
    current_user: UserResponse = Depends(get_current_user),
):
    """Request a signed upload URL for direct client upload to Supabase."""
    logger.info(
        "[VIDEO_UPLOAD] Requesting upload URL for %s (org: %s)",
        request.filename,
        request.organization_id,
    )

    ensure_user_org_access(current_user, request.organization_id)

    try:
        org_uuid = UUID(request.organization_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid organization_id format")

    try:
        storage_path, signed_url = storage_service.generate_signed_upload_url(
            file_type="product_video",
            organization_id=request.organization_id,
            filename=request.filename,
        )
        logger.info("[VIDEO_UPLOAD] Generated signed URL: %s", storage_path)
    except Exception as exc:
        logger.error("[VIDEO_UPLOAD] Failed to generate signed URL: %s", str(exc), exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to generate upload URL: {str(exc)}")

    async with get_postgres_session() as db_session:
        video_repo = OrganizationVideoRepository(db_session)

        try:
            video = await video_repo.create_video(
                organization_id=org_uuid,
                original_filename=request.filename,
                supabase_storage_path=storage_path,
                supabase_bucket_name=storage_service.bucket_name,
                title=request.title or request.filename,
                description=request.description,
                file_size_bytes=0,
                mime_type="video/mp4",
                video_metadata=_merge_video_playlist_controls(
                    None,
                    playlist_policy=request.playlist_policy,
                    playlist_group=request.playlist_group,
                ),
            )
            await db_session.commit()
            logger.info("[VIDEO_UPLOAD] Created pending video record: %s", video.id)
        except Exception as exc:
            logger.error("[VIDEO_UPLOAD] Database create failed: %s", str(exc), exc_info=True)
            raise HTTPException(status_code=500, detail=f"Failed to create video record: {str(exc)}")

    return RequestUploadResponse(
        video_id=str(video.id),
        upload_url=signed_url,
        storage_path=storage_path,
        expires_in=3600,
    )


@router.post("/confirm-upload/{video_id}")
async def confirm_upload(
    video_id: str,
    background_tasks: BackgroundTasks,
    request: ConfirmUploadRequest,
    current_user: UserResponse = Depends(get_current_user),
):
    """Confirm that video upload is complete and optionally trigger auto-segmentation."""
    logger.info(
        "[VIDEO_UPLOAD] Confirming upload for video %s (mode: %s)",
        video_id,
        request.segmentation_mode,
    )

    try:
        vid_uuid = UUID(video_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid video_id format")

    async with get_postgres_session() as db_session:
        video_repo = OrganizationVideoRepository(db_session)
        video = await video_repo.get_by_id(vid_uuid)

        if not video:
            raise HTTPException(status_code=404, detail="Video not found")

        ensure_user_org_access(current_user, str(video.organization_id))

        if video.status != "pending":
            raise HTTPException(
                status_code=400,
                detail=f"Video status is '{video.status}', expected 'pending'",
            )

        try:
            file_info = storage_service.get_file_info(video.supabase_storage_path)
            file_size = file_info.get("size", 0)
            mime_type = file_info.get("mimetype", "video/mp4")

            logger.info(
                "[VIDEO_UPLOAD] Verified file in Supabase: %s (size: %d bytes)",
                video.supabase_storage_path,
                file_size,
            )

            video.file_size_bytes = file_size
            video.mime_type = mime_type
            if request.source_dom_recording_path:
                video.source_dom_recording_path = request.source_dom_recording_path
                logger.info("[VIDEO_UPLOAD] Video has DOM recording path: %s", request.source_dom_recording_path)
            if request.source_dom_recording_url:
                video.source_dom_recording_url = request.source_dom_recording_url
                logger.info("[VIDEO_UPLOAD] Video has DOM recording source: %s", request.source_dom_recording_url)
            if request.source_dom_audio_path:
                video.source_dom_audio_path = request.source_dom_audio_path
                logger.info("[VIDEO_UPLOAD] Video has DOM audio path: %s", request.source_dom_audio_path)
            if "source_action_timeline_path" in request.model_fields_set:
                video.video_metadata = merge_video_segmentation_sources(
                    video.video_metadata,
                    source_action_timeline_path=request.source_action_timeline_path,
                )
                if request.source_action_timeline_path:
                    logger.info(
                        "[VIDEO_UPLOAD] Video has action timeline path: %s",
                        request.source_action_timeline_path,
                    )
            if "playlist_policy" in request.model_fields_set:
                video.video_metadata = _merge_video_playlist_controls(
                    video.video_metadata,
                    playlist_policy=request.playlist_policy,
                )
            if "playlist_group" in request.model_fields_set:
                video.video_metadata = _merge_video_playlist_controls(
                    video.video_metadata,
                    playlist_group=request.playlist_group,
                )
            await db_session.commit()
        except Exception as exc:
            logger.error("[VIDEO_UPLOAD] Failed to verify file in Supabase: %s", str(exc), exc_info=True)
            raise HTTPException(
                status_code=400,
                detail=f"File not found in Supabase storage. Did the upload complete? Error: {str(exc)}",
            )

        if request.segmentation_mode == "none":
            await video_repo.update_status(vid_uuid, "ready")
            await db_session.commit()

            return {
                "message": "Video upload confirmed. No segmentation requested.",
                "video_id": video_id,
                "status": "ready",
                "file_size": file_size,
            }

        if request.segmentation_mode == "auto":
            await video_repo.update_status(vid_uuid, "segmenting")
            await db_session.commit()

            from video_segmentation.segmentation_step_functions_client import (
                STEP_FUNCTIONS_ENABLED,
                start_segmentation_execution,
            )

            if STEP_FUNCTIONS_ENABLED:
                try:
                    import asyncio

                    sfn_config = {
                        "min_segment_duration": request.min_segment_duration,
                        "max_segment_duration": request.max_segment_duration,
                        "target_segment_duration": request.target_segment_duration,
                        "generate_thumbnails": request.generate_thumbnails,
                        "custom_instructions": request.custom_instructions,
                        "metadata_instructions": request.metadata_instructions,
                    }
                    execution_arn = await asyncio.to_thread(
                        start_segmentation_execution,
                        organization_id=str(video.organization_id),
                        video_id=str(vid_uuid),
                        config=sfn_config,
                        user_id=str(current_user.id) if current_user else None,
                    )
                    logger.info(
                        "[VIDEO_UPLOAD] Started SFN segmentation execution: %s",
                        execution_arn,
                    )
                except Exception as sfn_exc:
                    logger.error(
                        "[VIDEO_UPLOAD] Failed to start SFN execution, falling back to background task: %s",
                        sfn_exc,
                    )
                    background_tasks.add_task(
                        _background_auto_segment,
                        video_id=vid_uuid,
                        organization_id=video.organization_id,
                        min_segment_duration=request.min_segment_duration,
                        max_segment_duration=request.max_segment_duration,
                        target_segment_duration=request.target_segment_duration,
                        generate_thumbnails=request.generate_thumbnails,
                        custom_instructions=request.custom_instructions,
                        metadata_instructions=request.metadata_instructions,
                    )
            else:
                background_tasks.add_task(
                    _background_auto_segment,
                    video_id=vid_uuid,
                    organization_id=video.organization_id,
                    min_segment_duration=request.min_segment_duration,
                    max_segment_duration=request.max_segment_duration,
                    target_segment_duration=request.target_segment_duration,
                    generate_thumbnails=request.generate_thumbnails,
                    custom_instructions=request.custom_instructions,
                    metadata_instructions=request.metadata_instructions,
                )

            logger.info(
                "[VIDEO_UPLOAD] Scheduled auto-segmentation (sfn=%s, thumbnails=%s, segmentation_instructions=%s, metadata_instructions=%s)",
                STEP_FUNCTIONS_ENABLED,
                request.generate_thumbnails,
                "yes" if request.custom_instructions else "none",
                "yes" if request.metadata_instructions else "none",
            )

            return {
                "message": "Video upload confirmed. Auto-segmentation started in background.",
                "video_id": video_id,
                "status": "segmenting",
                "file_size": file_size,
                "segmentation_mode": "auto",
                "custom_instructions": request.custom_instructions,
                "metadata_instructions": request.metadata_instructions,
                "options": {
                    "min_segment_duration": request.min_segment_duration,
                    "max_segment_duration": request.max_segment_duration,
                    "target_segment_duration": request.target_segment_duration,
                    "generate_thumbnails": request.generate_thumbnails,
                },
            }

        raise HTTPException(
            status_code=400,
            detail=f"Invalid segmentation_mode: '{request.segmentation_mode}'. Must be one of: none, auto",
        )


@router.post("/upload", response_model=VideoUploadResponse)
async def upload_video(
    organization_id: str = Form(...),
    file: UploadFile = File(...),
    title: Optional[str] = Form(None),
    description: Optional[str] = Form(None),
    playlist_policy: str = Form("mixable"),
    playlist_group: Optional[str] = Form(None),
    current_user: UserResponse = Depends(get_current_user),
):
    """Upload a video for an organization through the legacy server-side path."""
    logger.info("[VIDEO_UPLOAD] Uploading video for organization %s: %s", organization_id, file.filename)

    ensure_user_org_access(current_user, organization_id)

    try:
        org_uuid = UUID(organization_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid organization_id format")

    validate_video_file(file)

    try:
        upload_result = await storage_service.upload_file(
            file=file,
            file_type="product_video",
            organization_id=organization_id,
        )
        logger.info(
            "[VIDEO_UPLOAD] ✓ Uploaded to storage: %s (size: %d bytes)",
            upload_result.storage_path,
            upload_result.file_size,
        )
    except Exception as exc:
        logger.error("[VIDEO_UPLOAD] ✗ Storage upload failed: %s", str(exc), exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to upload video to storage: {str(exc)}")

    async with get_postgres_session() as db_session:
        video_repo = OrganizationVideoRepository(db_session)

        try:
            video = await video_repo.create_video(
                organization_id=org_uuid,
                original_filename=file.filename,
                supabase_storage_path=upload_result.storage_path,
                supabase_bucket_name=storage_service.bucket_name,
                title=title or file.filename,
                description=description,
                file_size_bytes=upload_result.file_size,
                mime_type=upload_result.content_type,
                video_metadata=_merge_video_playlist_controls(
                    None,
                    playlist_policy=playlist_policy,
                    playlist_group=playlist_group,
                ),
            )
            await db_session.commit()
            logger.info("[VIDEO_UPLOAD] ✓ Created database record: %s", video.id)
        except Exception as exc:
            logger.error("[VIDEO_UPLOAD] ✗ Database create failed: %s", str(exc), exc_info=True)
            try:
                await storage_service.delete_file(upload_result.storage_path)
            except Exception:
                pass
            raise HTTPException(status_code=500, detail=f"Failed to create video record: {str(exc)}")

    storage_url = await _get_signed_video_url(upload_result.storage_path)
    playlist_policy_value, playlist_group_value = _extract_video_playlist_controls(video.video_metadata)

    return VideoUploadResponse(
        video_id=str(video.id),
        organization_id=str(video.organization_id),
        filename=video.original_filename,
        storage_path=video.supabase_storage_path,
        storage_url=storage_url,
        file_size_bytes=video.file_size_bytes,
        status=video.status,
        playlist_policy=playlist_policy_value,
        playlist_group=playlist_group_value,
        message="Video uploaded successfully. Use /confirm-upload/{video_id} to trigger segmentation.",
    )


@router.patch("/{video_id}/playlist-controls", response_model=VideoStatusResponse)
async def update_video_playlist_controls(
    video_id: str,
    request: UpdateVideoPlaylistControlsRequest,
    current_user: UserResponse = Depends(get_current_user),
):
    """Update playlist controls for an existing video and propagate them to its segments."""
    try:
        vid_uuid = UUID(video_id)
        org_uuid = UUID(request.organization_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid video_id or organization_id format")

    ensure_user_org_access(current_user, request.organization_id)

    async with get_postgres_session() as db_session:
        video_repo = OrganizationVideoRepository(db_session)
        segment_repo = VideoSegmentRepository(db_session)

        video = await video_repo.get_by_id(vid_uuid)
        if not video:
            raise HTTPException(status_code=404, detail="Video not found")
        if video.organization_id != org_uuid:
            raise HTTPException(status_code=403, detail="Video doesn't belong to organization")

        updated_video_metadata = dict(video.video_metadata or {})
        if "playlist_policy" in request.model_fields_set:
            updated_video_metadata = _merge_video_playlist_controls(
                updated_video_metadata,
                playlist_policy=request.playlist_policy,
            )
        if "playlist_group" in request.model_fields_set:
            updated_video_metadata = _merge_video_playlist_controls(
                updated_video_metadata,
                playlist_group=request.playlist_group,
            )

        video.video_metadata = updated_video_metadata

        segments = await segment_repo.get_all_for_video(vid_uuid)
        for segment in segments:
            await segment_repo.update_segment(
                segment_id=segment.id,
                custom_metadata=apply_video_playlist_metadata(
                    segment.custom_metadata,
                    updated_video_metadata,
                ),
                commit=False,
            )

        await db_session.commit()

    await _refresh_video_prompt_snapshot(org_uuid)

    async with get_postgres_session() as db_session:
        video_repo = OrganizationVideoRepository(db_session)
        refreshed_video = await video_repo.get_by_id(vid_uuid)
        if not refreshed_video:
            raise HTTPException(status_code=404, detail="Video not found after update")
        return await _serialize_video_status(refreshed_video)


@router.get("/status/{video_id}", response_model=VideoStatusResponse)
async def get_video_status(
    video_id: str,
    current_user: UserResponse = Depends(get_current_user),
):
    """Get the processing status of a video."""
    try:
        vid_uuid = UUID(video_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid video_id format")

    async with get_postgres_session() as db_session:
        video_repo = OrganizationVideoRepository(db_session)
        video = await video_repo.get_by_id(vid_uuid)

        if not video:
            raise HTTPException(status_code=404, detail="Video not found")

        ensure_user_org_access(current_user, str(video.organization_id))
        return await _serialize_video_status(video)


@router.get("/organization/{organization_id}", response_model=VideoListResponse)
async def list_organization_videos(
    organization_id: str,
    status: Optional[str] = None,
    current_user: UserResponse = Depends(get_current_user),
):
    """List all videos for an organization."""
    try:
        ensure_user_org_access(current_user, organization_id)
        org_uuid = UUID(organization_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid organization_id format")

    async with get_postgres_session() as db_session:
        video_repo = OrganizationVideoRepository(db_session)
        videos = await video_repo.get_all_for_organization(org_uuid, status=status)
        video_responses = [await _serialize_video_status(video) for video in videos]
        return VideoListResponse(videos=video_responses, total=len(videos))


def _catalog_status_for_segment(segment) -> str:
    metadata = segment.custom_metadata or {}
    review = get_prompt_review(metadata)
    review_status = review.get("status")
    if review_status == PROMPT_REVIEW_STATUS_PENDING:
        return "pending"
    if review_status == PROMPT_REVIEW_STATUS_LIBRARY_ONLY:
        return "library_only"
    if review_status == PROMPT_REVIEW_STATUS_IGNORED:
        return "ignored"
    if metadata.get("catalog_status") in {"active", "library_only", "pending", "ignored"}:
        return str(metadata["catalog_status"])
    return "active"


def _demo_video_url(video) -> str | None:
    metadata = getattr(video, "video_metadata", None) or {}
    media_url = metadata.get("media_url")
    return str(media_url) if media_url else None


@router.get("/organization/{organization_id}/segments")
async def list_organization_segments(
    organization_id: str,
    current_user: UserResponse = Depends(get_current_user),
):
    """List every segment in an organization in the content-library catalog shape."""
    try:
        ensure_user_org_access(current_user, organization_id)
        org_uuid = UUID(organization_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid organization_id format")

    async with get_postgres_session() as db_session:
        segment_repo = VideoSegmentRepository(db_session)
        segments = await segment_repo.get_all_for_organization(org_uuid)
        thumbnail_url_by_path = await _get_signed_thumbnail_urls([
            segment.thumbnail_storage_path for segment in segments
        ])

        video_url_cache: dict[str, str | None] = {}
        catalog_items = []
        groups: set[str] = set()
        counts = {
            "active": 0,
            "library_only": 0,
            "pending": 0,
            "ignored": 0,
        }

        for segment in segments:
            video = segment.organization_video
            video_id = str(segment.organization_video_id)
            if video_id not in video_url_cache:
                video_url_cache[video_id] = _demo_video_url(video) or await _get_signed_video_url(
                    video.supabase_storage_path if video else None
                )
            video_url = video_url_cache[video_id]
            playback_type = "video" if video_url else "unknown"
            status_value = _catalog_status_for_segment(segment)
            counts[status_value] += 1
            playlist_group = resolve_segment_playlist_group(segment, video=video)
            playlist_policy = resolve_segment_playlist_policy(segment, video=video)
            if playlist_group:
                groups.add(playlist_group)
            review = get_prompt_review(segment.custom_metadata)
            thumbnail_url = (
                thumbnail_url_by_path.get(segment.thumbnail_storage_path)
                if segment.thumbnail_storage_path
                else segment.thumbnail_url
            )

            catalog_items.append(
                {
                    "segment_id": str(segment.id),
                    "video_id": video_id,
                    "video_title": video.title if video else None,
                    "video_filename": video.original_filename if video else None,
                    "video_status": video.status if video else None,
                    "catalog_status": status_value,
                    "is_active": status_value == "active",
                    "segment_type": segment.segment_type,
                    "start_time": segment.start_time_seconds,
                    "end_time": segment.end_time_seconds,
                    "duration": segment.duration_seconds,
                    "has_clip_asset": bool(segment.clip_storage_path),
                    "playback_start_time": segment.start_time_seconds,
                    "playback_end_time": segment.end_time_seconds,
                    "playback_type": playback_type,
                    "media_url": video_url,
                    "video_url": video_url,
                    "dom_recording_url": None,
                    "dom_audio_url": None,
                    "thumbnail_url": thumbnail_url,
                    "label": segment.label,
                    "description": segment.description,
                    "summary": segment.description,
                    "tags": segment.tags or [],
                    "ai_context": segment.ai_context,
                    "visual_description": segment.visual_description,
                    "speech_transcript": segment.speech_transcript,
                    "scene_text": segment.scene_text,
                    "content_type": segment.content_type,
                    "overview_position": segment.overview_position,
                    "playlist_group": playlist_group,
                    "playlist_policy": playlist_policy,
                    "review_status": review.get("status"),
                    "review_decision": review.get("review_decision"),
                    "recommended_action": review.get("recommended_action"),
                    "reason": review.get("reason"),
                    "confidence": review.get("confidence"),
                    "matched_segment": None,
                    "custom_metadata": segment.custom_metadata or {},
                }
            )

    return {
        "organization_id": organization_id,
        "total_segments": len(catalog_items),
        "active_count": counts["active"],
        "library_count": counts["library_only"],
        "pending_count": counts["pending"],
        "ignored_count": counts["ignored"],
        "available_groups": sorted(groups),
        "segments": catalog_items,
    }


@router.delete("/{video_id}")
async def delete_video(
    video_id: str,
    current_user: UserResponse = Depends(get_current_user),
):
    """Delete a video and all associated resources."""
    try:
        vid_uuid = UUID(video_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid video_id format")

    async with get_postgres_session() as db_session:
        video_repo = OrganizationVideoRepository(db_session)
        segment_repo = VideoSegmentRepository(db_session)
        demo_recording_session_repo = DemoRecordingSessionRepository(db_session)
        onboarding_repo = OnboardingRepository(db_session)

        video = await video_repo.get_by_id(vid_uuid)
        if not video:
            raise HTTPException(status_code=404, detail="Video not found")

        ensure_user_org_access(current_user, str(video.organization_id))

        attached_interviewers = await onboarding_repo.get_active_interviewers_using_content_video(
            video.organization_id,
            vid_uuid,
        )
        if attached_interviewers:
            target = next((item for item in attached_interviewers if item.is_primary), attached_interviewers[0])
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "attached_to_training",
                    "message": "This video is attached to an active training workspace.",
                    "interviewer_id": str(target.id),
                    "interviewer_name": target.name,
                    "is_primary": bool(target.is_primary),
                },
            )

        thumbnails_deleted = 0
        clips_deleted = 0
        dom_segments_deleted = 0
        dom_recordings_deleted = 0
        dom_audio_deleted = 0
        demo_recording_sessions_deleted = 0

        try:
            segments = await segment_repo.get_all_for_video(vid_uuid)
            for segment in segments:
                if segment.thumbnail_storage_path:
                    try:
                        await storage_service.delete_file(segment.thumbnail_storage_path)
                        thumbnails_deleted += 1
                    except Exception as exc:
                        logger.warning(
                            "[VIDEO_DELETE] Failed to delete thumbnail %s: %s",
                            segment.thumbnail_storage_path,
                            str(exc),
                        )
                if segment.clip_storage_path:
                    try:
                        await storage_service.delete_file(segment.clip_storage_path)
                        clips_deleted += 1
                    except Exception as exc:
                        logger.warning(
                            "[VIDEO_DELETE] Failed to delete clip %s: %s",
                            segment.clip_storage_path,
                            str(exc),
                        )
                dom_meta = (segment.custom_metadata or {}).get("dom_recording") if segment.custom_metadata else None
                dom_segment_path = dom_meta.get("storage_path") if isinstance(dom_meta, dict) else None
                if dom_segment_path:
                    try:
                        await storage_service.delete_file(dom_segment_path)
                        dom_segments_deleted += 1
                    except Exception as exc:
                        logger.warning(
                            "[VIDEO_DELETE] Failed to delete DOM segment %s: %s",
                            dom_segment_path,
                            str(exc),
                        )
            if thumbnails_deleted > 0:
                logger.info("[VIDEO_DELETE] ✓ Deleted %d thumbnails", thumbnails_deleted)
            if clips_deleted > 0:
                logger.info("[VIDEO_DELETE] ✓ Deleted %d clips", clips_deleted)
            if dom_segments_deleted > 0:
                logger.info("[VIDEO_DELETE] ✓ Deleted %d DOM segment files", dom_segments_deleted)
        except Exception as exc:
            logger.warning("[VIDEO_DELETE] Failed to delete thumbnails: %s", str(exc))

        if video.source_dom_recording_path:
            try:
                await storage_service.delete_file(video.source_dom_recording_path)
                dom_recordings_deleted += 1
                logger.info("[VIDEO_DELETE] ✓ Deleted DOM recording: %s", video.source_dom_recording_path)
            except Exception as exc:
                logger.warning(
                    "[VIDEO_DELETE] Failed to delete DOM recording %s: %s",
                    video.source_dom_recording_path,
                    str(exc),
                )
        if video.source_dom_audio_path:
            try:
                await storage_service.delete_file(video.source_dom_audio_path)
                dom_audio_deleted += 1
                logger.info("[VIDEO_DELETE] ✓ Deleted DOM audio: %s", video.source_dom_audio_path)
            except Exception as exc:
                logger.warning(
                    "[VIDEO_DELETE] Failed to delete DOM audio %s: %s",
                    video.source_dom_audio_path,
                    str(exc),
                )

        if video.supabase_storage_path:
            try:
                await storage_service.delete_file(video.supabase_storage_path)
                logger.info("[VIDEO_DELETE] ✓ Deleted video file: %s", video.supabase_storage_path)
            except Exception as exc:
                logger.warning("[VIDEO_DELETE] Failed to delete video file: %s", str(exc))

        try:
            # Isolate the demo-session delete so a failure here (FK violation,
            # pooler disconnect, etc.) rolls back only this savepoint instead of
            # poisoning the outer transaction and breaking the subsequent
            # `video_repo.delete_by_id` SELECT.
            async with db_session.begin_nested():
                demo_recording_sessions_deleted = await demo_recording_session_repo.delete_for_organization_video(
                    vid_uuid
                )
            if demo_recording_sessions_deleted > 0:
                logger.info(
                    "[VIDEO_DELETE] ✓ Deleted %d linked demo recording session(s)",
                    demo_recording_sessions_deleted,
                )
        except Exception as exc:
            logger.warning(
                "[VIDEO_DELETE] Failed to delete linked demo recording sessions for video %s: %s",
                video_id,
                str(exc),
            )

        await video_repo.delete_by_id(vid_uuid)
        await db_session.commit()

        logger.info("[VIDEO_DELETE] ✓ Deleted video record: %s", video_id)

        try:
            from voice_pipeline.services.sales_agent_service import (
                sync_sales_agent_prompt_snapshot_for_org_id,
            )

            asyncio.create_task(
                sync_sales_agent_prompt_snapshot_for_org_id(
                    video.organization_id,
                    runtime_sections_only=True,
                )
            )
        except Exception as sync_error:
            logger.warning(
                "[PROMPT_SYNC] Video deletion sync failed: %s",
                describe_exception(sync_error),
                exc_info=True,
            )

        return {
            "message": "Video deleted successfully",
            "video_id": video_id,
            "thumbnails_deleted": thumbnails_deleted,
            "clips_deleted": clips_deleted,
            "dom_segments_deleted": dom_segments_deleted,
            "dom_recordings_deleted": dom_recordings_deleted,
            "dom_audio_deleted": dom_audio_deleted,
            "demo_recording_sessions_deleted": demo_recording_sessions_deleted,
        }
