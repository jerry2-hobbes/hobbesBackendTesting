"""
API router for video segmentation operations.

Handles custom segmentation creation, segment metadata management,
and retrieval of enriched segment data.

NOTE: This router uses local PostgreSQL storage (no CloudGlue dependency).
All segments are stored in the video_segments and video_segmentations tables.
"""

from __future__ import annotations

import logging
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException

from auth.dependencies import ensure_user_org_access, get_current_user
from auth.schemas import UserResponse
from common.error_utils import describe_exception
from db.postgres.postgres_session import get_postgres_session
from db.repositories.organization_video_repository import OrganizationVideoRepository
from db.repositories.video_segment_repository import VideoSegmentRepository
from db.repositories.video_segmentation_repository import VideoSegmentationRepository
from storage.service import storage_service
from video_segmentation.segmentation_router_jobs import (
    background_generate_video_clips as run_background_generate_video_clips,
    background_manual_segment as run_background_manual_segment,
)
from video_segmentation.segmentation_router_models import (
    AddSegmentMetadataRequest,
    ApplyPromptReviewRequest,
    ApplyPromptReviewResponse,
    AllSegmentsResponse,
    AutoSegmentRequest,
    AutoSegmentResponse,
    BatchSegmentCatalogUpdateRequest,
    BulkDeleteSegmentsResponse,
    BulkSegmentCatalogUpdateRequest,
    BulkSegmentCatalogUpdateResponse,
    BulkUpdateMetadataRequest,
    BulkUpdateMetadataResponse,
    CreateSegmentationRequest,
    CreateSegmentationResponse,
    DeleteMetadataResponse,
    DeleteSegmentResponse,
    GenerateClipsRequest,
    GenerateClipsResponse,
    GenerateMetadataRequest,
    GenerateMetadataResponse,
    OrganizationSegmentCatalogItem,
    OrganizationSegmentsResponse,
    PromptReviewCandidateResponse,
    PromptReviewListResponse,
    PromptReviewMatchResponse,
    RefreshPromptReviewRequest,
    SegmentMetadataResponse,
    SegmentationListResponse,
    SegmentationResponse,
)
from video_segmentation.segmentation_router_support import (
    build_segment_metadata_response,
    build_segment_payload,
    build_segmentation_summary,
    get_signed_thumbnail_url,
    get_signed_thumbnail_urls,
    get_video_url,
    trigger_prompt_snapshot_sync,
)
from voice_pipeline.content_variants import (
    normalize_playlist_group,
    resolve_segment_playlist_group,
    resolve_segment_playlist_policy,
)
from voice_pipeline.services.search.local_video_search_service import _apply_segment_refs
from voice_pipeline.services.prompt_review_service import (
    PROMPT_REVIEW_ACTION_NEW,
    PROMPT_REVIEW_DECISION_REPLACE_MATCHED,
    PROMPT_REVIEW_STATUS_APPROVED,
    PROMPT_REVIEW_STATUS_IGNORED,
    PROMPT_REVIEW_STATUS_LIBRARY_ONLY,
    PROMPT_REVIEW_STATUS_PENDING,
    PromptReviewRecommendationService,
    build_review_decision,
    get_prompt_review,
    is_prompt_approved_for_catalog,
    merge_prompt_review,
)
from voice_pipeline.videos_router_support import get_signed_video_url
from video_segmentation.services.gemini_segment_suggestion_service import GeminiSegmentSuggestionService
from video_segmentation.services.interviewer_context_service import (
    build_metadata_context,
    build_segmentation_context,
    fetch_interviewer_context,
    merge_instructions,
)
from video_segmentation.services.local_segmentation_service import LocalSegmentationService
from video_segmentation.services.segment_clip_service import SegmentClipService
from video_segmentation.services.thumbnail_service import ThumbnailService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/videos", tags=["segmentation"])


def _trigger_prompt_snapshot_sync(organization_id: UUID) -> None:
    trigger_prompt_snapshot_sync(logger, organization_id)


async def _get_signed_thumbnail_url(storage_path: str | None) -> str | None:
    return await get_signed_thumbnail_url(logger, storage_path)


async def _get_signed_thumbnail_urls(storage_paths: list[str | None]) -> dict[str, str]:
    return await get_signed_thumbnail_urls(logger, storage_paths)


def _get_video_url(video) -> str | None:
    return get_video_url(video)


def _build_prompt_review_candidate(
    segment_payload: dict,
    *,
    review_payload: dict,
    matched_segment_payload: dict | None,
    playlist_group: str | None = None,
) -> PromptReviewCandidateResponse:
    return PromptReviewCandidateResponse(
        segment_id=segment_payload["id"],
        segmentation_id=segment_payload.get("segmentation_id"),
        segment_type=segment_payload.get("segment_type"),
        start_time=segment_payload["start_time"],
        end_time=segment_payload["end_time"],
        duration=segment_payload["duration"],
        label=segment_payload.get("label"),
        description=segment_payload.get("description"),
        tags=segment_payload.get("tags", []),
        thumbnail_url=segment_payload.get("thumbnail_url"),
        speech_transcript=segment_payload.get("speech_transcript"),
        recommended_action=review_payload.get("recommended_action"),
        reason=review_payload.get("reason"),
        confidence=review_payload.get("confidence"),
        review_status=review_payload.get("status"),
        review_decision=review_payload.get("review_decision"),
        matched_segment=PromptReviewMatchResponse(**matched_segment_payload) if matched_segment_payload else None,
        custom_metadata=segment_payload.get("custom_metadata", {}),
        playlist_group=playlist_group,
    )


def _get_catalog_status(custom_metadata: dict | None) -> str:
    review_payload = get_prompt_review(custom_metadata)
    status = review_payload.get("status")
    if status == PROMPT_REVIEW_STATUS_LIBRARY_ONLY:
        return "library_only"
    if status == PROMPT_REVIEW_STATUS_IGNORED:
        return "ignored"
    if status == PROMPT_REVIEW_STATUS_PENDING:
        return "pending"
    return "active"


def _get_segment_summary(segment) -> str | None:
    for value in (
        segment.description,
        segment.ai_context,
        segment.visual_description,
        segment.speech_transcript,
        segment.scene_text,
    ):
        if value and str(value).strip():
            return str(value).strip()
    return None


def _get_public_storage_url(storage_path: str | None, bucket_name: str | None) -> str | None:
    if not storage_path:
        return None
    return storage_service.build_public_url(
        storage_path,
        bucket_name=bucket_name or "hobbes-storage",
    )


async def _build_org_segment_catalog_item(
    segment,
    *,
    signed_dom_url_cache: dict[str, str | None],
    signed_audio_url_cache: dict[str, str | None],
    thumbnail_url_by_path: dict[str, str] | None = None,
) -> dict:
    video = segment.organization_video
    custom_metadata = segment.custom_metadata or {}
    dom_recording = custom_metadata.get("dom_recording") if isinstance(custom_metadata, dict) else None
    dom_recording = dom_recording if isinstance(dom_recording, dict) else {}

    video_url = _get_video_url(video)
    media_url = _get_public_storage_url(
        segment.clip_storage_path,
        getattr(video, "supabase_bucket_name", None),
    ) or video_url

    dom_recording_url = dom_recording.get("storage_url")
    if not dom_recording_url and video.source_dom_recording_path:
        cache_key = str(video.source_dom_recording_path)
        if cache_key not in signed_dom_url_cache:
            signed_dom_url_cache[cache_key] = await get_signed_video_url(
                logger,
                video.source_dom_recording_path,
            )
        dom_recording_url = signed_dom_url_cache[cache_key]
    dom_recording_url = dom_recording_url or video.source_dom_recording_url

    dom_audio_url = None
    if video.source_dom_audio_path:
        cache_key = str(video.source_dom_audio_path)
        if cache_key not in signed_audio_url_cache:
            signed_audio_url_cache[cache_key] = await get_signed_video_url(
                logger,
                video.source_dom_audio_path,
            )
        dom_audio_url = signed_audio_url_cache[cache_key]

    playback_type = "unknown"
    if dom_recording_url:
        playback_type = "dom_recording"
    elif media_url:
        playback_type = "video"

    start_time = float(segment.start_time_seconds or 0)
    end_time = float(segment.end_time_seconds or 0)
    if segment.clip_storage_path or dom_recording_url:
        playback_start_time = float(dom_recording.get("start_offset") or 0)
        playback_end_time = max(end_time - start_time, 0)
    else:
        playback_start_time = start_time
        playback_end_time = end_time

    review_payload = get_prompt_review(custom_metadata)
    return {
        "segment_id": str(segment.id),
        "video_id": str(video.id),
        "video_title": video.title,
        "video_filename": video.original_filename,
        "video_status": video.status,
        "catalog_status": _get_catalog_status(custom_metadata),
        "is_active": is_prompt_approved_for_catalog(custom_metadata),
        "segment_type": segment.segment_type,
        "start_time": start_time,
        "end_time": end_time,
        "duration": max(end_time - start_time, 0),
        "has_clip_asset": bool(segment.clip_storage_path),
        "playback_start_time": playback_start_time,
        "playback_end_time": playback_end_time,
        "playback_type": playback_type,
        "media_url": media_url,
        "video_url": video_url,
        "dom_recording_url": dom_recording_url,
        "dom_audio_url": dom_audio_url,
        "thumbnail_url": (
            thumbnail_url_by_path.get(segment.thumbnail_storage_path)
            if segment.thumbnail_storage_path and thumbnail_url_by_path is not None
            else await _get_signed_thumbnail_url(segment.thumbnail_storage_path)
        ),
        "label": segment.label,
        "description": segment.description,
        "summary": _get_segment_summary(segment),
        "tags": segment.tags or [],
        "ai_context": segment.ai_context,
        "visual_description": segment.visual_description,
        "speech_transcript": segment.speech_transcript,
        "scene_text": segment.scene_text,
        "content_type": segment.content_type,
        "overview_position": segment.overview_position,
        "playlist_group": resolve_segment_playlist_group(segment),
        "playlist_policy": resolve_segment_playlist_policy(segment),
        "review_status": review_payload.get("status"),
        "review_decision": review_payload.get("review_decision"),
        "recommended_action": review_payload.get("recommended_action"),
        "reason": review_payload.get("reason"),
        "confidence": review_payload.get("confidence"),
        "custom_metadata": custom_metadata,
    }


async def _build_org_segment_match_payload(segment, thumbnail_url_by_path: dict[str, str] | None = None) -> dict | None:
    if not segment:
        return None
    video = segment.organization_video
    return {
        "segment_id": str(segment.id),
        "label": segment.label,
        "description": _get_segment_summary(segment) or segment.description,
        "status": _get_catalog_status(segment.custom_metadata),
        "start_time": float(segment.start_time_seconds or 0),
        "end_time": float(segment.end_time_seconds or 0),
        "duration": max(float(segment.end_time_seconds or 0) - float(segment.start_time_seconds or 0), 0),
        "thumbnail_url": (
            thumbnail_url_by_path.get(segment.thumbnail_storage_path)
            if segment.thumbnail_storage_path and thumbnail_url_by_path is not None
            else await _get_signed_thumbnail_url(segment.thumbnail_storage_path)
        ),
        "video_id": str(video.id) if video else None,
        "video_title": getattr(video, "title", None) if video else None,
    }


async def _background_manual_segment(
    video_id: UUID,
    organization_id: UUID,
    segmentation_id: UUID,
    segments_data: list[dict],
    auto_generate_metadata: bool,
    metadata_instructions: str | None = None,
) -> None:
    from services.storage_service import SupabaseStorageService

    await run_background_manual_segment(
        video_id=video_id,
        organization_id=organization_id,
        segmentation_id=segmentation_id,
        segments_data=segments_data,
        auto_generate_metadata=auto_generate_metadata,
        metadata_instructions=metadata_instructions,
        logger=logger,
        get_postgres_session_factory=get_postgres_session,
        organization_video_repository_cls=OrganizationVideoRepository,
        video_segmentation_repository_cls=VideoSegmentationRepository,
        video_segment_repository_cls=VideoSegmentRepository,
        local_segmentation_service_cls=LocalSegmentationService,
        thumbnail_service_cls=ThumbnailService,
        segment_clip_service_factory=SegmentClipService,
        storage_service_factory=SupabaseStorageService,
        describe_exception_func=describe_exception,
    )


async def _background_generate_video_clips(
    video_id: UUID,
    overwrite: bool = False,
) -> None:
    await run_background_generate_video_clips(
        video_id=video_id,
        overwrite=overwrite,
        logger=logger,
        get_postgres_session_factory=get_postgres_session,
        organization_video_repository_cls=OrganizationVideoRepository,
        video_segment_repository_cls=VideoSegmentRepository,
        local_segmentation_service_cls=LocalSegmentationService,
        segment_clip_service_factory=SegmentClipService,
    )


@router.post("/{video_id}/segmentations", response_model=CreateSegmentationResponse)
async def create_custom_segmentation(
    video_id: UUID,
    request: CreateSegmentationRequest,
    background_tasks: BackgroundTasks,
    current_user: UserResponse = Depends(get_current_user),
):
    """Create a custom segmentation and finish processing in the background."""
    try:
        ensure_user_org_access(current_user, request.organization_id)
        org_uuid = UUID(request.organization_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid organization_id format")

    try:
        request.validate_segments()
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    try:
        async with get_postgres_session() as session:
            video_repo = OrganizationVideoRepository(session)
            segmentation_repo = VideoSegmentationRepository(session)

            video = await video_repo.get_by_id(video_id)
            if not video:
                raise HTTPException(status_code=404, detail="Video not found")
            if video.organization_id != org_uuid:
                raise HTTPException(status_code=403, detail="Video doesn't belong to organization")
            if video.status not in ("ready", "pending_segmentation", "segmenting"):
                raise HTTPException(
                    status_code=422,
                    detail=f"Video is not ready for segmentation (status: {video.status})",
                )

            segmentation = await segmentation_repo.create_segmentation(
                organization_video_id=video_id,
                name=f"Custom ({len(request.segments)} segments) - processing...",
                segmentation_type="manual",
                status="processing",
            )
            await session.commit()

            segments_data = [
                {
                    "start_time": segment.start_time,
                    "end_time": segment.end_time,
                    "label": segment.label,
                }
                for segment in request.segments
            ]

            # Enrich metadata instructions with interviewer training data
            effective_metadata_instructions = request.metadata_instructions
            if request.auto_generate_metadata:
                interviewer_data = await fetch_interviewer_context(session, org_uuid)
                if interviewer_data:
                    effective_metadata_instructions = merge_instructions(
                        build_metadata_context(interviewer_data),
                        request.metadata_instructions,
                    )
                    logger.info(
                        "[MANUAL_SEG] Enriched metadata instructions with interviewer training data (interviewer=%s)",
                        interviewer_data.get("interviewer_id"),
                    )

            background_tasks.add_task(
                _background_manual_segment,
                video_id=video_id,
                organization_id=org_uuid,
                segmentation_id=segmentation.id,
                segments_data=segments_data,
                auto_generate_metadata=request.auto_generate_metadata,
                metadata_instructions=effective_metadata_instructions,
            )

            logger.info(
                "[MANUAL_SEG] Scheduled background processing for segmentation %s (%d segments, metadata=%s)",
                segmentation.id,
                len(segments_data),
                request.auto_generate_metadata,
            )

            return CreateSegmentationResponse(
                id=str(segmentation.id),
                organization_video_id=str(video_id),
                name=segmentation.name,
                status="processing",
                segmentation_type="manual",
                total_segments=len(request.segments),
                segments=[],
            )
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Error creating custom segmentation: %s", str(exc), exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to create segmentation: {str(exc)}")


@router.get("/{video_id}/segmentations", response_model=SegmentationListResponse)
async def list_video_segmentations(
    video_id: UUID,
    organization_id: str,
    current_user: UserResponse = Depends(get_current_user),
):
    """List all segmentations for a video."""
    try:
        ensure_user_org_access(current_user, organization_id)
        org_uuid = UUID(organization_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid organization_id format")

    try:
        async with get_postgres_session() as session:
            video_repo = OrganizationVideoRepository(session)
            segmentation_repo = VideoSegmentationRepository(session)
            segment_repo = VideoSegmentRepository(session)

            video = await video_repo.get_by_id(video_id)
            if not video:
                raise HTTPException(status_code=404, detail="Video not found")
            if video.organization_id != org_uuid:
                raise HTTPException(status_code=403, detail="Video doesn't belong to organization")

            segmentations = await segmentation_repo.get_all_for_video(video_id)
            segmentation_list = []
            total_segments = 0

            for segmentation in segmentations:
                segments = await segment_repo.get_all_for_video(video_id, segmentation_id=segmentation.id)
                segment_count = len(segments)
                total_segments += segment_count
                segmentation_list.append(build_segmentation_summary(segmentation, segment_count))

            return SegmentationListResponse(
                video_id=str(video_id),
                segmentations=segmentation_list,
                total_segments=total_segments,
                segmentations_count=len(segmentation_list),
                segments=[],
            )
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Error listing segmentations: %s", str(exc), exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to list segmentations: {str(exc)}")


@router.post("/{video_id}/generate-clips", response_model=GenerateClipsResponse)
async def generate_video_clips(
    video_id: UUID,
    request: GenerateClipsRequest,
    background_tasks: BackgroundTasks,
    current_user: UserResponse = Depends(get_current_user),
):
    """Kick off per-segment MP4 clip generation for an already-uploaded video."""
    try:
        ensure_user_org_access(current_user, request.organization_id)
        org_uuid = UUID(request.organization_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid organization_id format")

    try:
        async with get_postgres_session() as session:
            video_repo = OrganizationVideoRepository(session)
            segment_repo = VideoSegmentRepository(session)

            video = await video_repo.get_by_id(video_id)
            if not video:
                raise HTTPException(status_code=404, detail="Video not found")
            if video.organization_id != org_uuid:
                raise HTTPException(status_code=403, detail="Video doesn't belong to organization")

            segments = await segment_repo.get_all_for_video(video_id)
            if not segments:
                return GenerateClipsResponse(
                    video_id=str(video_id),
                    total_segments=0,
                    clips_queued=0,
                    already_generated=0,
                    started=False,
                    message="No segments found for this video",
                )

            total_segments = len(segments)
            clips_queued = total_segments if request.overwrite else sum(
                1 for segment in segments if not segment.clip_storage_path
            )
            already_generated = total_segments - clips_queued

            if clips_queued == 0:
                return GenerateClipsResponse(
                    video_id=str(video_id),
                    total_segments=total_segments,
                    clips_queued=0,
                    already_generated=already_generated,
                    started=False,
                    message="All segment clips already exist for this video",
                )

            background_tasks.add_task(
                _background_generate_video_clips,
                video_id=video_id,
                overwrite=request.overwrite,
            )

            logger.info(
                "[GENERATE_CLIPS] Scheduled for video %s (%d queued, overwrite=%s)",
                video_id,
                clips_queued,
                request.overwrite,
            )

            return GenerateClipsResponse(
                video_id=str(video_id),
                total_segments=total_segments,
                clips_queued=clips_queued,
                already_generated=already_generated,
                started=True,
                message=f"Queued clip generation for {clips_queued} segment(s)",
            )
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Error scheduling clip generation: %s", str(exc), exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to schedule clip generation: {str(exc)}")


@router.get("/{video_id}/segments", response_model=AllSegmentsResponse)
async def get_all_video_segments(
    video_id: UUID,
    organization_id: str,
    current_user: UserResponse = Depends(get_current_user),
):
    """Get all segments for a video from local database."""
    try:
        ensure_user_org_access(current_user, organization_id)
        org_uuid = UUID(organization_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid organization_id format")

    try:
        async with get_postgres_session() as session:
            video_repo = OrganizationVideoRepository(session)
            segment_repo = VideoSegmentRepository(session)

            video = await video_repo.get_by_id(video_id)
            if not video:
                raise HTTPException(status_code=404, detail="Video not found")
            if video.organization_id != org_uuid:
                raise HTTPException(status_code=403, detail="Video doesn't belong to organization")

            segments = await segment_repo.get_all_for_video(video_id)
            thumbnail_url_by_path = await _get_signed_thumbnail_urls([
                segment.thumbnail_storage_path for segment in segments
            ])
            all_segments = [
                await build_segment_payload(
                    logger,
                    segment,
                    include_segmentation_id=True,
                    include_custom_metadata=True,
                    thumbnail_url_by_path=thumbnail_url_by_path,
                )
                for segment in segments
            ]
            all_segments.sort(key=lambda segment: segment.get("start_time", 0))

            segmentation_ids = {
                segment["segmentation_id"]
                for segment in all_segments
                if segment.get("segmentation_id")
            }

            logger.info(
                "Retrieved %d total segments from %d segmentations for video %s",
                len(all_segments),
                len(segmentation_ids),
                video_id,
            )

            return AllSegmentsResponse(
                video_id=str(video_id),
                total_segments=len(all_segments),
                segmentations_count=len(segmentation_ids),
                segments=all_segments,
            )
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Error getting all segments: %s", str(exc), exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to get segments: {str(exc)}")


@router.get(
    "/organization/{organization_id}/segments",
    response_model=OrganizationSegmentsResponse,
)
async def list_organization_segments(
    organization_id: str,
    current_user: UserResponse = Depends(get_current_user),
):
    """List every segment in the org Assets catalog with active/library state."""
    try:
        ensure_user_org_access(current_user, organization_id)
        org_uuid = UUID(organization_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid organization_id format")

    try:
        async with get_postgres_session() as session:
            segment_repo = VideoSegmentRepository(session)
            segments = await segment_repo.get_all_for_organization(org_uuid)
            thumbnail_url_by_path = await _get_signed_thumbnail_urls([
                segment.thumbnail_storage_path for segment in segments
            ])

            signed_dom_url_cache: dict[str, str | None] = {}
            signed_audio_url_cache: dict[str, str | None] = {}
            segment_rows = [
                await _build_org_segment_catalog_item(
                    segment,
                    signed_dom_url_cache=signed_dom_url_cache,
                    signed_audio_url_cache=signed_audio_url_cache,
                    thumbnail_url_by_path=thumbnail_url_by_path,
                )
                for segment in segments
            ]
            segments_by_id = {str(segment.id): segment for segment in segments}
            for row in segment_rows:
                review_payload = get_prompt_review(row.get("custom_metadata"))
                matched_segment_id = review_payload.get("matched_segment_id")
                if matched_segment_id:
                    row["matched_segment"] = await _build_org_segment_match_payload(
                        segments_by_id.get(str(matched_segment_id)),
                        thumbnail_url_by_path=thumbnail_url_by_path,
                    )

        _apply_segment_refs(segment_rows)
        segment_rows.sort(
            key=lambda row: (
                row.get("video_title") or row.get("video_filename") or "",
                row.get("start_time") or 0,
            )
        )

        active_count = sum(1 for row in segment_rows if row["catalog_status"] == "active")
        library_count = sum(1 for row in segment_rows if row["catalog_status"] == "library_only")
        pending_count = sum(1 for row in segment_rows if row["catalog_status"] == "pending")
        ignored_count = sum(1 for row in segment_rows if row["catalog_status"] == "ignored")
        available_groups = sorted(
            {
                row["playlist_group"]
                for row in segment_rows
                if row.get("playlist_group")
            }
        )

        return OrganizationSegmentsResponse(
            organization_id=organization_id,
            total_segments=len(segment_rows),
            active_count=active_count,
            library_count=library_count,
            pending_count=pending_count,
            ignored_count=ignored_count,
            available_groups=available_groups,
            segments=[OrganizationSegmentCatalogItem(**row) for row in segment_rows],
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Error listing organization segments: %s", str(exc), exc_info=True)
        raise HTTPException(
            status_code=500,
            detail=f"Failed to list organization segments: {str(exc)}",
        )


async def _apply_segment_catalog_updates(
    *,
    org_uuid: UUID,
    reviewer_id: str,
    updates: list[dict],
) -> BulkSegmentCatalogUpdateResponse:
    updated = 0
    failed = 0
    catalog_changed = False
    results: list[dict] = []
    segment_ids = [update["segment_id"] for update in updates]

    async with get_postgres_session() as session:
        segment_repo = VideoSegmentRepository(session)
        segments_by_id = await segment_repo.get_by_segment_ids(list(dict.fromkeys(segment_ids)))

        for update in updates:
            segment_id = update["segment_id"]
            action = update["action"]
            decision = "approve" if action == "activate" else action
            segment = segments_by_id.get(segment_id)
            try:
                if not segment:
                    raise ValueError("Segment not found")
                if segment.organization_video.organization_id != org_uuid:
                    raise ValueError("Segment does not belong to organization")

                current_metadata = segment.custom_metadata or {}
                updated_metadata = dict(current_metadata)
                if action != "update_group":
                    current_review = get_prompt_review(current_metadata)
                    if not current_review:
                        current_review = {
                            "status": PROMPT_REVIEW_STATUS_PENDING,
                            "recommended_action": PROMPT_REVIEW_ACTION_NEW,
                        }

                    updated_review = build_review_decision(
                        current_review,
                        decision=decision,
                        reviewer_id=reviewer_id,
                    )
                    if action == "activate":
                        updated_review["status"] = PROMPT_REVIEW_STATUS_APPROVED

                    updated_metadata = merge_prompt_review(current_metadata, updated_review)

                group_was_changed = False
                if "target_playlist_group" in update:
                    normalized_group = normalize_playlist_group(update.get("target_playlist_group"))
                    if normalized_group:
                        updated_metadata["playlist_group"] = normalized_group
                    else:
                        updated_metadata["playlist_group"] = None
                    group_was_changed = resolve_segment_playlist_group(segment) != normalize_playlist_group(
                        update.get("target_playlist_group")
                    )

                if is_prompt_approved_for_catalog(current_metadata) != is_prompt_approved_for_catalog(
                    updated_metadata
                ):
                    catalog_changed = True
                elif group_was_changed and is_prompt_approved_for_catalog(updated_metadata):
                    catalog_changed = True

                await segment_repo.update_segment(
                    segment.id,
                    commit=False,
                    custom_metadata=updated_metadata,
                )
                segment.custom_metadata = updated_metadata

                if action == "replace_matched":
                    current_review = get_prompt_review(current_metadata)
                    matched_segment_id = current_review.get("matched_segment_id")
                    if matched_segment_id:
                        matched_segment = segments_by_id.get(
                            str(matched_segment_id)
                        ) or await segment_repo.get_segment_with_video(
                            UUID(str(matched_segment_id))
                        )
                        if matched_segment and matched_segment.organization_video.organization_id == org_uuid:
                            matched_review = build_review_decision(
                                get_prompt_review(matched_segment.custom_metadata),
                                decision="library_only",
                                reviewer_id=reviewer_id,
                            )
                            matched_review["replaced_by_segment_id"] = str(segment.id)
                            matched_metadata = merge_prompt_review(
                                matched_segment.custom_metadata,
                                matched_review,
                            )
                            if is_prompt_approved_for_catalog(
                                matched_segment.custom_metadata
                            ) != is_prompt_approved_for_catalog(matched_metadata):
                                catalog_changed = True
                            await segment_repo.update_segment(
                                matched_segment.id,
                                commit=False,
                                custom_metadata=matched_metadata,
                            )
                updated += 1
                results.append({
                    "segment_id": segment_id,
                    "success": True,
                    "action": action,
                })
            except Exception as item_exc:
                failed += 1
                results.append({
                    "segment_id": segment_id,
                    "success": False,
                    "action": action,
                    "error": str(item_exc),
                })

        await session.commit()

    if catalog_changed:
        _trigger_prompt_snapshot_sync(org_uuid)

    return BulkSegmentCatalogUpdateResponse(
        updated=updated,
        failed=failed,
        catalog_changed=catalog_changed,
        results=results,
    )


@router.patch(
    "/organization/{organization_id}/segments/catalog",
    response_model=BulkSegmentCatalogUpdateResponse,
)
async def update_organization_segment_catalog(
    organization_id: str,
    request: BulkSegmentCatalogUpdateRequest,
    current_user: UserResponse = Depends(get_current_user),
):
    """Bulk add/remove segments from the prompt-facing active catalog."""
    if request.organization_id != organization_id:
        raise HTTPException(status_code=400, detail="organization_id mismatch")

    try:
        ensure_user_org_access(current_user, organization_id)
        org_uuid = UUID(organization_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid organization_id format")

    try:
        return await _apply_segment_catalog_updates(
            org_uuid=org_uuid,
            reviewer_id=str(current_user.id),
            updates=[
                {"segment_id": segment_id, "action": request.action}
                for segment_id in request.segment_ids
            ],
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Error updating organization segment catalog: %s", str(exc), exc_info=True)
        raise HTTPException(
            status_code=500,
            detail=f"Failed to update organization segment catalog: {str(exc)}",
        )


@router.patch(
    "/organization/{organization_id}/segments/catalog/batch",
    response_model=BulkSegmentCatalogUpdateResponse,
)
async def update_organization_segment_catalog_batch(
    organization_id: str,
    request: BatchSegmentCatalogUpdateRequest,
    current_user: UserResponse = Depends(get_current_user),
):
    """Apply mixed add/remove segment catalog updates in one prompt snapshot sync."""
    if request.organization_id != organization_id:
        raise HTTPException(status_code=400, detail="organization_id mismatch")

    try:
        ensure_user_org_access(current_user, organization_id)
        org_uuid = UUID(organization_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid organization_id format")

    try:
        return await _apply_segment_catalog_updates(
            org_uuid=org_uuid,
            reviewer_id=str(current_user.id),
            updates=[
                {
                    "segment_id": update.segment_id,
                    "action": update.action,
                    **(
                        {"target_playlist_group": update.target_playlist_group}
                        if "target_playlist_group" in update.model_fields_set
                        else {}
                    ),
                }
                for update in request.updates
            ],
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Error batch updating organization segment catalog: %s", str(exc), exc_info=True)
        raise HTTPException(
            status_code=500,
            detail=f"Failed to batch update organization segment catalog: {str(exc)}",
        )


@router.get("/{video_id}/prompt-review", response_model=PromptReviewListResponse)
async def get_video_prompt_review_candidates(
    video_id: UUID,
    organization_id: str,
    current_user: UserResponse = Depends(get_current_user),
):
    """Get prompt-review candidates for a video."""
    try:
        ensure_user_org_access(current_user, organization_id)
        org_uuid = UUID(organization_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid organization_id format")

    try:
        async with get_postgres_session() as session:
            video_repo = OrganizationVideoRepository(session)
            segment_repo = VideoSegmentRepository(session)

            video = await video_repo.get_by_id(video_id)
            if not video:
                raise HTTPException(status_code=404, detail="Video not found")
            if video.organization_id != org_uuid:
                raise HTTPException(status_code=403, detail="Video doesn't belong to organization")

            segments = await segment_repo.get_all_for_video(video_id)
            review_candidates = []

            matched_ids = {
                str(review.get("matched_segment_id"))
                for review in (
                    get_prompt_review(segment.custom_metadata)
                    for segment in segments
                )
                if review and review.get("matched_segment_id")
            }
            matched_segments_by_id = await segment_repo.get_by_segment_ids(list(matched_ids))

            for segment in segments:
                review_payload = get_prompt_review(segment.custom_metadata)
                if not review_payload:
                    # Segments whose pipeline never reached the PromptReview
                    # step (e.g. segmentation was marked failed and later
                    # manually set to success) still need to appear in the
                    # review dialog.  Synthesize a default "pending" payload
                    # so the reviewer can act on them.
                    review_payload = {
                        "status": PROMPT_REVIEW_STATUS_PENDING,
                        "recommended_action": PROMPT_REVIEW_ACTION_NEW,
                        "reason": "Prompt review was not generated during segmentation. Treating as new candidate.",
                    }

                matched_segment_payload = None
                matched_segment_id = review_payload.get("matched_segment_id")
                if matched_segment_id:
                    matched_segment = matched_segments_by_id.get(str(matched_segment_id))
                    if matched_segment:
                        matched_review = get_prompt_review(matched_segment.custom_metadata) or {}
                        matched_thumbnail_url = await _get_signed_thumbnail_url(
                            matched_segment.thumbnail_storage_path
                        )
                        matched_video = getattr(matched_segment, "organization_video", None)
                        matched_video_title = None
                        matched_video_id = None
                        if matched_video:
                            matched_video_id = str(matched_video.id)
                            matched_video_title = (
                                matched_video.title
                                or matched_video.original_filename
                            )
                        matched_segment_payload = {
                            "segment_id": str(matched_segment.id),
                            "label": matched_segment.label,
                            "description": matched_segment.description,
                            "status": matched_review.get("status"),
                            "start_time": matched_segment.start_time_seconds,
                            "end_time": matched_segment.end_time_seconds,
                            "duration": matched_segment.duration_seconds,
                            "thumbnail_url": matched_thumbnail_url,
                            "video_id": matched_video_id,
                            "video_title": matched_video_title,
                        }

                segment_payload = await build_segment_payload(
                    logger,
                    segment,
                    include_segmentation_id=True,
                    include_custom_metadata=True,
                )
                review_candidates.append(
                    _build_prompt_review_candidate(
                        segment_payload,
                        review_payload=review_payload,
                        matched_segment_payload=matched_segment_payload,
                        playlist_group=resolve_segment_playlist_group(segment),
                    )
                )

            review_candidates.sort(key=lambda candidate: candidate.start_time)
            pending_count = sum(
                1 for candidate in review_candidates
                if candidate.review_status == PROMPT_REVIEW_STATUS_PENDING
            )

            # Collect distinct playlist groups from all org segments so the
            # frontend can show the group selector even for recordings that
            # were created without a group.
            all_org_segments = await segment_repo.get_all_for_organization(org_uuid)
            org_groups: set[str] = set()
            for org_seg in all_org_segments:
                group = resolve_segment_playlist_group(org_seg)
                if group:
                    org_groups.add(group)

            return PromptReviewListResponse(
                video_id=str(video_id),
                total_candidates=len(review_candidates),
                pending_candidates=pending_count,
                candidates=review_candidates,
                available_groups=sorted(org_groups),
            )
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Error getting prompt review candidates: %s", str(exc), exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to get prompt review candidates: {str(exc)}")


@router.post("/{video_id}/prompt-review/refresh", response_model=PromptReviewListResponse)
async def refresh_prompt_review_recommendations(
    video_id: UUID,
    request: RefreshPromptReviewRequest,
    current_user: UserResponse = Depends(get_current_user),
):
    """Re-run prompt review recommendations with reviewer-assigned group overrides.

    Compares the video's pending segments against the organisation's *existing
    catalog* (all approved segments across all videos), scoped by the
    reviewer-assigned playlist groups.  When a group override is provided for a
    segment, only catalog segments in the same group are used for similarity
    matching; segments without an override are compared against the full catalog.

    The group overrides are ephemeral — they are NOT persisted until the
    reviewer submits the final apply-review request.
    """
    try:
        ensure_user_org_access(current_user, request.organization_id)
        org_uuid = UUID(request.organization_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid organization_id format")

    try:
        async with get_postgres_session() as session:
            video_repo = OrganizationVideoRepository(session)
            segment_repo = VideoSegmentRepository(session)

            video = await video_repo.get_by_id(video_id)
            if not video:
                raise HTTPException(status_code=404, detail="Video not found")
            if video.organization_id != org_uuid:
                raise HTTPException(status_code=403, detail="Video doesn't belong to organization")

            segments = await segment_repo.get_all_for_video(video_id)

            # Only refresh segments that are still pending (including
            # those that never had prompt_review metadata generated).
            pending_segments = [
                seg for seg in segments
                if (
                    not get_prompt_review(seg.custom_metadata)
                    or (get_prompt_review(seg.custom_metadata) or {}).get("status") == PROMPT_REVIEW_STATUS_PENDING
                )
            ]

            if pending_segments:
                all_org_segments = await segment_repo.get_all_for_organization(org_uuid)

                # Apply ephemeral group overrides so the recommendation service
                # scopes its comparisons correctly.
                override_map = request.group_overrides
                original_metadata: dict[str, dict] = {}
                for seg in pending_segments:
                    seg_id = str(seg.id)
                    if seg_id in override_map:
                        original_metadata[seg_id] = dict(seg.custom_metadata or {})
                        merged = dict(seg.custom_metadata or {})
                        merged["playlist_group"] = normalize_playlist_group(override_map[seg_id])
                        # Mutate in-place so _coerce_segment picks it up.
                        seg.custom_metadata = merged

                review_updates = await PromptReviewRecommendationService().build_review_updates(
                    new_segments=pending_segments,
                    existing_segments=all_org_segments,
                )

                # Persist the updated recommendations (but NOT the group
                # overrides — those are only applied on final submit).
                for seg in pending_segments:
                    seg_id = str(seg.id)
                    review_payload = review_updates.get(seg_id)
                    if not review_payload:
                        continue
                    # Restore original metadata before merging the review update.
                    base_metadata = original_metadata.get(seg_id, seg.custom_metadata)
                    await segment_repo.update_segment(
                        seg.id,
                        commit=False,
                        custom_metadata=merge_prompt_review(base_metadata, review_payload),
                    )
                await session.commit()

            # Re-read and return the full candidate list (same logic as GET).
            segments = await segment_repo.get_all_for_video(video_id)
            review_candidates = []

            matched_ids = {
                str(review.get("matched_segment_id"))
                for review in (get_prompt_review(seg.custom_metadata) for seg in segments)
                if review.get("matched_segment_id")
            }
            matched_segments_by_id = await segment_repo.get_by_segment_ids(list(matched_ids))

            for segment in segments:
                review_payload = get_prompt_review(segment.custom_metadata)
                if not review_payload:
                    review_payload = {
                        "status": PROMPT_REVIEW_STATUS_PENDING,
                        "recommended_action": PROMPT_REVIEW_ACTION_NEW,
                        "reason": "Prompt review was not generated during segmentation. Treating as new candidate.",
                    }

                matched_segment_payload = None
                matched_segment_id = review_payload.get("matched_segment_id")
                if matched_segment_id:
                    matched_segment = matched_segments_by_id.get(str(matched_segment_id))
                    if matched_segment:
                        matched_review = get_prompt_review(matched_segment.custom_metadata) or {}
                        matched_thumbnail_url = await _get_signed_thumbnail_url(
                            matched_segment.thumbnail_storage_path
                        )
                        matched_video = getattr(matched_segment, "organization_video", None)
                        matched_video_title = None
                        matched_video_id = None
                        if matched_video:
                            matched_video_id = str(matched_video.id)
                            matched_video_title = (
                                matched_video.title
                                or matched_video.original_filename
                            )
                        matched_segment_payload = {
                            "segment_id": str(matched_segment.id),
                            "label": matched_segment.label,
                            "description": matched_segment.description,
                            "status": matched_review.get("status"),
                            "start_time": matched_segment.start_time_seconds,
                            "end_time": matched_segment.end_time_seconds,
                            "duration": matched_segment.duration_seconds,
                            "thumbnail_url": matched_thumbnail_url,
                            "video_id": matched_video_id,
                            "video_title": matched_video_title,
                        }

                # Use the reviewer's group override for display if available.
                effective_group = request.group_overrides.get(
                    str(segment.id),
                    resolve_segment_playlist_group(segment),
                )
                if effective_group:
                    effective_group = normalize_playlist_group(effective_group)

                segment_payload = await build_segment_payload(
                    logger,
                    segment,
                    include_segmentation_id=True,
                    include_custom_metadata=True,
                )
                review_candidates.append(
                    _build_prompt_review_candidate(
                        segment_payload,
                        review_payload=review_payload,
                        matched_segment_payload=matched_segment_payload,
                        playlist_group=effective_group,
                    )
                )

            review_candidates.sort(key=lambda candidate: candidate.start_time)
            pending_count = sum(
                1 for candidate in review_candidates
                if candidate.review_status == PROMPT_REVIEW_STATUS_PENDING
            )

            all_org_segments_for_groups = await segment_repo.get_all_for_organization(org_uuid)
            org_groups: set[str] = set()
            for org_seg in all_org_segments_for_groups:
                group = resolve_segment_playlist_group(org_seg)
                if group:
                    org_groups.add(group)

            return PromptReviewListResponse(
                video_id=str(video_id),
                total_candidates=len(review_candidates),
                pending_candidates=pending_count,
                candidates=review_candidates,
                available_groups=sorted(org_groups),
            )
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Error refreshing prompt review: %s", str(exc), exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to refresh prompt review: {str(exc)}")


async def _background_refresh_pending_reviews(
    organization_id: UUID,
) -> None:
    """Re-run prompt review recommendations for all pending segments in an org.

    Called after a review decision changes the catalog so that remaining
    pending segments are compared against the updated catalog state.
    """
    try:
        async with get_postgres_session() as session:
            segment_repo = VideoSegmentRepository(session)
            all_segments = await segment_repo.get_all_for_organization(organization_id)

            pending_segments = [
                seg for seg in all_segments
                if (get_prompt_review(seg.custom_metadata) or {}).get("status") == PROMPT_REVIEW_STATUS_PENDING
            ]

            if not pending_segments:
                logger.info(
                    "[PROMPT_REVIEW_REFRESH] No pending segments to refresh for org %s",
                    organization_id,
                )
                return

            logger.info(
                "[PROMPT_REVIEW_REFRESH] Refreshing recommendations for %d pending segments in org %s",
                len(pending_segments),
                organization_id,
            )

            review_updates = await PromptReviewRecommendationService().build_review_updates(
                new_segments=pending_segments,
                existing_segments=all_segments,
            )

            refreshed_count = 0
            for seg in pending_segments:
                review_payload = review_updates.get(str(seg.id))
                if not review_payload:
                    continue

                # Re-read segment to avoid overwriting concurrent user decisions.
                # session.refresh() bypasses the identity-map cache and forces
                # a SELECT from the DB so we see changes made by concurrent
                # transactions (e.g. a user approving the segment).
                try:
                    await session.refresh(seg)
                except Exception:
                    # Segment may have been deleted concurrently.
                    continue
                fresh_review = get_prompt_review(seg.custom_metadata)
                if fresh_review.get("status") != PROMPT_REVIEW_STATUS_PENDING:
                    logger.info(
                        "[PROMPT_REVIEW_REFRESH] Skipping segment %s – status changed to %s",
                        seg.id,
                        fresh_review.get("status"),
                    )
                    continue

                await segment_repo.update_segment(
                    seg.id,
                    commit=False,
                    custom_metadata=merge_prompt_review(
                        seg.custom_metadata,
                        review_payload,
                    ),
                )
                refreshed_count += 1

            await session.commit()
            logger.info(
                "[PROMPT_REVIEW_REFRESH] Updated %d pending segments for org %s",
                refreshed_count,
                organization_id,
            )
    except Exception as exc:
        logger.error(
            "[PROMPT_REVIEW_REFRESH] Failed to refresh pending reviews for org %s: %s",
            organization_id,
            exc,
            exc_info=True,
        )


@router.post("/{video_id}/prompt-review", response_model=ApplyPromptReviewResponse)
async def apply_video_prompt_review(
    video_id: UUID,
    request: ApplyPromptReviewRequest,
    background_tasks: BackgroundTasks,
    current_user: UserResponse = Depends(get_current_user),
):
    """Apply review decisions for one or more video segments."""
    try:
        ensure_user_org_access(current_user, request.organization_id)
        org_uuid = UUID(request.organization_id)
        reviewer_id = str(current_user.id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid organization_id format")

    try:
        async with get_postgres_session() as session:
            video_repo = OrganizationVideoRepository(session)
            segment_repo = VideoSegmentRepository(session)

            video = await video_repo.get_by_id(video_id)
            if not video:
                raise HTTPException(status_code=404, detail="Video not found")
            if video.organization_id != org_uuid:
                raise HTTPException(status_code=403, detail="Video doesn't belong to organization")

            updated = 0
            failed = 0
            results = []
            catalog_changed = False

            for decision_input in request.decisions:
                try:
                    segment_uuid = UUID(decision_input.segment_id)
                    segment = await segment_repo.get_by_id(segment_uuid)
                    if not segment or segment.organization_video_id != video_id:
                        raise ValueError("Segment not found for this video")

                    current_review = get_prompt_review(segment.custom_metadata)
                    if not current_review:
                        # Segment was surfaced without prior prompt_review
                        # metadata (e.g. pipeline failed before Step 5).
                        # Initialise a minimal review payload so the
                        # decision can still be recorded.
                        if decision_input.decision == PROMPT_REVIEW_DECISION_REPLACE_MATCHED:
                            raise ValueError(
                                "Cannot apply 'replace_matched' decision: segment has no "
                                "prior prompt review with a matched candidate."
                            )
                        current_review = {
                            "status": PROMPT_REVIEW_STATUS_PENDING,
                            "recommended_action": PROMPT_REVIEW_ACTION_NEW,
                        }

                    updated_review = build_review_decision(
                        current_review,
                        decision=decision_input.decision,
                        reviewer_id=reviewer_id,
                    )
                    updated_custom_metadata = merge_prompt_review(
                        segment.custom_metadata,
                        updated_review,
                    )

                    # Persist reviewer-confirmed playlist group if provided.
                    if decision_input.target_playlist_group is not None:
                        normalized_group = normalize_playlist_group(decision_input.target_playlist_group)
                        if normalized_group:
                            updated_custom_metadata["playlist_group"] = normalized_group
                        else:
                            updated_custom_metadata.pop("playlist_group", None)

                    if is_prompt_approved_for_catalog(segment.custom_metadata) != is_prompt_approved_for_catalog(
                        updated_custom_metadata
                    ):
                        catalog_changed = True
                    await segment_repo.update_segment(
                        segment_uuid,
                        commit=False,
                        custom_metadata=updated_custom_metadata,
                    )

                    demoted_segment_id = None
                    if decision_input.decision == PROMPT_REVIEW_DECISION_REPLACE_MATCHED:
                        matched_segment_id = current_review.get("matched_segment_id")
                        if matched_segment_id:
                            matched_uuid = UUID(str(matched_segment_id))
                            matched_segment = await segment_repo.get_by_id(matched_uuid)
                            if matched_segment:
                                matched_review = build_review_decision(
                                    get_prompt_review(matched_segment.custom_metadata),
                                    decision="library_only",
                                    reviewer_id=reviewer_id,
                                )
                                matched_review["replaced_by_segment_id"] = str(segment.id)
                                matched_custom_metadata = merge_prompt_review(
                                    matched_segment.custom_metadata,
                                    matched_review,
                                )
                                if is_prompt_approved_for_catalog(
                                    matched_segment.custom_metadata
                                ) != is_prompt_approved_for_catalog(matched_custom_metadata):
                                    catalog_changed = True
                                await segment_repo.update_segment(
                                    matched_uuid,
                                    commit=False,
                                    custom_metadata=matched_custom_metadata,
                                )
                                demoted_segment_id = str(matched_segment.id)

                    results.append(
                        {
                            "segment_id": decision_input.segment_id,
                            "success": True,
                            "decision": decision_input.decision,
                            "demoted_segment_id": demoted_segment_id,
                        }
                    )
                    updated += 1
                except Exception as exc:
                    failed += 1
                    results.append(
                        {
                            "segment_id": decision_input.segment_id,
                            "success": False,
                            "decision": decision_input.decision,
                            "error": str(exc),
                        }
                    )

            await session.commit()
            if updated and catalog_changed:
                _trigger_prompt_snapshot_sync(org_uuid)
                background_tasks.add_task(
                    _background_refresh_pending_reviews,
                    organization_id=org_uuid,
                )

            return ApplyPromptReviewResponse(updated=updated, failed=failed, results=results)
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Error applying prompt review: %s", str(exc), exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to apply prompt review: {str(exc)}")


@router.post("/{video_id}/prompt-review/generate")
async def generate_prompt_review_metadata(
    video_id: UUID,
    organization_id: str,
    current_user: UserResponse = Depends(get_current_user),
):
    """Generate prompt-review metadata for segments that are missing it.

    This is an internal/admin endpoint used to backfill segments whose
    pipeline failed before Step 5 (PromptReview) ran.  Only segments
    that currently lack the ``prompt_review`` key in ``custom_metadata``
    will be updated.
    """
    try:
        ensure_user_org_access(current_user, organization_id)
        org_uuid = UUID(organization_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid organization_id format")

    try:
        async with get_postgres_session() as session:
            video_repo = OrganizationVideoRepository(session)
            segment_repo = VideoSegmentRepository(session)

            video = await video_repo.get_by_id(video_id)
            if not video:
                raise HTTPException(status_code=404, detail="Video not found")
            if video.organization_id != org_uuid:
                raise HTTPException(status_code=403, detail="Video doesn't belong to organization")

            segments = await segment_repo.get_all_for_video(video_id)
            missing_segments = [
                seg for seg in segments
                if not get_prompt_review(seg.custom_metadata)
            ]

            if not missing_segments:
                return {"updated": 0, "message": "All segments already have prompt review metadata."}

            existing_segments = await segment_repo.get_all_for_organization(org_uuid)
            review_updates = await PromptReviewRecommendationService().build_review_updates(
                new_segments=missing_segments,
                existing_segments=existing_segments,
            )

            updated = 0
            for segment in missing_segments:
                review_payload = review_updates.get(str(segment.id))
                if not review_payload:
                    continue
                await segment_repo.update_segment(
                    segment.id,
                    commit=False,
                    custom_metadata=merge_prompt_review(
                        segment.custom_metadata,
                        review_payload,
                    ),
                )
                updated += 1

            await session.commit()
            return {
                "updated": updated,
                "total_missing": len(missing_segments),
                "message": f"Generated prompt review metadata for {updated} segment(s).",
            }
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Error generating prompt review metadata: %s", str(exc), exc_info=True)
        raise HTTPException(
            status_code=500,
            detail=f"Failed to generate prompt review metadata: {str(exc)}",
        )


@router.get("/{video_id}/segmentations/{segmentation_id}", response_model=SegmentationResponse)
async def get_segmentation_with_metadata(
    video_id: UUID,
    segmentation_id: str,
    organization_id: str,
    current_user: UserResponse = Depends(get_current_user),
):
    """Get a specific segmentation with all of its segments."""
    try:
        ensure_user_org_access(current_user, organization_id)
        org_uuid = UUID(organization_id)
        seg_uuid = UUID(segmentation_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid organization_id or segmentation_id format")

    try:
        async with get_postgres_session() as session:
            video_repo = OrganizationVideoRepository(session)
            segmentation_repo = VideoSegmentationRepository(session)
            segment_repo = VideoSegmentRepository(session)

            video = await video_repo.get_by_id(video_id)
            if not video:
                raise HTTPException(status_code=404, detail="Video not found")
            if video.organization_id != org_uuid:
                raise HTTPException(status_code=403, detail="Video doesn't belong to organization")

            segmentation = await segmentation_repo.get_by_id(seg_uuid)
            if not segmentation:
                raise HTTPException(status_code=404, detail="Segmentation not found")
            if segmentation.organization_video_id != video_id:
                raise HTTPException(status_code=404, detail="Segmentation not found for this video")

            segments = await segment_repo.get_all_for_video(video_id, segmentation_id=seg_uuid)
            segment_list = [await build_segment_payload(logger, segment) for segment in segments]

            return SegmentationResponse(
                segmentation_id=str(segmentation.id),
                video_id=str(video_id),
                name=segmentation.name,
                segmentation_type=segmentation.segmentation_type,
                status=segmentation.status,
                total_segments=len(segment_list),
                segments=segment_list,
            )
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Error getting segmentation: %s", str(exc), exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to get segmentation: {str(exc)}")


@router.get(
    "/{video_id}/segments/{segment_id}/metadata",
    response_model=SegmentMetadataResponse,
)
async def get_segment_metadata(
    video_id: UUID,
    segment_id: str,
    organization_id: str,
    current_user: UserResponse = Depends(get_current_user),
):
    """Get metadata for a specific segment."""
    try:
        ensure_user_org_access(current_user, organization_id)
        org_uuid = UUID(organization_id)
        seg_uuid = UUID(segment_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid organization_id or segment_id format")

    try:
        async with get_postgres_session() as session:
            video_repo = OrganizationVideoRepository(session)
            segment_repo = VideoSegmentRepository(session)

            video = await video_repo.get_by_id(video_id)
            if not video:
                raise HTTPException(status_code=404, detail="Video not found")
            if video.organization_id != org_uuid:
                raise HTTPException(status_code=403, detail="Video doesn't belong to organization")

            segment = await segment_repo.get_by_id(seg_uuid)
            if not segment:
                raise HTTPException(status_code=404, detail="Segment not found")
            if segment.organization_video_id != video_id:
                raise HTTPException(status_code=404, detail="Segment not found for this video")

            return SegmentMetadataResponse(**build_segment_metadata_response(segment))
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Error getting segment metadata: %s", str(exc), exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to get metadata: {str(exc)}")


@router.put(
    "/{video_id}/segments/{segment_id}/metadata",
    response_model=SegmentMetadataResponse,
)
async def update_segment_metadata(
    video_id: UUID,
    segment_id: str,
    request: AddSegmentMetadataRequest,
    current_user: UserResponse = Depends(get_current_user),
):
    """Update metadata for a specific segment."""
    try:
        ensure_user_org_access(current_user, request.organization_id)
        org_uuid = UUID(request.organization_id)
        seg_uuid = UUID(segment_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid organization_id or segment_id format")

    try:
        async with get_postgres_session() as session:
            video_repo = OrganizationVideoRepository(session)
            segment_repo = VideoSegmentRepository(session)

            video = await video_repo.get_by_id(video_id)
            if not video:
                raise HTTPException(status_code=404, detail="Video not found")
            if video.organization_id != org_uuid:
                raise HTTPException(status_code=403, detail="Video doesn't belong to organization")

            segment = await segment_repo.get_by_id(seg_uuid)
            if not segment:
                raise HTTPException(status_code=404, detail="Segment not found")
            if segment.organization_video_id != video_id:
                raise HTTPException(status_code=404, detail="Segment not found for this video")

            updated_segment = await segment_repo.update_segment(
                segment_id=seg_uuid,
                label=request.label,
                description=request.description,
                tags=request.tags,
                custom_metadata=request.custom_metadata,
                ai_context=request.ai_context,
                content_type=request.content_type,
                overview_position=request.overview_position,
            )

            await session.commit()
            _trigger_prompt_snapshot_sync(org_uuid)

            return SegmentMetadataResponse(**build_segment_metadata_response(updated_segment))
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Error updating metadata: %s", str(exc), exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to update metadata: {str(exc)}")


@router.post(
    "/{video_id}/segmentations/{segmentation_id}/generate-metadata",
    response_model=GenerateMetadataResponse,
)
async def generate_segmentation_metadata(
    video_id: UUID,
    segmentation_id: str,
    request: GenerateMetadataRequest,
    current_user: UserResponse = Depends(get_current_user),
):
    """Auto-generate metadata for all segments in an existing segmentation."""
    try:
        ensure_user_org_access(current_user, request.organization_id)
        org_uuid = UUID(request.organization_id)
        seg_uuid = UUID(segmentation_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid organization_id or segmentation_id format")

    try:
        async with get_postgres_session() as session:
            video_repo = OrganizationVideoRepository(session)
            segmentation_repo = VideoSegmentationRepository(session)
            segment_repo = VideoSegmentRepository(session)

            video = await video_repo.get_by_id(video_id)
            if not video:
                raise HTTPException(status_code=404, detail="Video not found")
            if video.organization_id != org_uuid:
                raise HTTPException(status_code=403, detail="Video doesn't belong to organization")

            segmentation = await segmentation_repo.get_by_id(seg_uuid)
            if not segmentation:
                raise HTTPException(status_code=404, detail="Segmentation not found")
            if segmentation.organization_video_id != video_id:
                raise HTTPException(status_code=404, detail="Segmentation not found for this video")

            segments = await segment_repo.get_all_for_video(video_id, segmentation_id=seg_uuid)
            if not segments:
                return GenerateMetadataResponse(
                    segmentation_id=str(seg_uuid),
                    total_segments=0,
                    metadata_generated=0,
                    errors=["No segments found for this segmentation"],
                    segments=[],
                )

            # Enrich metadata instructions with interviewer training data
            interviewer_data = await fetch_interviewer_context(session, org_uuid)
            effective_metadata_instructions = merge_instructions(
                build_metadata_context(interviewer_data) if interviewer_data else "",
                request.metadata_instructions,
            )
            if interviewer_data:
                logger.info(
                    "[GENERATE_METADATA] Enriched with interviewer training data (interviewer=%s)",
                    interviewer_data.get("interviewer_id"),
                )

            local_service = LocalSegmentationService(session=session)
            await local_service._generate_metadata_for_segments(
                video,
                segments,
                metadata_instructions=effective_metadata_instructions,
            )

            if not request.preview:
                await session.commit()
                _trigger_prompt_snapshot_sync(org_uuid)

            updated_segments = await segment_repo.get_all_for_video(video_id, segmentation_id=seg_uuid)
            segment_list = [
                {
                    "id": str(segment.id),
                    "start_time": segment.start_time_seconds,
                    "end_time": segment.end_time_seconds,
                    "label": segment.label,
                    "description": segment.description,
                    "tags": segment.tags or [],
                    "ai_context": segment.ai_context,
                    "content_type": segment.content_type,
                    "overview_position": segment.overview_position,
                }
                for segment in updated_segments
            ]

            return GenerateMetadataResponse(
                segmentation_id=str(seg_uuid),
                total_segments=len(updated_segments),
                metadata_generated=len(updated_segments),
                errors=[],
                segments=segment_list,
            )
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Error generating metadata: %s", str(exc), exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to generate metadata: {str(exc)}")


@router.delete(
    "/{video_id}/segments/{segment_id}/metadata",
    response_model=DeleteMetadataResponse,
)
async def clear_segment_metadata(
    video_id: UUID,
    segment_id: str,
    organization_id: str,
    current_user: UserResponse = Depends(get_current_user),
):
    """Clear all metadata fields for a segment."""
    try:
        ensure_user_org_access(current_user, organization_id)
        org_uuid = UUID(organization_id)
        seg_uuid = UUID(segment_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid organization_id or segment_id format")

    try:
        async with get_postgres_session() as session:
            video_repo = OrganizationVideoRepository(session)
            segment_repo = VideoSegmentRepository(session)

            video = await video_repo.get_by_id(video_id)
            if not video:
                raise HTTPException(status_code=404, detail="Video not found")
            if video.organization_id != org_uuid:
                raise HTTPException(status_code=403, detail="Video doesn't belong to organization")

            segment = await segment_repo.get_by_id(seg_uuid)
            if not segment:
                raise HTTPException(status_code=404, detail="Segment not found")
            if segment.organization_video_id != video_id:
                raise HTTPException(status_code=404, detail="Segment not found for this video")

            await segment_repo.update_segment(
                segment_id=seg_uuid,
                label=None,
                description=None,
                tags=None,
                custom_metadata=None,
                ai_context=None,
                content_type=None,
                overview_position=None,
            )
            await session.commit()
            _trigger_prompt_snapshot_sync(org_uuid)

            logger.info("Cleared metadata for segment %s", segment_id)
            return DeleteMetadataResponse(segment_id=segment_id, deleted=True)
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Error clearing metadata: %s", str(exc), exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to clear metadata: {str(exc)}")


@router.patch(
    "/{video_id}/segments/metadata",
    response_model=BulkUpdateMetadataResponse,
)
async def bulk_update_segment_metadata(
    video_id: UUID,
    request: BulkUpdateMetadataRequest,
    current_user: UserResponse = Depends(get_current_user),
):
    """Bulk update metadata for multiple segments."""
    try:
        ensure_user_org_access(current_user, request.organization_id)
        org_uuid = UUID(request.organization_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid organization_id format")

    try:
        async with get_postgres_session() as session:
            video_repo = OrganizationVideoRepository(session)
            segment_repo = VideoSegmentRepository(session)

            video = await video_repo.get_by_id(video_id)
            if not video:
                raise HTTPException(status_code=404, detail="Video not found")
            if video.organization_id != org_uuid:
                raise HTTPException(status_code=403, detail="Video doesn't belong to organization")

            results = []
            updated = 0
            failed = 0

            for segment_input in request.segments:
                try:
                    seg_uuid = UUID(segment_input.segment_id)
                    segment = await segment_repo.get_by_id(seg_uuid)
                    if not segment or segment.organization_video_id != video_id:
                        raise ValueError(f"Segment {segment_input.segment_id} not found for this video")

                    await segment_repo.update_segment(
                        segment_id=seg_uuid,
                        label=segment_input.label,
                        description=segment_input.description,
                        tags=segment_input.tags,
                        custom_metadata=segment_input.custom_metadata,
                        ai_context=segment_input.ai_context,
                        content_type=segment_input.content_type,
                        overview_position=segment_input.overview_position,
                    )
                    results.append({"segment_id": segment_input.segment_id, "success": True})
                    updated += 1
                except Exception as exc:
                    logger.error("Failed to update segment %s: %s", segment_input.segment_id, exc)
                    results.append(
                        {
                            "segment_id": segment_input.segment_id,
                            "success": False,
                            "error": str(exc),
                        }
                    )
                    failed += 1

            await session.commit()
            _trigger_prompt_snapshot_sync(org_uuid)

            logger.info("Bulk metadata update: %d updated, %d failed", updated, failed)
            return BulkUpdateMetadataResponse(updated=updated, failed=failed, results=results)
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Error in bulk metadata update: %s", str(exc), exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to bulk update metadata: {str(exc)}")


@router.delete(
    "/{video_id}/segmentations/{segmentation_id}/segments/{segment_id}",
    response_model=DeleteSegmentResponse,
)
async def delete_segment(
    video_id: UUID,
    segmentation_id: UUID,
    segment_id: UUID,
    organization_id: str,
    current_user: UserResponse = Depends(get_current_user),
):
    """Delete a single segment from a segmentation."""
    try:
        ensure_user_org_access(current_user, organization_id)
        org_uuid = UUID(organization_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid organization_id format")

    try:
        async with get_postgres_session() as session:
            video_repo = OrganizationVideoRepository(session)
            segmentation_repo = VideoSegmentationRepository(session)
            segment_repo = VideoSegmentRepository(session)

            video = await video_repo.get_by_id(video_id)
            if not video:
                raise HTTPException(status_code=404, detail="Video not found")
            if video.organization_id != org_uuid:
                raise HTTPException(status_code=403, detail="Video doesn't belong to organization")

            segmentation = await segmentation_repo.get_by_id(segmentation_id)
            if not segmentation:
                raise HTTPException(status_code=404, detail="Segmentation not found")
            if segmentation.organization_video_id != video_id:
                raise HTTPException(status_code=404, detail="Segmentation not found for this video")

            segment = await segment_repo.get_by_id(segment_id)
            if not segment:
                raise HTTPException(status_code=404, detail="Segment not found")
            if segment.video_segmentation_id != segmentation_id:
                raise HTTPException(status_code=404, detail="Segment not found in this segmentation")

            if segment.thumbnail_storage_path:
                try:
                    await storage_service.delete_file(segment.thumbnail_storage_path)
                    logger.info("[DELETE_SEGMENT] Deleted thumbnail %s", segment.thumbnail_storage_path)
                except Exception as exc:
                    logger.warning("[DELETE_SEGMENT] Failed to delete thumbnail: %s", exc)

            if segment.clip_storage_path:
                try:
                    await storage_service.delete_file(segment.clip_storage_path)
                    logger.info("[DELETE_SEGMENT] Deleted clip %s", segment.clip_storage_path)
                except Exception as exc:
                    logger.warning("[DELETE_SEGMENT] Failed to delete clip: %s", exc)

            dom_meta = (segment.custom_metadata or {}).get("dom_recording") if segment.custom_metadata else None
            dom_path = dom_meta.get("storage_path") if isinstance(dom_meta, dict) else None
            if dom_path:
                try:
                    await storage_service.delete_file(dom_path)
                    logger.info("[DELETE_SEGMENT] Deleted DOM slice %s", dom_path)
                except Exception as exc:
                    logger.warning("[DELETE_SEGMENT] Failed to delete DOM slice: %s", exc)

            deleted = await segment_repo.delete_segment(segment_id)
            if not deleted:
                raise HTTPException(status_code=500, detail="Failed to delete segment")

            logger.info(
                "[DELETE_SEGMENT] Deleted segment %s from segmentation %s for video %s",
                segment_id,
                segmentation_id,
                video_id,
            )
            _trigger_prompt_snapshot_sync(org_uuid)

            return DeleteSegmentResponse(
                segment_id=str(segment_id),
                deleted=True,
                message="Segment deleted successfully",
            )
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Error deleting segment: %s", str(exc), exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to delete segment: {str(exc)}")


@router.delete(
    "/{video_id}/segmentations/{segmentation_id}/segments",
    response_model=BulkDeleteSegmentsResponse,
)
async def bulk_delete_segments(
    video_id: UUID,
    segmentation_id: UUID,
    organization_id: str,
    current_user: UserResponse = Depends(get_current_user),
):
    """Delete all segments from a segmentation (keeps the video and segmentation record).

    Cleans up storage assets (thumbnails, clips, DOM slices) for each segment
    and triggers a prompt-snapshot sync so the catalog no longer references
    the deleted segments.
    """
    try:
        ensure_user_org_access(current_user, organization_id)
        org_uuid = UUID(organization_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid organization_id format")

    try:
        async with get_postgres_session() as session:
            video_repo = OrganizationVideoRepository(session)
            segmentation_repo = VideoSegmentationRepository(session)
            segment_repo = VideoSegmentRepository(session)

            video = await video_repo.get_by_id(video_id)
            if not video:
                raise HTTPException(status_code=404, detail="Video not found")
            if video.organization_id != org_uuid:
                raise HTTPException(status_code=403, detail="Video doesn't belong to organization")

            segmentation = await segmentation_repo.get_by_id(segmentation_id)
            if not segmentation:
                raise HTTPException(status_code=404, detail="Segmentation not found")
            if segmentation.organization_video_id != video_id:
                raise HTTPException(status_code=404, detail="Segmentation not found for this video")

            # Fetch all segments so we can collect storage paths before deletion.
            segments = await segment_repo.get_all_for_video(video_id)
            segments_in_segmentation = [
                s for s in segments if s.video_segmentation_id == segmentation_id
            ]

            # Collect storage paths to clean up *after* the DB delete succeeds.
            storage_paths: list[str] = []
            for segment in segments_in_segmentation:
                if segment.thumbnail_storage_path:
                    storage_paths.append(segment.thumbnail_storage_path)
                if segment.clip_storage_path:
                    storage_paths.append(segment.clip_storage_path)
                dom_meta = (segment.custom_metadata or {}).get("dom_recording") if segment.custom_metadata else None
                dom_path = dom_meta.get("storage_path") if isinstance(dom_meta, dict) else None
                if dom_path:
                    storage_paths.append(dom_path)

            # Delete DB records first so a failure here doesn't orphan storage files.
            deleted_count = await segment_repo.delete_all_for_segmentation(segmentation_id)

            # Clean up storage assets (best-effort; failures are logged but don't block).
            for path in storage_paths:
                try:
                    await storage_service.delete_file(path)
                except Exception as exc:
                    logger.warning("[BULK_DELETE] Failed to delete storage asset %s: %s", path, exc)

            logger.info(
                "[BULK_DELETE] Deleted %d segments from segmentation %s for video %s",
                deleted_count,
                segmentation_id,
                video_id,
            )
            _trigger_prompt_snapshot_sync(org_uuid)

            return BulkDeleteSegmentsResponse(
                video_id=str(video_id),
                segmentation_id=str(segmentation_id),
                deleted_count=deleted_count,
                message=f"Deleted {deleted_count} segment(s) successfully",
            )
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Error bulk-deleting segments: %s", str(exc), exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to bulk-delete segments: {str(exc)}")


@router.post("/{video_id}/auto-segment", response_model=AutoSegmentResponse)
async def auto_segment_video(
    video_id: UUID,
    request: AutoSegmentRequest,
    current_user: UserResponse = Depends(get_current_user),
):
    """Automatically segment a video using Gemini."""
    logger.info(
        "[AUTO_SEGMENT] Starting auto-segmentation for video %s (org=%s)",
        video_id,
        request.organization_id,
    )

    try:
        ensure_user_org_access(current_user, request.organization_id)
        org_uuid = UUID(request.organization_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid organization_id format")

    try:
        async with get_postgres_session() as session:
            video_repo = OrganizationVideoRepository(session)
            video = await video_repo.get_by_id(video_id)

            if not video:
                raise HTTPException(status_code=404, detail=f"Video {video_id} not found")
            if video.organization_id != org_uuid:
                raise HTTPException(status_code=403, detail="Video does not belong to this organization")
            if video.status not in ("ready", "pending_segmentation"):
                raise HTTPException(
                    status_code=422,
                    detail=f"Video is not ready for segmentation (status: {video.status})",
                )

            video_url = _get_video_url(video)
            if not video_url:
                raise HTTPException(
                    status_code=422,
                    detail="Could not get video URL. Ensure video is uploaded to storage.",
                )

            # Fetch interviewer training data for richer segmentation context
            interviewer_data = await fetch_interviewer_context(session, org_uuid)
            segmentation_context = (
                build_segmentation_context(interviewer_data) if interviewer_data else ""
            )
            effective_custom_instructions = merge_instructions(
                segmentation_context, request.metadata_instructions,
            )
            effective_metadata_instructions = merge_instructions(
                build_metadata_context(interviewer_data) if interviewer_data else "",
                request.metadata_instructions,
            )
            if interviewer_data:
                logger.info(
                    "[AUTO_SEGMENT] Enriched with interviewer training data (interviewer=%s)",
                    interviewer_data.get("interviewer_id"),
                )

            logger.info("[AUTO_SEGMENT] Video URL: %s", video_url)
            logger.info("[AUTO_SEGMENT] Calling Gemini to suggest segments...")

            suggestion_service = GeminiSegmentSuggestionService()
            suggestion_result = await suggestion_service.suggest_segments(
                video_url=video_url,
                min_segment_duration=request.min_segment_duration,
                max_segment_duration=request.max_segment_duration,
                custom_instructions=effective_custom_instructions,
            )

            suggested_segments = suggestion_result.get("segments", [])
            video_duration = suggestion_result.get("video_duration", 0)
            analysis_summary = suggestion_result.get("analysis_summary", "")

            logger.info(
                "[AUTO_SEGMENT] Gemini suggested %d segments (duration: %.1fs)",
                len(suggested_segments),
                video_duration,
            )

            if not suggested_segments:
                raise HTTPException(status_code=500, detail="Gemini did not return any segments")

            segments_for_creation = [
                {
                    "start_time": segment["start_time"],
                    "end_time": segment["end_time"],
                    "label": segment.get("label"),
                    "description": segment.get("description"),
                    "tags": segment.get("key_topics", []),
                    "content_type": "auto-detected",
                    "speech_transcript": segment.get("speech_transcript", ""),
                }
                for segment in suggested_segments
            ]

            logger.info("[AUTO_SEGMENT] Creating segmentation in database...")
            from services.storage_service import SupabaseStorageService

            thumbnail_service = (
                ThumbnailService(storage_service=SupabaseStorageService())
                if request.generate_thumbnails
                else None
            )
            local_service = LocalSegmentationService(
                session=session,
                thumbnail_service=thumbnail_service,
                clip_service=SegmentClipService() if request.generate_clips else None,
            )

            result = await local_service.create_segmentation(
                video_id=video_id,
                organization_id=org_uuid,
                segments=segments_for_creation,
                name=f"Auto-generated ({len(segments_for_creation)} segments)",
                auto_generate_metadata=request.auto_generate_metadata,
                generate_thumbnails=request.generate_thumbnails,
                generate_clips=request.generate_clips,
                metadata_instructions=effective_metadata_instructions,
            )

            await session.commit()
            _trigger_prompt_snapshot_sync(org_uuid)

            logger.info(
                "[AUTO_SEGMENT] Successfully created segmentation %s with %d segments",
                result["id"],
                result["total_segments"],
            )

            return AutoSegmentResponse(
                segmentation_id=result["id"],
                video_id=str(video_id),
                status=result["status"],
                total_segments=result["total_segments"],
                video_duration=video_duration,
                analysis_summary=analysis_summary,
                segments=result["segments"],
            )
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("[AUTO_SEGMENT] Error: %s", str(exc), exc_info=True)
        raise HTTPException(status_code=500, detail=f"Auto-segmentation failed: {str(exc)}")
