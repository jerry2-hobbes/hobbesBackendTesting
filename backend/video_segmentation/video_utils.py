"""
Shared helpers for the video segmentation package.

Functions copied from ``voice_pipeline.content_variants`` and
``voice_pipeline.videos_router_support`` so that segmentation code
does not need to import from voice_pipeline (which would transitively
pull in pipecat / onnxruntime).
"""

from __future__ import annotations

import re
from typing import Any, Optional

from sqlalchemy import update as sa_update

from db.models.organization_video import OrganizationVideo
from db.models.video_segmentation import VideoSegmentation
from storage.service import storage_service

# ---------------------------------------------------------------------------
# Playlist-control lookups (from content_variants)
# ---------------------------------------------------------------------------

_PLAYLIST_POLICY_KEYS = (
    "playlist_policy",
    "mixing_policy",
    "mix_policy",
)

_PLAYLIST_GROUP_KEYS = (
    "playlist_group",
    "content_group",
    "mixing_group",
)


def normalize_playlist_policy(value: Any) -> Optional[str]:
    """Normalize free-form mixing policies to ``mixable`` or ``standalone``."""
    if value is None:
        return None

    if isinstance(value, bool):
        return "mixable" if value else "standalone"

    text = str(value).strip().lower()
    if not text:
        return None

    if text in {"mixable", "mixed", "shareable", "shared", "grouped", "allow_mixing"}:
        return "mixable"
    if text in {"standalone", "isolated", "single", "locked", "no_mixing"}:
        return "standalone"
    return None


def normalize_playlist_group(value: Any) -> Optional[str]:
    """Normalize an explicit playlist group label."""
    if value is None:
        return None

    if isinstance(value, dict):
        for key in _PLAYLIST_GROUP_KEYS:
            normalized = normalize_playlist_group(value.get(key))
            if normalized:
                return normalized
        return None

    text = str(value).strip()
    if not text:
        return None

    return re.sub(r"[\s_]+", "-", text.lower())


def resolve_segment_playlist_policy(
    segment: dict[str, Any] | Any,
    *,
    video: Any = None,
) -> Optional[str]:
    """Resolve the explicit playlist policy from segment or parent video metadata."""
    if isinstance(segment, dict):
        for key in _PLAYLIST_POLICY_KEYS:
            normalized = normalize_playlist_policy(segment.get(key))
            if normalized:
                return normalized
        custom_metadata = segment.get("custom_metadata") or {}
        video_metadata = segment.get("video_metadata") or {}
    else:
        custom_metadata = getattr(segment, "custom_metadata", {}) or {}
        if video is None:
            video = getattr(segment, "organization_video", None)
        video_metadata = getattr(video, "video_metadata", {}) or {}

    for source in (custom_metadata, video_metadata):
        if not isinstance(source, dict):
            continue
        for key in _PLAYLIST_POLICY_KEYS:
            normalized = normalize_playlist_policy(source.get(key))
            if normalized:
                return normalized

    return None


def resolve_segment_playlist_group(
    segment: dict[str, Any] | Any,
    *,
    video: Any = None,
) -> Optional[str]:
    """Resolve the explicit playlist group from segment or parent video metadata."""
    if isinstance(segment, dict):
        for key in _PLAYLIST_GROUP_KEYS:
            if key in segment:
                normalized = normalize_playlist_group(segment.get(key))
                if normalized:
                    return normalized
        custom_metadata = segment.get("custom_metadata") or {}
        video_metadata = segment.get("video_metadata") or {}
    else:
        custom_metadata = getattr(segment, "custom_metadata", {}) or {}
        if video is None:
            video = getattr(segment, "organization_video", None)
        video_metadata = getattr(video, "video_metadata", {}) or {}

    if isinstance(custom_metadata, dict):
        for key in _PLAYLIST_GROUP_KEYS:
            if key in custom_metadata:
                return normalize_playlist_group(custom_metadata.get(key))

    if isinstance(video_metadata, dict):
        for key in _PLAYLIST_GROUP_KEYS:
            normalized = normalize_playlist_group(video_metadata.get(key))
            if normalized:
                return normalized

    return None


def build_segment_playlist_metadata(video_metadata: dict[str, Any] | None) -> dict[str, Any]:
    """Copy explicit playlist controls from video metadata into segment metadata."""
    metadata = dict(video_metadata or {})
    segment_metadata: dict[str, Any] = {}

    playlist_policy = resolve_segment_playlist_policy({"video_metadata": metadata})
    if playlist_policy:
        segment_metadata["playlist_policy"] = playlist_policy

    playlist_group = resolve_segment_playlist_group({"video_metadata": metadata})
    if playlist_group:
        segment_metadata["playlist_group"] = playlist_group

    return segment_metadata


def apply_video_playlist_metadata(
    existing_segment_metadata: dict[str, Any] | None,
    video_metadata: dict[str, Any] | None,
) -> dict[str, Any]:
    """
    Merge video-level playlist controls into existing segment metadata.

    Keeps unrelated metadata like DOM recording info intact while ensuring the
    explicit playlist keys match the video configuration.
    """
    merged = dict(existing_segment_metadata or {})

    for key in ("playlist_policy", "playlist_group", "experience_variant"):
        merged.pop(key, None)

    merged.update(build_segment_playlist_metadata(video_metadata))
    return merged


# ---------------------------------------------------------------------------
# DB helpers (from videos_router_support)
# ---------------------------------------------------------------------------

UNSET = object()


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
