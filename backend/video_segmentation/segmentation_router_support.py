"""Shared helpers for the segmentation router."""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any, Mapping, Optional
from uuid import UUID

from common.error_utils import describe_exception
from storage.service import storage_service


def trigger_prompt_snapshot_sync(logger: logging.Logger, organization_id: UUID) -> None:
    """Fire-and-forget org prompt snapshot refresh after segment catalog mutations."""
    try:
        from voice_pipeline.services.sales_agent_service import sync_sales_agent_prompt_snapshot_for_org_id

        asyncio.create_task(
            sync_sales_agent_prompt_snapshot_for_org_id(
                organization_id,
                runtime_sections_only=True,
            )
        )
    except Exception as sync_error:
        logger.warning(
            "[PROMPT_SYNC] Failed to schedule org snapshot sync: %s",
            describe_exception(sync_error),
            exc_info=True,
        )


async def get_signed_thumbnail_url(
    logger: logging.Logger,
    storage_path: Optional[str],
) -> Optional[str]:
    """Build a short-lived signed URL for a stored thumbnail."""
    if not storage_path:
        return None

    try:
        signed = await storage_service.get_download_url(storage_path, expires_in=3600)
        return signed.url
    except Exception as exc:
        logger.warning("Failed to sign thumbnail URL for %s: %s", storage_path, exc)
        return None


async def get_signed_thumbnail_urls(
    logger: logging.Logger,
    storage_paths: list[str | None],
) -> dict[str, str]:
    """Build short-lived signed URLs for stored thumbnails in batches."""
    paths = list(dict.fromkeys(path for path in storage_paths if path))
    if not paths:
        return {}

    try:
        return await storage_service.get_download_urls(paths, expires_in=3600)
    except Exception as exc:
        logger.warning(
            "Failed to batch sign %d thumbnail URLs, falling back to one-by-one signing: %s",
            len(paths),
            exc,
        )

    signed_urls: dict[str, str] = {}
    results = await asyncio.gather(
        *(get_signed_thumbnail_url(logger, path) for path in paths),
        return_exceptions=True,
    )
    for path, result in zip(paths, results):
        if isinstance(result, Exception) or not result:
            continue
        signed_urls[path] = result
    return signed_urls


def get_video_url(video: Any) -> Optional[str]:
    """Get public URL for video from Supabase storage."""
    if not video or not video.supabase_storage_path:
        return None

    supabase_url = os.getenv("SUPABASE_URL", "").rstrip("/")
    if not supabase_url:
        return None

    bucket = video.supabase_bucket_name or "hobbes-storage"
    return f"{supabase_url}/storage/v1/object/public/{bucket}/{video.supabase_storage_path}"


async def build_segment_payload(
    logger: logging.Logger,
    segment: Any,
    *,
    include_segmentation_id: bool = False,
    include_custom_metadata: bool = False,
    thumbnail_url_by_path: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Serialize a DB segment into the API response shape."""
    thumbnail_storage_path = segment.thumbnail_storage_path
    thumbnail_url = None
    if thumbnail_storage_path:
        thumbnail_url = (
            thumbnail_url_by_path.get(thumbnail_storage_path)
            if thumbnail_url_by_path is not None
            else await get_signed_thumbnail_url(logger, thumbnail_storage_path)
        )
    else:
        thumbnail_url = segment.thumbnail_url

    payload = {
        "id": str(segment.id),
        "segment_type": segment.segment_type,
        "start_time": segment.start_time_seconds,
        "end_time": segment.end_time_seconds,
        "duration": segment.end_time_seconds - segment.start_time_seconds,
        "segment_order": segment.segment_order,
        "has_clip_asset": bool(segment.clip_storage_path),
        "thumbnail_url": thumbnail_url,
        "thumbnail_storage_path": thumbnail_storage_path,
        "label": segment.label,
        "description": segment.description,
        "tags": segment.tags or [],
        "ai_context": segment.ai_context,
        "content_type": segment.content_type,
        "overview_position": segment.overview_position,
        "visual_description": segment.visual_description,
        "speech_transcript": segment.speech_transcript,
    }

    if include_segmentation_id:
        payload["segmentation_id"] = (
            str(segment.video_segmentation_id) if segment.video_segmentation_id else None
        )
    if include_custom_metadata:
        payload["custom_metadata"] = segment.custom_metadata or {}

    return payload


def build_segment_metadata_response(segment: Any) -> dict[str, Any]:
    """Serialize segment metadata fields into the metadata response shape."""
    return {
        "id": str(segment.id),
        "segment_id": str(segment.id),
        "segment_type": segment.segment_type,
        "label": segment.label,
        "description": segment.description,
        "tags": segment.tags or [],
        "custom_metadata": segment.custom_metadata or {},
        "ai_context": segment.ai_context,
        "content_type": segment.content_type,
        "overview_position": segment.overview_position,
        "created_at": segment.created_at.isoformat() if segment.created_at else "",
        "updated_at": segment.updated_at.isoformat() if segment.updated_at else "",
    }


def build_segmentation_summary(segmentation: Any, segment_count: int) -> dict[str, Any]:
    """Serialize a segmentation list row."""
    return {
        "segmentation_id": str(segmentation.id),
        "video_id": str(segmentation.organization_video_id),
        "name": segmentation.name,
        "segmentation_type": segmentation.segmentation_type,
        "status": segmentation.status,
        "segment_count": segment_count,
        "created_at": segmentation.created_at.isoformat() if segmentation.created_at else None,
    }


__all__ = [
    "build_segment_metadata_response",
    "build_segment_payload",
    "build_segmentation_summary",
    "get_signed_thumbnail_url",
    "get_signed_thumbnail_urls",
    "get_video_url",
    "trigger_prompt_snapshot_sync",
]
