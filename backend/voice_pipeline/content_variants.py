"""
Helpers for explicit playlist controls on demo content.

Playlist isolation is driven only by upload-time metadata:
- playlist_policy: whether a video is mixable or standalone
- playlist_group: which lane a mixable video belongs to
"""

from __future__ import annotations

import re
from typing import Any, Optional

from voice_pipeline.core.models import PhoneCallSession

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
    """Normalize free-form mixing policies to `mixable` or `standalone`."""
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


def humanize_playlist_group(group: Any) -> str:
    """Return a user-facing label for a playlist group."""
    normalized = normalize_playlist_group(group)
    if not normalized:
        return "General"
    return normalized.replace("-", " ").title()


def set_session_playlist_group(session: PhoneCallSession, group: Any) -> Optional[str]:
    """Persist a normalized playlist group on session metadata."""
    normalized = normalize_playlist_group(group)
    if normalized:
        session.metadata["playlist_group"] = normalized
    else:
        session.metadata.pop("playlist_group", None)
    session.metadata.pop("experience_variant", None)
    return normalized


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
