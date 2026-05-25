"""
Local Video Search Service.

Searches organization's video segments using PostgreSQL full-text search.
"""

from __future__ import annotations

import logging
import os
from collections import Counter
from typing import Any, Dict, List, Optional
from uuid import UUID

from db.postgres.postgres_session import get_postgres_session, get_postgres_read_session
from db.repositories.video_segment_repository import VideoSegmentRepository
from db.repositories.organization_video_repository import OrganizationVideoRepository
from voice_pipeline.content_variants import (
    humanize_playlist_group,
    resolve_segment_playlist_group,
    resolve_segment_playlist_policy,
)
from voice_pipeline.services.prompt_review_service import is_prompt_approved_for_catalog
from storage.service import storage_service
from video_segmentation.segmentation_router_support import (
    get_signed_thumbnail_url,
    get_signed_thumbnail_urls,
)

logger = logging.getLogger(__name__)


async def _resolve_thumbnail_url(segment: Any) -> Optional[str]:
    """Return a fresh signed thumbnail URL when durable storage exists."""
    storage_path = getattr(segment, "thumbnail_storage_path", None)
    if storage_path:
        return await get_signed_thumbnail_url(logger, storage_path)
    return getattr(segment, "thumbnail_url", None)


def _format_timestamp(seconds: float) -> str:
    """
    Format seconds into MM:SS timestamp for agent readability.

    Args:
        seconds: Time in seconds

    Returns:
        Formatted string like "1:30" or "12:05"
    """
    if seconds is None:
        return "0:00"
    minutes = int(seconds // 60)
    secs = int(seconds % 60)
    return f"{minutes}:{secs:02d}"


def _build_segment_ref_map(segment_ids: List[str]) -> Dict[str, str]:
    """Build short stable refs for segment IDs, extending prefixes only if needed."""
    valid_ids: list[tuple[str, str]] = []
    fallback_refs: Dict[str, str] = {}

    for segment_id in segment_ids:
        try:
            valid_ids.append((segment_id, UUID(str(segment_id)).hex.lower()))
        except ValueError:
            fallback_refs[str(segment_id)] = str(segment_id)

    if not valid_ids:
        return fallback_refs

    prefix_length = 8
    while prefix_length < 32:
        counts = Counter(segment_hex[:prefix_length] for _, segment_hex in valid_ids)
        if all(counts[segment_hex[:prefix_length]] == 1 for _, segment_hex in valid_ids):
            break
        prefix_length += 1

    ref_map = {
        segment_id: f"seg-{segment_hex[:prefix_length]}"
        for segment_id, segment_hex in valid_ids
    }
    ref_map.update(fallback_refs)
    return ref_map


def _apply_segment_refs(segments: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Attach stable segment_ref values to catalog/search payloads."""
    ref_map = _build_segment_ref_map([
        str(seg.get("segment_id", ""))
        for seg in segments
        if seg.get("segment_id")
    ])

    for seg in segments:
        segment_id = seg.get("segment_id")
        if segment_id:
            seg["segment_ref"] = ref_map.get(str(segment_id), str(segment_id))

    return segments


class LocalVideoSearchService:
    """
    Search organization's video segments using local PostgreSQL.
    """

    def __init__(self):
        """Initialize the local video search service."""
        pass  # No external dependencies needed

    @staticmethod
    def build_segment_reference_map(segments: List[Dict[str, Any]]) -> Dict[str, str]:
        """Build a prompt-facing segment_ref -> segment_id map from a hydrated catalog."""
        ref_map: Dict[str, str] = {}
        for segment in segments:
            segment_id = str(segment.get("segment_id") or "").strip()
            segment_ref = str(segment.get("segment_ref") or "").strip()
            if segment_id and segment_ref:
                ref_map[segment_ref.lower()] = segment_id
        return ref_map

    async def search_organization_videos(
        self,
        organization_id: str | UUID,
        query: str,
        limit: int = 3
    ) -> List[Dict[str, Any]]:
        """
        Search videos for an organization.

        Args:
            organization_id: Organization UUID or string ID
            query: Natural language search query
            limit: Maximum number of segments to return

        Returns:
            List of segment results with timestamps, descriptions, and metadata
        """
        # Convert to UUID if needed
        if isinstance(organization_id, str):
            try:
                org_uuid = UUID(organization_id)
            except ValueError:
                logger.error(f"Invalid organization_id format: {organization_id}")
                return []
        else:
            org_uuid = organization_id

        logger.info(
            "[LOCAL_SEARCH] Searching segments for org %s: %s",
            org_uuid,
            query,
        )

        async with get_postgres_session() as db_session:
            segment_repo = VideoSegmentRepository(db_session)
            video_repo = OrganizationVideoRepository(db_session)

            try:
                # Try full-text search first
                segments = await segment_repo.search_segments(
                    organization_id=org_uuid,
                    query=query,
                    limit=limit,
                )
            except Exception as e:
                # Log with full traceback to help debug indexing issues
                logger.error(
                    "[LOCAL_SEARCH] Full-text search failed (possible index issue), falling back to ILIKE: %s",
                    e,
                    exc_info=True
                )
                segments = await segment_repo.search_segments_simple(
                    organization_id=org_uuid,
                    query=query,
                    limit=limit,
                )

            if not segments:
                logger.info("[LOCAL_SEARCH] No segments found for query: %s", query)
                return []

            # Build results with video info
            results = []
            video_cache = {}  # Cache video lookups

            for segment in segments:
                # Get video info (cached)
                video_id = segment.organization_video_id
                if video_id not in video_cache:
                    video = await video_repo.get_by_id(video_id)
                    video_cache[video_id] = video

                video = video_cache.get(video_id)
                playback_start_time, playback_end_time = self._get_segment_playback_window(segment)
                thumbnail_url = await _resolve_thumbnail_url(segment)

                result = {
                    "segment_id": str(segment.id),
                    "file_id": str(video_id),  # For compatibility with old format
                    "filename": video.original_filename if video else "Unknown video",
                    "title": video.title if video else "",
                    "start_time": segment.start_time_seconds,
                    "end_time": segment.end_time_seconds,
                    "start_time_formatted": _format_timestamp(segment.start_time_seconds),
                    "end_time_formatted": _format_timestamp(segment.end_time_seconds),
                    "relevance_score": 1.0,  # Placeholder - could compute from ts_rank
                    "visual_description": segment.visual_description or "",
                    "speech_transcript": segment.speech_transcript or "",
                    "scene_text": segment.scene_text or "",
                    "thumbnail_url": thumbnail_url or "",
                    "media_url": self._get_segment_media_url(segment, video) if video else "",
                    "playback_start_time": playback_start_time,
                    "playback_end_time": playback_end_time,
                    # Custom metadata fields
                    "custom_label": segment.label,
                    "custom_description": segment.description,
                    "custom_tags": segment.tags or [],
                    "ai_context": segment.ai_context,
                    "content_type": segment.content_type,
                    # Full custom_metadata for DOM recording support
                    "custom_metadata": segment.custom_metadata or {},
                    "video_metadata": video.video_metadata if video else {},
                }
                result["playlist_group"] = resolve_segment_playlist_group(result)
                result["playlist_policy"] = resolve_segment_playlist_policy(result)
                results.append(result)

        _apply_segment_refs(results)

        logger.info("[LOCAL_SEARCH] Found %d segments for query: %s", len(results), query)
        return results

    async def has_videos(self, organization_id: str | UUID) -> bool:
        """
        Check if an organization has any video segments.

        Args:
            organization_id: Organization UUID or string ID

        Returns:
            True if organization has segments, False otherwise
        """
        if isinstance(organization_id, str):
            try:
                org_uuid = UUID(organization_id)
            except ValueError:
                return False
        else:
            org_uuid = organization_id

        async with get_postgres_session() as db_session:
            segment_repo = VideoSegmentRepository(db_session)
            segments = await segment_repo.get_all_for_organization(org_uuid)
            return len(segments) > 0

    def format_segments_for_agent(self, segments: List[Dict[str, Any]]) -> str:
        """
        Format video segments into a readable context string for the agent.

        Args:
            segments: List of segment dictionaries

        Returns:
            Formatted string describing the video segments
        """
        if not segments:
            return "No relevant video segments found."

        lines = ["Found relevant video segments:\n"]
        for i, seg in enumerate(segments, 1):
            timestamp = seg.get("start_time_formatted", "0:00")

            lines.append(f"{i}. {seg.get('filename', 'Video')} at {timestamp}")

            # Include custom label if available
            if seg.get("custom_label"):
                lines.append(f"   Label: {seg['custom_label']}")

            # Include content type if available
            if seg.get("content_type"):
                lines.append(f"   Type: {seg['content_type']}")

            if seg.get("title"):
                lines.append(f"   Title: {seg['title']}")

            # Include custom description if available, otherwise use visual_description
            if seg.get("custom_description"):
                lines.append(f"   Description: {seg['custom_description'][:150]}...")
            elif seg.get("visual_description"):
                lines.append(f"   Shows: {seg['visual_description'][:150]}...")

            if seg.get("speech_transcript"):
                lines.append(f"   Says: {seg['speech_transcript'][:150]}...")

            # Include custom tags if available
            if seg.get("custom_tags"):
                lines.append(f"   Tags: {', '.join(seg['custom_tags'])}")

            # Include AI context if available
            if seg.get("ai_context"):
                lines.append(f"   AI Note: {seg['ai_context']}")

            lines.append("")  # blank line between segments

        return "\n".join(lines)

    async def get_segment_catalog_for_organization(
        self,
        organization_id: str | UUID
    ) -> List[Dict[str, Any]]:
        """
        Fetch all video segments for an organization with their metadata.

        This provides a complete catalog of available segments that can be
        injected into the agent's system prompt for better context awareness.

        Args:
            organization_id: Organization UUID or string ID

        Returns:
            List of all segments with their metadata
        """
        if isinstance(organization_id, str):
            try:
                org_uuid = UUID(organization_id)
            except ValueError:
                logger.error(f"[SEGMENT_CATALOG] Invalid organization_id format: {organization_id}")
                return []
        else:
            org_uuid = organization_id

        logger.info("[SEGMENT_CATALOG] Fetching segment catalog for org %s", org_uuid)

        async with get_postgres_read_session() as db_session:
            segment_repo = VideoSegmentRepository(db_session)
            segments = await segment_repo.get_all_for_organization(org_uuid)

        prompt_segments = [
            segment for segment in segments
            if is_prompt_approved_for_catalog(segment.custom_metadata)
        ]

        if prompt_segments:
            logger.info(
                "[SEGMENT_CATALOG] Found %d prompt-approved segments for org %s (%d total segments)",
                len(prompt_segments),
                org_uuid,
                len(segments),
            )

            # Convert to dict format for prompt formatting
            catalog = []
            for segment in prompt_segments:
                catalog.append({
                    "segment_id": str(segment.id),
                    "label": segment.label,
                    "description": segment.description,
                    "tags": segment.tags or [],
                    "content_type": segment.content_type,
                    "ai_context": segment.ai_context,
                    "overview_position": segment.overview_position,
                    "segment_type": segment.segment_type,
                    "playlist_group": resolve_segment_playlist_group(segment),
                    "playlist_policy": resolve_segment_playlist_policy(segment),
                })

            return _apply_segment_refs(catalog)

        logger.info("[SEGMENT_CATALOG] No prompt-approved segments found for org %s", org_uuid)
        return []

    def format_segment_catalog_for_prompt(
        self,
        segments: List[Dict[str, Any]]
    ) -> str:
        """
        Format the segment catalog into a ULTRA-COMPACT format for the system prompt.

        Format: Just ref + label + top 3 tags per segment (one line each)

        Args:
            segments: List of segment dictionaries from get_segment_catalog_for_organization

        Returns:
            Compact string for inclusion in system prompt
        """
        if not segments:
            return ""

        lines = ["# Video Segments", ""]
        groups: dict[str, list[Dict[str, Any]]] = {}

        for seg in segments:
            group = seg.get("playlist_group") or "general"
            groups.setdefault(group, []).append(seg)

        ordered_groups = ["general"] if "general" in groups else []
        ordered_groups.extend(
            key for key in groups.keys()
            if key not in ordered_groups
        )

        if len(groups) > 1:
            lines.append(
                "Keep playlists within a single playlist group. Do not mix segment refs from different groups in the same playlist."
            )
            lines.append("")

        for group_key in ordered_groups:
            if len(groups) > 1:
                lines.append(f"## {humanize_playlist_group(group_key)}")
                lines.append("")

            for seg in groups[group_key]:
                label = seg.get("label") or "Unlabeled"
                segment_ref = seg.get("segment_ref") or seg.get("segment_id", "")
                tags = seg.get("tags", [])[:3]  # Only top 3 tags
                playlist_policy = seg.get("playlist_policy")
                tag_str = f"[{', '.join(tags)}]" if tags else ""
                policy_suffix = " (standalone)" if playlist_policy == "standalone" else ""
                lines.append(f"- {label}{policy_suffix} {tag_str} `{segment_ref}`")

            lines.append("")

        lines.append(f"\nTotal: {len(segments)} segments")
        return "\n".join(lines)

    def _get_video_url(self, video) -> str:
        """Get public URL for the original uploaded video."""
        if not video:
            logger.warning("[LOCAL_SEARCH] Cannot generate video URL: video is None")
            return ""

        metadata = getattr(video, "video_metadata", None) or {}
        if metadata.get("media_url"):
            return str(metadata["media_url"])

        if not video.supabase_storage_path:
            logger.warning("[LOCAL_SEARCH] Cannot generate video URL: supabase_storage_path is empty for video %s", video.id)
            return ""

        bucket = video.supabase_bucket_name or "hobbes-storage"
        try:
            return storage_service.build_public_url(video.supabase_storage_path, bucket_name=bucket)
        except Exception as exc:
            logger.warning("[LOCAL_SEARCH] Cannot generate public video URL for %s: %s", video.id, exc)
            return ""

    def _get_segment_media_url(self, segment, video) -> str:
        """Prefer a generated segment clip when present."""
        clip_storage_path = getattr(segment, "clip_storage_path", None)
        if clip_storage_path:
            bucket = (video.supabase_bucket_name if video else None) or "hobbes-storage"
            return storage_service.build_public_url(clip_storage_path, bucket_name=bucket)
        return self._get_video_url(video)

    @staticmethod
    def _get_segment_playback_window(segment) -> tuple[float, float]:
        """Return playback-relative start/end times for a segment asset."""
        clip_storage_path = getattr(segment, "clip_storage_path", None)
        start_time = float(getattr(segment, "start_time_seconds", 0.0) or 0.0)
        end_time = float(getattr(segment, "end_time_seconds", 0.0) or 0.0)
        if clip_storage_path:
            return 0.0, max(end_time - start_time, 0.0)
        return start_time, end_time

    async def _segment_to_result(
        self,
        segment,
        video,
        *,
        thumbnail_url: Optional[str] = None,
        thumbnail_url_resolved: bool = False,
    ) -> Dict[str, Any]:
        playback_start_time, playback_end_time = self._get_segment_playback_window(segment)
        if not thumbnail_url_resolved:
            thumbnail_url = await _resolve_thumbnail_url(segment)
        return {
            "segment_id": str(segment.id),
            "video_id": str(video.id),
            "filename": video.original_filename,
            "title": video.title,
            "start_time": segment.start_time_seconds,
            "end_time": segment.end_time_seconds,
            "start_time_formatted": _format_timestamp(segment.start_time_seconds),
            "end_time_formatted": _format_timestamp(segment.end_time_seconds),
            "thumbnail_url": thumbnail_url,
            "clip_storage_path": segment.clip_storage_path,
            "media_url": self._get_segment_media_url(segment, video),
            "playback_start_time": playback_start_time,
            "playback_end_time": playback_end_time,
            "visual_description": segment.visual_description,
            "speech_transcript": segment.speech_transcript,
            "scene_text": segment.scene_text,
            "label": segment.label,
            "description": segment.description,
            "tags": segment.tags or [],
            "ai_context": segment.ai_context,
            "content_type": segment.content_type,
            "overview_position": segment.overview_position,
            "custom_metadata": segment.custom_metadata or {},
            "video_metadata": video.video_metadata or {},
            "playlist_group": resolve_segment_playlist_group(segment, video=video),
            "playlist_policy": resolve_segment_playlist_policy(segment, video=video),
        }

    async def get_segment_by_id(
        self,
        segment_id: str | UUID,
        organization_id: str | UUID,
    ) -> Optional[Dict[str, Any]]:
        """
        Get a specific segment by ID.

        Args:
            segment_id: The segment ID
            organization_id: Organization ID for authorization

        Returns:
            Segment dict or None if not found/unauthorized
        """
        if isinstance(segment_id, str):
            try:
                seg_uuid = UUID(segment_id)
            except ValueError:
                return None
        else:
            seg_uuid = segment_id

        if isinstance(organization_id, str):
            try:
                org_uuid = UUID(organization_id)
            except ValueError:
                return None
        else:
            org_uuid = organization_id

        async with get_postgres_session() as db_session:
            segment_repo = VideoSegmentRepository(db_session)
            segment = await segment_repo.get_segment_with_video(seg_uuid)

            if segment:
                # Verify organization access
                if segment.organization_video.organization_id != org_uuid:
                    return None

                return await self._segment_to_result(segment, segment.organization_video)

        # Segment not found
        logger.warning("[LOCAL_SEARCH] Segment %s not found for org %s", segment_id, org_uuid)
        return None

    async def get_segments_by_ids(
        self,
        segment_ids: List[str],
        organization_id: str | UUID,
    ) -> Dict[str, Dict[str, Any]]:
        """Fetch multiple segment payloads in one DB round trip, keyed by segment ID."""
        if isinstance(organization_id, str):
            try:
                org_uuid = UUID(organization_id)
            except ValueError:
                return {}
        else:
            org_uuid = organization_id

        async with get_postgres_session() as db_session:
            segment_repo = VideoSegmentRepository(db_session)
            segment_rows = await segment_repo.get_by_segment_ids(segment_ids)

            authorized_segments: list[Any] = []
            thumbnail_storage_paths: list[str] = []
            for segment in segment_rows.values():
                video = segment.organization_video
                if not video or video.organization_id != org_uuid:
                    continue
                authorized_segments.append(segment)
                storage_path = getattr(segment, "thumbnail_storage_path", None)
                if storage_path:
                    thumbnail_storage_paths.append(storage_path)

            signed_thumbnail_urls = (
                await get_signed_thumbnail_urls(logger, thumbnail_storage_paths)
                if thumbnail_storage_paths
                else {}
            )

            results: Dict[str, Dict[str, Any]] = {}
            for segment in authorized_segments:
                video = segment.organization_video
                storage_path = getattr(segment, "thumbnail_storage_path", None)
                thumbnail_url = (
                    signed_thumbnail_urls.get(storage_path)
                    if storage_path
                    else getattr(segment, "thumbnail_url", None)
                )
                results[str(segment.id)] = await self._segment_to_result(
                    segment,
                    video,
                    thumbnail_url=thumbnail_url,
                    thumbnail_url_resolved=True,
                )
            return results

    async def resolve_segment_references(
        self,
        segment_references: List[str],
        organization_id: str | UUID,
        reference_map: Optional[Dict[str, str]] = None,
    ) -> Dict[str, str]:
        """Resolve prompt-facing segment refs back to canonical segment UUIDs."""
        refs = [str(segment_ref).strip() for segment_ref in segment_references if str(segment_ref).strip()]
        if not refs:
            return {}

        resolved: Dict[str, str] = {}
        unresolved_refs: list[str] = []

        for segment_ref in refs:
            try:
                resolved[segment_ref] = str(UUID(segment_ref))
            except ValueError:
                unresolved_refs.append(segment_ref)

        if not unresolved_refs:
            return resolved

        cached_ref_map = {
            str(segment_ref).lower(): str(segment_id)
            for segment_ref, segment_id in (reference_map or {}).items()
            if segment_ref and segment_id
        }
        still_unresolved: list[str] = []
        for segment_ref in unresolved_refs:
            resolved_id = cached_ref_map.get(segment_ref.lower())
            if resolved_id:
                resolved[segment_ref] = resolved_id
            else:
                still_unresolved.append(segment_ref)

        if not still_unresolved:
            return resolved

        catalog = await self.get_segment_catalog_for_organization(organization_id)
        ref_map = {
            str(seg.get("segment_ref", "")).lower(): str(seg.get("segment_id", ""))
            for seg in catalog
            if seg.get("segment_ref") and seg.get("segment_id")
        }

        for segment_ref in still_unresolved:
            resolved_id = ref_map.get(segment_ref.lower())
            if resolved_id:
                resolved[segment_ref] = resolved_id

        return resolved
