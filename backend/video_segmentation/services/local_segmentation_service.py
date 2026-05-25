"""
Local Video Segmentation Service.

Manages video segmentation without CloudGlue dependency.
Stores all segment data in PostgreSQL, uses ffmpeg for thumbnails,
and optionally uses Gemini for auto-segmentation and metadata.

Replaces: phone/services/segmentation_service.py (CloudGlue-dependent)
"""

import asyncio
import logging
import os
import tempfile
from typing import Dict, Any, List, Optional
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from db.postgres.postgres_session import get_postgres_session
from db.models.video_segment import VideoSegment
from db.models.video_segmentation import VideoSegmentation
from db.repositories.organization_video_repository import OrganizationVideoRepository
from db.repositories.video_segment_repository import VideoSegmentRepository
from db.repositories.video_segmentation_repository import VideoSegmentationRepository
from video_segmentation.video_utils import build_segment_playlist_metadata
from video_segmentation.services.thumbnail_service import ThumbnailService
from video_segmentation.services.dom_segment_service import DomSegmentService
from video_segmentation.services.segment_clip_service import SegmentClipService
from db.utils import is_connection_closed_error
from storage.service import storage_service

logger = logging.getLogger(__name__)


class LocalSegmentationService:
    """
    Service for managing video segmentations without external dependencies.

    All segment data stored locally in PostgreSQL.
    Uses ffmpeg for thumbnail generation.
    Uses Gemini for metadata/auto-segmentation (optional).
    """

    def __init__(
        self,
        session: Optional[AsyncSession] = None,
        thumbnail_service: Optional[ThumbnailService] = None,
        dom_segment_service: Optional[DomSegmentService] = None,
        clip_service: Optional[SegmentClipService] = None,
    ):
        """
        Initialize the local segmentation service.

        Args:
            session: Database session. Optional for utility-only methods that do
                not read/write through repositories.
            thumbnail_service: Optional thumbnail service
            dom_segment_service: Optional DOM segment service for slicing rrweb recordings
            clip_service: Optional clip service for per-segment MP4 generation
        """
        self.session = session
        self.video_repo = OrganizationVideoRepository(session) if session else None
        self.segment_repo = VideoSegmentRepository(session) if session else None
        self.segmentation_repo = VideoSegmentationRepository(session) if session else None
        self.thumbnail_service = thumbnail_service
        self.dom_segment_service = dom_segment_service or DomSegmentService()
        self.clip_service = clip_service

    def _ensure_repositories(self) -> None:
        """Ensure repository-backed methods have a live DB session."""
        if self.video_repo is None or self.segment_repo is None or self.segmentation_repo is None:
            raise RuntimeError("LocalSegmentationService requires a database session for this operation")

    async def create_segmentation(
        self,
        video_id: UUID,
        organization_id: UUID,
        segments: List[Dict[str, Any]],
        name: Optional[str] = None,
        segmentation_type: str = "manual",
        auto_generate_metadata: bool = False,
        generate_thumbnails: bool = True,
        generate_clips: bool = True,
        metadata_instructions: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Create a new segmentation with segments.

        Args:
            video_id: Organization video ID
            organization_id: Organization ID (for authorization)
            segments: List of segment dicts with start_time, end_time, and optional metadata
                Example: [{"start_time": 0.0, "end_time": 30.5, "label": "intro"}, ...]
            name: Optional name for the segmentation
            segmentation_type: Type of segmentation ('manual' or 'auto')
            auto_generate_metadata: Whether to auto-generate metadata using Gemini
            generate_thumbnails: Whether to generate thumbnails for each segment
            generate_clips: Whether to generate trimmed MP4 clips for each segment
            metadata_instructions: Optional user-provided instructions for metadata generation

        Returns:
            Dict containing segmentation details and created segments

        Raises:
            ValueError: If video not found, not ready, or doesn't belong to organization
        """
        self._ensure_repositories()

        # Validate video exists and is ready
        video = await self.video_repo.get_by_id(video_id)
        if not video:
            raise ValueError(f"Video {video_id} not found")

        if video.organization_id != organization_id:
            raise ValueError(f"Video {video_id} does not belong to organization {organization_id}")

        if video.status not in ("ready", "pending_segmentation", "segmenting"):
            raise ValueError(f"Video {video_id} is not ready (status: {video.status})")

        logger.info(
            "[LOCAL_SEG] Creating segmentation for video %s with %d segments",
            video_id,
            len(segments),
        )

        # Create the segmentation record
        segmentation = await self.segmentation_repo.create_segmentation(
            organization_video_id=video_id,
            name=name,
            segmentation_type=segmentation_type,
            status="processing",
        )

        # Create segment records
        created_segments = []
        for i, seg_data in enumerate(segments):
            segment = await self.segment_repo.create_segment(
                organization_video_id=video_id,
                video_segmentation_id=segmentation.id,
                start_time_seconds=seg_data["start_time"],
                end_time_seconds=seg_data["end_time"],
                segment_order=i,
                label=seg_data.get("label"),
                description=seg_data.get("description"),
                tags=seg_data.get("tags", []),
                content_type=seg_data.get("content_type"),
                ai_context=seg_data.get("ai_context"),
                speech_transcript=seg_data.get("speech_transcript"),
                segment_type=segmentation_type,
                custom_metadata=build_segment_playlist_metadata(video.video_metadata),
            )
            created_segments.append(segment)

        logger.info(
            "[LOCAL_SEG] Created %d segments for segmentation %s",
            len(created_segments),
            segmentation.id,
        )

        # Generate thumbnails if requested
        if generate_thumbnails and self.thumbnail_service:
            await self._generate_thumbnails_for_segments(
                video=video,
                segments=created_segments,
            )

        if generate_clips and self.clip_service:
            await self._generate_clips_for_segments(
                video=video,
                segments=created_segments,
            )

        # Auto-generate metadata if requested
        if auto_generate_metadata:
            await self._generate_metadata_for_segments(
                video=video,
                segments=created_segments,
                metadata_instructions=metadata_instructions,
            )

        # Generate DOM segment slices if video has source DOM recording
        if video.source_dom_recording_path or video.source_dom_recording_url:
            await self._generate_dom_segments(
                video=video,
                segments=created_segments,
            )

        # Update segmentation status to completed
        await self.segmentation_repo.update_status(
            segmentation_id=segmentation.id,
            status="completed",
        )

        # Refresh segmentation to get updated data
        segmentation = await self.segmentation_repo.get_by_id(segmentation.id)
        refreshed_segments = await self.segment_repo.get_all_for_video(
            video_id=video_id,
            segmentation_id=segmentation.id,
        )

        return {
            "id": str(segmentation.id),
            "organization_video_id": str(video_id),
            "name": segmentation.name,
            "status": segmentation.status,
            "segmentation_type": segmentation.segmentation_type,
            "total_segments": len(refreshed_segments),
            "segments": [seg.to_dict() for seg in refreshed_segments],
        }

    async def _generate_thumbnails_for_segments(
        self,
        video,
        segments: List[VideoSegment],
    ):
        """Generate thumbnails for segments."""
        if not self.thumbnail_service:
            logger.warning("[LOCAL_SEG] Thumbnail service not configured, skipping")
            return

        # Get video URL from Supabase storage
        video_url = self._get_video_url(video)
        if not video_url:
            logger.warning("[LOCAL_SEG] Could not get video URL, skipping thumbnails")
            return

        # Download to local file so ffmpeg can access it inside VPC
        local_video_path = await self._download_video_to_local(video_url)
        ffmpeg_input = local_video_path or video_url

        logger.info("[LOCAL_SEG] Generating thumbnails for %d segments", len(segments))

        try:
            for segment in segments:
                try:
                    storage_path, _signed_url = await self.thumbnail_service.generate_and_upload_thumbnail(
                        video_url=ffmpeg_input,
                        start_time_seconds=segment.start_time_seconds,
                        end_time_seconds=segment.end_time_seconds,
                        organization_id=video.organization_id,
                        video_id=video.id,
                        segment_id=segment.id,
                    )

                    # Update segment with thumbnail info using fresh session
                    # This avoids stale connection issues after long thumbnail generation
                    for attempt in range(2):
                        try:
                            async with get_postgres_session() as update_session:
                                update_repo = VideoSegmentRepository(update_session)
                                await update_repo.update_segment(
                                    segment_id=segment.id,
                                    thumbnail_storage_path=storage_path,
                                    thumbnail_url=None,
                                )
                                await update_session.commit()
                            break
                        except Exception as db_err:
                            if attempt == 0 and is_connection_closed_error(db_err):
                                logger.warning(
                                    "[LOCAL_SEG] Connection closed during thumbnail update for %s, retrying...",
                                    segment.id,
                                )
                                continue
                            raise

                except Exception as e:
                    logger.error(
                        "[LOCAL_SEG] Failed to generate thumbnail for segment %s: %s",
                        segment.id,
                        str(e),
                    )
                    # Continue with other segments
        finally:
            if local_video_path:
                try:
                    os.unlink(local_video_path)
                except OSError:
                    pass

    async def _generate_clips_for_segments(
        self,
        video,
        segments: List[VideoSegment],
        overwrite: bool = False,
    ) -> None:
        """Generate trimmed MP4 clips for segments."""
        if not self.clip_service:
            logger.warning("[LOCAL_SEG] Clip service not configured, skipping")
            return

        video_url = self._get_video_url(video)
        if not video_url:
            logger.warning("[LOCAL_SEG] Could not get video URL, skipping clips")
            return

        # Download to local file so ffmpeg can access it inside VPC
        local_video_path = await self._download_video_to_local(video_url)
        ffmpeg_input = local_video_path or video_url

        logger.info("[LOCAL_SEG] Generating clips for %d segments", len(segments))

        try:
            for segment in segments:
                if segment.clip_storage_path and not overwrite:
                    logger.info("[LOCAL_SEG] Clip already exists for %s, skipping", segment.id)
                    continue
                try:
                    storage_path, _public_url = await self.clip_service.generate_and_upload_clip(
                        video_url=ffmpeg_input,
                        start_time_seconds=segment.start_time_seconds,
                        end_time_seconds=segment.end_time_seconds,
                        organization_id=video.organization_id,
                        video_id=video.id,
                        segment_id=segment.id,
                        bucket_name=video.supabase_bucket_name or storage_service.bucket_name,
                    )

                    for attempt in range(2):
                        try:
                            async with get_postgres_session() as update_session:
                                update_repo = VideoSegmentRepository(update_session)
                                await update_repo.update_segment(
                                    segment_id=segment.id,
                                    clip_storage_path=storage_path,
                                )
                                await update_session.commit()
                            break
                        except Exception as db_err:
                            if attempt == 0 and is_connection_closed_error(db_err):
                                logger.warning(
                                    "[LOCAL_SEG] Connection closed during clip update for %s, retrying...",
                                    segment.id,
                                )
                                continue
                            raise

                except Exception as exc:
                    logger.error(
                        "[LOCAL_SEG] Failed to generate clip for segment %s: %s",
                        segment.id,
                        exc,
                        exc_info=True,
                    )
                    # Continue with other segments
        finally:
            if local_video_path:
                try:
                    os.unlink(local_video_path)
                except OSError:
                    pass

    async def _generate_metadata_for_segments(
        self,
        video,
        segments: List[VideoSegment],
        metadata_instructions: Optional[str] = None,
    ):
        """Generate metadata for segments using Gemini."""
        try:
            from video_segmentation.services.gemini_metadata_service import GeminiMetadataService

            video_url = self._get_video_url(video)
            if not video_url:
                logger.warning("[LOCAL_SEG] Could not get video URL, skipping metadata")
                return

            # Prepare segment inputs for Gemini
            segment_inputs = []
            for segment in segments:
                segment_inputs.append({
                    "segment_id": str(segment.id),
                    "start_time": segment.start_time_seconds,
                    "end_time": segment.end_time_seconds,
                    "speech_transcript": segment.speech_transcript or "",
                })

            # Generate metadata
            gemini_service = GeminiMetadataService()
            generated_metadata = await gemini_service.generate_segment_metadata(
                video_url=video_url,
                segments=segment_inputs,
                metadata_instructions=metadata_instructions,
            )

            logger.info(
                "[LOCAL_SEG] Generated metadata for %d segments",
                len(generated_metadata),
            )

            # Build lookup by segment_id for matching
            metadata_by_id = {}
            for meta in generated_metadata:
                seg_id = meta.get("segment_id")
                if seg_id:
                    metadata_by_id[seg_id] = meta

            # Collect and deduplicate overview positions
            # Sort segments by their overview_position to assign sequential positions
            segments_with_positions = []
            for segment in segments:
                meta = metadata_by_id.get(str(segment.id), {})
                pos = meta.get("overview_position")
                if pos is not None:
                    segments_with_positions.append((segment, meta, pos))

            # Sort by Gemini's suggested position, then reassign sequential positions
            segments_with_positions.sort(key=lambda x: x[2])
            position_map = {}  # segment_id -> corrected position
            for i, (segment, meta, original_pos) in enumerate(segments_with_positions):
                position_map[str(segment.id)] = i + 1  # 1-indexed

            logger.info(
                "[LOCAL_SEG] Overview tour: %d segments with positions",
                len(position_map),
            )

            # Update segments with generated metadata using fresh sessions.
            # Run DB writes concurrently (bounded) — on long videos this is
            # otherwise hundreds of sequential round-trips which can eat most
            # of the Lambda 15-minute budget before Gemini even finishes.
            from db.postgres.postgres_session import get_postgres_session
            from db.repositories.video_segment_repository import VideoSegmentRepository

            max_concurrent_writes = int(os.getenv("SEGMENT_METADATA_MAX_CONCURRENT_DB_WRITES", "10"))
            write_semaphore = asyncio.Semaphore(max(1, max_concurrent_writes))

            async def _write_segment(segment: VideoSegment) -> None:
                meta = metadata_by_id.get(str(segment.id), {})
                if not meta:
                    logger.warning(
                        "[LOCAL_SEG] No metadata found for segment %s, skipping",
                        segment.id,
                    )
                    return

                corrected_position = position_map.get(str(segment.id))

                async with write_semaphore:
                    for attempt in range(2):
                        try:
                            async with get_postgres_session() as update_session:
                                update_repo = VideoSegmentRepository(update_session)
                                await update_repo.update_segment(
                                    segment_id=segment.id,
                                    label=meta.get("label") or segment.label,
                                    description=meta.get("description") or segment.description,
                                    tags=meta.get("tags") or segment.tags,
                                    ai_context=meta.get("ai_context") or segment.ai_context,
                                    content_type=meta.get("content_type") or segment.content_type,
                                    overview_position=corrected_position,
                                    visual_description=meta.get("visual_description"),
                                    speech_transcript=meta.get("speech_transcript"),
                                    scene_text=meta.get("scene_text"),
                                )
                                await update_session.commit()
                            return
                        except Exception as db_err:
                            if attempt == 0 and is_connection_closed_error(db_err):
                                logger.warning(
                                    "[LOCAL_SEG] Connection closed during metadata update for %s, retrying...",
                                    segment.id,
                                )
                                continue
                            logger.error(
                                "[LOCAL_SEG] Failed to persist metadata for segment %s: %s",
                                segment.id,
                                db_err,
                                exc_info=True,
                            )
                            return

            await asyncio.gather(*(_write_segment(seg) for seg in segments))

        except Exception as e:
            logger.error(
                "[LOCAL_SEG] Failed to generate metadata: %s",
                str(e),
                exc_info=True,
            )

    async def _generate_dom_segments(
        self,
        video,
        segments: List[VideoSegment],
    ):
        """
        Generate DOM segment slices for videos created from rrweb recordings.

        Downloads the full recording, slices it for each segment's time range,
        and uploads the sliced JSON to storage. Updates each segment's
        custom_metadata with the DOM recording URL.
        """
        if not (video.source_dom_recording_path or video.source_dom_recording_url):
            logger.debug("[LOCAL_SEG] No source DOM recording path or URL, skipping")
            return

        dom_recording_url = None
        if video.source_dom_recording_path:
            try:
                from storage.service import storage_service
                signed = await storage_service.get_download_url(
                    video.source_dom_recording_path,
                    expires_in=3600,
                )
                dom_recording_url = signed.url
            except Exception as e:
                logger.warning(
                    "[LOCAL_SEG] Failed to sign DOM recording path %s: %s",
                    video.source_dom_recording_path,
                    e,
                )
        if not dom_recording_url:
            if video.source_dom_recording_path:
                logger.warning(
                    "[LOCAL_SEG] DOM recording path present but signing failed; falling back to legacy URL"
                )
            dom_recording_url = video.source_dom_recording_url

        if not dom_recording_url:
            logger.warning("[LOCAL_SEG] No DOM recording URL available after fallback, skipping")
            return

        logger.info(
            "[LOCAL_SEG] Generating DOM segments for %d segments from %s",
            len(segments),
            dom_recording_url,
        )

        from db.postgres.postgres_session import get_postgres_session
        from db.repositories.video_segment_repository import VideoSegmentRepository

        for segment in segments:
            try:
                # Create sliced segment
                result = await self.dom_segment_service.create_segment_slice(
                    dom_recording_url=dom_recording_url,
                    start_time_seconds=segment.start_time_seconds,
                    end_time_seconds=segment.end_time_seconds,
                    organization_id=video.organization_id,
                    video_id=video.id,
                    segment_id=segment.id,
                )

                if not result:
                    logger.warning(
                        "[LOCAL_SEG] No DOM segment created for segment %s",
                        segment.id,
                    )
                    continue

                # Update segment's custom_metadata with DOM recording info
                # start_offset tells the player where to seek within the pre-sliced segment
                current_metadata = segment.custom_metadata or {}
                current_metadata["dom_recording"] = {
                    "storage_path": result.get("storage_path"),
                    "storage_url": result.get("storage_url"),
                    "start_offset": result.get("start_offset", 0),  # Playback start position in seconds
                }

                # Use fresh session for update to avoid stale connection issues
                for attempt in range(2):
                    try:
                        async with get_postgres_session() as update_session:
                            update_repo = VideoSegmentRepository(update_session)
                            await update_repo.update_segment(
                                segment_id=segment.id,
                                custom_metadata=current_metadata,
                            )
                            await update_session.commit()
                        break
                    except Exception as db_err:
                        if attempt == 0 and is_connection_closed_error(db_err):
                            logger.warning(
                                "[LOCAL_SEG] Connection closed during DOM segment update for %s, retrying...",
                                segment.id,
                            )
                            continue
                        raise

                logger.info(
                    "[LOCAL_SEG] Created DOM segment for %s: %s",
                    segment.id,
                    result.get("storage_url"),
                )

            except Exception as e:
                logger.error(
                    "[LOCAL_SEG] Failed to create DOM segment for %s: %s",
                    segment.id,
                    str(e),
                    exc_info=True,
                )
                # Continue with other segments

        # Clear the cached recording after processing all segments
        self.dom_segment_service.clear_cache()

    def _get_video_url(self, video) -> Optional[str]:
        """
        Get public URL for video from Supabase storage.
        """
        if not video or not video.supabase_storage_path:
            return None

        bucket = video.supabase_bucket_name or "hobbes-storage"
        return storage_service.build_public_url(video.supabase_storage_path, bucket_name=bucket)

    async def _download_video_to_local(self, video_url: str) -> Optional[str]:
        """Download a video URL to a local temp file for ffmpeg processing.

        ffmpeg's static build cannot resolve DNS inside a Lambda VPC, so we
        download the file with httpx first and hand a local path to ffmpeg.

        Returns the local file path, or None on failure.  Caller is
        responsible for cleaning up the file.
        """
        import httpx

        try:
            async with httpx.AsyncClient(timeout=300.0) as client:
                response = await client.get(video_url)
                response.raise_for_status()

            fd, local_path = tempfile.mkstemp(suffix=".mp4")
            with os.fdopen(fd, "wb") as f:
                f.write(response.content)

            logger.info("[LOCAL_SEG] Downloaded video to %s (%d bytes)", local_path, len(response.content))
            return local_path
        except Exception as exc:
            logger.error("[LOCAL_SEG] Failed to download video: %s", exc)
            return None

    async def get_segmentation(
        self,
        segmentation_id: UUID,
        organization_id: UUID,
    ) -> Dict[str, Any]:
        """
        Get a segmentation with all its segments.

        Args:
            segmentation_id: The segmentation ID
            organization_id: Organization ID (for authorization)

        Returns:
            Dict with segmentation details and segments

        Raises:
            ValueError: If not found or unauthorized
        """
        self._ensure_repositories()

        segmentation = await self.segmentation_repo.get_by_id(segmentation_id)
        if not segmentation:
            raise ValueError(f"Segmentation {segmentation_id} not found")

        # Verify organization access
        video = await self.video_repo.get_by_id(segmentation.organization_video_id)
        if not video or video.organization_id != organization_id:
            raise ValueError("Unauthorized access to segmentation")

        # Get segments
        segments = await self.segment_repo.get_all_for_video(
            video_id=segmentation.organization_video_id,
            segmentation_id=segmentation_id,
        )

        return {
            "id": str(segmentation.id),
            "organization_video_id": str(segmentation.organization_video_id),
            "name": segmentation.name,
            "status": segmentation.status,
            "segmentation_type": segmentation.segmentation_type,
            "total_segments": len(segments),
            "segments": [seg.to_dict() for seg in segments],
            "created_at": segmentation.created_at.isoformat() if segmentation.created_at else None,
        }

    async def get_video_segments(
        self,
        video_id: UUID,
        organization_id: UUID,
    ) -> List[Dict[str, Any]]:
        """
        Get all segments for a video.

        Args:
            video_id: The video ID
            organization_id: Organization ID (for authorization)

        Returns:
            List of segment dictionaries
        """
        self._ensure_repositories()

        video = await self.video_repo.get_by_id(video_id)
        if not video:
            raise ValueError(f"Video {video_id} not found")

        if video.organization_id != organization_id:
            raise ValueError("Unauthorized access to video")

        segments = await self.segment_repo.get_all_for_video(video_id)
        return [seg.to_dict() for seg in segments]

    async def update_segment_metadata(
        self,
        segment_id: UUID,
        organization_id: UUID,
        label: Optional[str] = None,
        description: Optional[str] = None,
        tags: Optional[List[str]] = None,
        ai_context: Optional[str] = None,
        content_type: Optional[str] = None,
        overview_position: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Update metadata for a segment.

        Args:
            segment_id: The segment ID
            organization_id: Organization ID (for authorization)
            label: New label
            description: New description
            tags: New tags
            ai_context: New AI context
            content_type: New content type
            overview_position: New overview position

        Returns:
            Updated segment dict
        """
        self._ensure_repositories()

        # Get segment and verify access
        segment = await self.segment_repo.get_segment_with_video(segment_id)
        if not segment:
            raise ValueError(f"Segment {segment_id} not found")

        if segment.organization_video.organization_id != organization_id:
            raise ValueError("Unauthorized access to segment")

        # Update segment
        updated = await self.segment_repo.update_segment(
            segment_id=segment_id,
            label=label,
            description=description,
            tags=tags,
            ai_context=ai_context,
            content_type=content_type,
            overview_position=overview_position,
        )

        return updated.to_dict() if updated else {}

    async def delete_segmentation(
        self,
        segmentation_id: UUID,
        organization_id: UUID,
    ) -> bool:
        """
        Delete a segmentation and all its segments.

        Args:
            segmentation_id: The segmentation ID
            organization_id: Organization ID (for authorization)

        Returns:
            True if deleted
        """
        self._ensure_repositories()

        segmentation = await self.segmentation_repo.get_by_id(segmentation_id)
        if not segmentation:
            raise ValueError(f"Segmentation {segmentation_id} not found")

        # Verify organization access
        video = await self.video_repo.get_by_id(segmentation.organization_video_id)
        if not video or video.organization_id != organization_id:
            raise ValueError("Unauthorized access to segmentation")

        # Delete segmentation (cascades to segments)
        return await self.segmentation_repo.delete_segmentation(segmentation_id)

    async def search_segments(
        self,
        organization_id: UUID,
        query: str,
        limit: int = 10,
    ) -> List[Dict[str, Any]]:
        """
        Search segments across all videos for an organization.

        Args:
            organization_id: The organization ID
            query: Search query
            limit: Max results

        Returns:
            List of matching segment dicts with search-optimized format
        """
        self._ensure_repositories()

        try:
            # Try full-text search first
            segments = await self.segment_repo.search_segments(
                organization_id=organization_id,
                query=query,
                limit=limit,
            )
        except Exception as e:
            logger.warning("[LOCAL_SEG] Full-text search failed, falling back to ILIKE: %s", e)
            segments = await self.segment_repo.search_segments_simple(
                organization_id=organization_id,
                query=query,
                limit=limit,
            )

        return [seg.to_search_dict() for seg in segments]

    async def get_segment_catalog(
        self,
        organization_id: UUID,
    ) -> List[Dict[str, Any]]:
        """
        Get all segments for an organization (for agent prompt).

        Args:
            organization_id: The organization ID

        Returns:
            List of all segments with basic metadata
        """
        self._ensure_repositories()

        segments = await self.segment_repo.get_all_for_organization(organization_id)

        return [
            {
                "segment_id": str(seg.id),
                "label": seg.label,
                "description": seg.description,
                "tags": seg.tags or [],
                "content_type": seg.content_type,
                "ai_context": seg.ai_context,
                "overview_position": seg.overview_position,
            }
            for seg in segments
        ]
