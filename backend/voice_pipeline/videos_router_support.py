"""Shared helpers for the videos router."""

from __future__ import annotations

import logging
from typing import Optional
from uuid import UUID

from fastapi import HTTPException, UploadFile
from sqlalchemy import update as sa_update

from common.error_utils import describe_exception
from db.models.organization_video import OrganizationVideo
from db.models.video_segmentation import VideoSegmentation
from storage.service import storage_service
from voice_pipeline.content_variants import (
    normalize_playlist_group,
    normalize_playlist_policy,
)
from voice_pipeline.videos_router_models import VideoStatusResponse

UNSET = object()


def merge_video_playlist_controls(
    video_metadata: Optional[dict],
    *,
    playlist_policy: object = UNSET,
    playlist_group: object = UNSET,
) -> dict:
    """Persist upload-time playlist controls into video metadata."""
    metadata = dict(video_metadata or {})

    if playlist_policy is not UNSET:
        normalized_policy = normalize_playlist_policy(playlist_policy)
        if not normalized_policy:
            raise HTTPException(
                status_code=400,
                detail="playlist_policy must be 'mixable' or 'standalone'",
            )
        metadata["playlist_policy"] = normalized_policy

    if playlist_group is not UNSET:
        if playlist_group is None or not str(playlist_group).strip():
            metadata.pop("playlist_group", None)
            metadata.pop("experience_variant", None)
        else:
            normalized_group = normalize_playlist_group(playlist_group)
            if not normalized_group:
                raise HTTPException(
                    status_code=400,
                    detail="playlist_group must be a non-empty string when provided",
                )
            metadata["playlist_group"] = normalized_group
            metadata.pop("experience_variant", None)

    return metadata


def extract_video_playlist_controls(video_metadata: Optional[dict]) -> tuple[Optional[str], Optional[str]]:
    """Extract normalized playlist control fields from video metadata."""
    metadata = dict(video_metadata or {})
    return (
        normalize_playlist_policy(metadata.get("playlist_policy")),
        normalize_playlist_group(metadata.get("playlist_group")),
    )


def merge_video_segmentation_sources(
    video_metadata: Optional[dict],
    *,
    source_action_timeline_path: object = UNSET,
) -> dict:
    """Persist segmentation-source metadata into video metadata."""
    metadata = dict(video_metadata or {})

    if source_action_timeline_path is not UNSET:
        if source_action_timeline_path is None or not str(source_action_timeline_path).strip():
            metadata.pop("source_action_timeline_path", None)
        else:
            metadata["source_action_timeline_path"] = str(source_action_timeline_path).strip()

    return metadata


async def refresh_video_prompt_snapshot(logger: logging.Logger, organization_id: UUID) -> None:
    """Best-effort refresh of the org prompt snapshot after video metadata changes."""
    try:
        from voice_pipeline.services.sales_agent_service import sync_sales_agent_prompt_snapshot_for_org_id

        synced = await sync_sales_agent_prompt_snapshot_for_org_id(
            organization_id,
            runtime_sections_only=True,
        )
        if synced:
            logger.info("[PROMPT_SYNC] Refreshed org prompt snapshot after video playlist control update")
        else:
            logger.warning(
                "[PROMPT_SYNC] Video playlist control sync returned false for org %s",
                organization_id,
            )
    except Exception as sync_error:
        logger.warning(
            "[PROMPT_SYNC] Video playlist control sync failed: %s",
            describe_exception(sync_error),
            exc_info=True,
        )


async def get_signed_video_url(logger: logging.Logger, storage_path: Optional[str]) -> Optional[str]:
    """Build a short-lived signed URL for a stored video or related asset."""
    if not storage_path:
        return None

    try:
        signed = await storage_service.get_download_url(storage_path, expires_in=3600)
        return signed.url
    except Exception as exc:
        logger.warning("Failed to sign video URL for %s: %s", storage_path, exc)
        return None


async def update_video_status(
    session,
    video_id,
    status: str,
    *,
    error_message: object = UNSET,
) -> None:
    """Update a video status row with optional error details."""
    values = {"status": status}
    if error_message is not UNSET:
        values["error_message"] = error_message

    await session.execute(
        sa_update(OrganizationVideo)
        .where(OrganizationVideo.id == video_id)
        .values(**values)
    )


async def update_segmentation_status(
    session,
    segmentation_id,
    status: str,
    *,
    error_message: object = UNSET,
    name: object = UNSET,
) -> None:
    """Update a segmentation status row with optional error details."""
    values = {"status": status}
    if error_message is not UNSET:
        values["error_message"] = error_message
    if name is not UNSET:
        values["name"] = name

    await session.execute(
        sa_update(VideoSegmentation)
        .where(VideoSegmentation.id == segmentation_id)
        .values(**values)
    )


def get_video_url_for_processing(video) -> Optional[str]:
    """Get the public URL used by downstream processing services."""
    if not video or not video.supabase_storage_path:
        return None

    bucket = video.supabase_bucket_name or "hobbes-storage"
    return storage_service.build_public_url(video.supabase_storage_path, bucket_name=bucket)


def validate_video_file(file: UploadFile) -> None:
    """Validate uploaded video file metadata."""
    if not file.filename:
        raise HTTPException(status_code=400, detail="No file provided")

    allowed_types = ["video/mp4", "video/quicktime", "video/x-msvideo", "video/webm"]
    if file.content_type not in allowed_types:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid file type: {file.content_type}. Allowed types: {allowed_types}",
        )


async def build_video_status_response(logger: logging.Logger, video) -> VideoStatusResponse:
    """Serialize an organization video row into the API response shape."""
    playlist_policy, playlist_group = extract_video_playlist_controls(video.video_metadata)
    storage_url = await get_signed_video_url(logger, video.supabase_storage_path)
    source_dom_recording_url = await get_signed_video_url(logger, video.source_dom_recording_path)
    source_dom_audio_url = await get_signed_video_url(logger, video.source_dom_audio_path)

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


__all__ = [
    "UNSET",
    "build_video_status_response",
    "extract_video_playlist_controls",
    "get_signed_video_url",
    "get_video_url_for_processing",
    "merge_video_segmentation_sources",
    "merge_video_playlist_controls",
    "refresh_video_prompt_snapshot",
    "update_segmentation_status",
    "update_video_status",
    "validate_video_file",
]
