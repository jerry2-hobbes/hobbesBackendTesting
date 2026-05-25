"""
Video Segment Repository for PostgreSQL database operations.

Provides CRUD operations and search capabilities for video segments.
Replaces CloudGlue segment storage with local PostgreSQL.
"""

from typing import List, Optional, Dict, Any
from uuid import UUID

from sqlalchemy import select, update, delete, func, or_, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from db.models.video_segment import VideoSegment
from db.models.organization_video import OrganizationVideo
from .base_repository import BaseRepository


class VideoSegmentRepository(BaseRepository[VideoSegment]):
    """Repository for VideoSegment database operations."""

    def __init__(self, session: AsyncSession):
        super().__init__(session, VideoSegment)

    async def get_all_for_video(
        self,
        video_id: UUID,
        segmentation_id: Optional[UUID] = None
    ) -> List[VideoSegment]:
        """
        Get all segments for a video.

        Args:
            video_id: The video ID
            segmentation_id: Optional filter by segmentation

        Returns:
            List of segments ordered by segment_order
        """
        stmt = (
            select(VideoSegment)
            .where(VideoSegment.organization_video_id == video_id)
        )
        if segmentation_id:
            stmt = stmt.where(VideoSegment.video_segmentation_id == segmentation_id)

        stmt = stmt.order_by(VideoSegment.segment_order)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def get_all_for_videos(
        self,
        video_ids: List[UUID],
        segmentation_id: Optional[UUID] = None,
    ) -> Dict[UUID, List[VideoSegment]]:
        """
        Get all segments for multiple videos in one query.

        Args:
            video_ids: The video IDs
            segmentation_id: Optional filter by segmentation

        Returns:
            Dict mapping video_id -> ordered segments
        """
        if not video_ids:
            return {}

        stmt = select(VideoSegment).where(
            VideoSegment.organization_video_id.in_(video_ids)
        )
        if segmentation_id:
            stmt = stmt.where(VideoSegment.video_segmentation_id == segmentation_id)

        stmt = stmt.order_by(
            VideoSegment.organization_video_id,
            VideoSegment.segment_order,
        )
        result = await self.session.execute(stmt)
        segments = list(result.scalars().all())

        grouped: Dict[UUID, List[VideoSegment]] = {}
        for segment in segments:
            grouped.setdefault(segment.organization_video_id, []).append(segment)
        return grouped

    async def get_all_for_organization(self, organization_id: UUID) -> List[VideoSegment]:
        """
        Get all segments for an organization (across all videos).

        Args:
            organization_id: The organization ID

        Returns:
            List of all segments for the organization
        """
        stmt = (
            select(VideoSegment)
            .options(joinedload(VideoSegment.organization_video))
            .join(OrganizationVideo)
            .where(OrganizationVideo.organization_id == organization_id)
            .order_by(VideoSegment.created_at.desc())
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def get_by_segment_ids(
        self,
        segment_ids: List[str]
    ) -> Dict[str, VideoSegment]:
        """
        Get segments by their IDs.

        Args:
            segment_ids: List of segment ID strings

        Returns:
            Dict mapping segment_id -> VideoSegment
        """
        if not segment_ids:
            return {}

        # Convert string IDs to UUIDs
        uuid_ids = []
        for sid in segment_ids:
            try:
                uuid_ids.append(UUID(sid))
            except (ValueError, TypeError):
                continue

        if not uuid_ids:
            return {}

        stmt = (
            select(VideoSegment)
            .options(joinedload(VideoSegment.organization_video))
            .where(VideoSegment.id.in_(uuid_ids))
        )
        result = await self.session.execute(stmt)
        segments = result.scalars().all()

        return {str(seg.id): seg for seg in segments}

    async def search_segments(
        self,
        organization_id: UUID,
        query: str,
        limit: int = 10,
        content_type: Optional[str] = None,
    ) -> List[VideoSegment]:
        """
        Full-text search across segments for an organization.

        Args:
            organization_id: The organization ID
            query: Search query string
            limit: Maximum results to return
            content_type: Optional filter by content type

        Returns:
            List of matching segments ranked by relevance
        """
        # Build the search vector for ranking
        search_vector = func.to_tsvector(
            'english',
            func.coalesce(VideoSegment.label, '') + ' ' +
            func.coalesce(VideoSegment.description, '') + ' ' +
            func.coalesce(VideoSegment.visual_description, '') + ' ' +
            func.coalesce(VideoSegment.speech_transcript, '') + ' ' +
            func.coalesce(VideoSegment.scene_text, '')
        )
        search_query = func.plainto_tsquery('english', query)

        stmt = (
            select(VideoSegment)
            .join(OrganizationVideo)
            .where(OrganizationVideo.organization_id == organization_id)
            .where(search_vector.op('@@')(search_query))
        )

        if content_type:
            stmt = stmt.where(VideoSegment.content_type == content_type)

        # Order by relevance score
        stmt = stmt.order_by(
            func.ts_rank(search_vector, search_query).desc()
        ).limit(limit)

        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def search_segments_simple(
        self,
        organization_id: UUID,
        query: str,
        limit: int = 10,
    ) -> List[VideoSegment]:
        """
        Simple ILIKE search for segments (fallback when full-text fails).

        Args:
            organization_id: The organization ID
            query: Search query string
            limit: Maximum results to return

        Returns:
            List of matching segments
        """
        pattern = f"%{query}%"

        stmt = (
            select(VideoSegment)
            .join(OrganizationVideo)
            .where(OrganizationVideo.organization_id == organization_id)
            .where(
                or_(
                    VideoSegment.label.ilike(pattern),
                    VideoSegment.description.ilike(pattern),
                    VideoSegment.visual_description.ilike(pattern),
                    VideoSegment.speech_transcript.ilike(pattern),
                    VideoSegment.scene_text.ilike(pattern),
                )
            )
            .order_by(VideoSegment.created_at.desc())
            .limit(limit)
        )

        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def get_overview_segments(
        self,
        video_id: UUID
    ) -> List[VideoSegment]:
        """
        Get segments that are part of the product overview tour.

        Args:
            video_id: The video ID

        Returns:
            List of segments with overview_position set, ordered by position
        """
        stmt = (
            select(VideoSegment)
            .where(VideoSegment.organization_video_id == video_id)
            .where(VideoSegment.overview_position.isnot(None))
            .order_by(VideoSegment.overview_position)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def create_segment(
        self,
        organization_video_id: UUID,
        start_time_seconds: float,
        end_time_seconds: float,
        segment_order: int = 0,
        video_segmentation_id: Optional[UUID] = None,
        label: Optional[str] = None,
        description: Optional[str] = None,
        tags: Optional[List[str]] = None,
        visual_description: Optional[str] = None,
        speech_transcript: Optional[str] = None,
        scene_text: Optional[str] = None,
        ai_context: Optional[str] = None,
        content_type: Optional[str] = None,
        overview_position: Optional[int] = None,
        segment_type: str = "manual",
        thumbnail_storage_path: Optional[str] = None,
        thumbnail_url: Optional[str] = None,
        clip_storage_path: Optional[str] = None,
        custom_metadata: Optional[Dict[str, Any]] = None,
    ) -> VideoSegment:
        """
        Create a new video segment.

        Args:
            organization_video_id: The video ID
            start_time_seconds: Segment start time
            end_time_seconds: Segment end time
            segment_order: Order within segmentation
            video_segmentation_id: Optional parent segmentation
            label: User-friendly name
            description: Detailed description
            tags: List of tags
            visual_description: AI-generated visual description
            speech_transcript: Transcription of speech
            scene_text: On-screen text
            ai_context: Instructions for AI
            content_type: Content category
            overview_position: Position in overview tour
            segment_type: 'manual' or 'auto'
            thumbnail_storage_path: Path to thumbnail in storage
            thumbnail_url: URL to thumbnail
            clip_storage_path: Path to trimmed clip in storage
            custom_metadata: Additional custom metadata

        Returns:
            Created segment
        """
        segment = VideoSegment(
            organization_video_id=organization_video_id,
            video_segmentation_id=video_segmentation_id,
            start_time_seconds=start_time_seconds,
            end_time_seconds=end_time_seconds,
            segment_order=segment_order,
            label=label,
            description=description,
            tags=tags or [],
            visual_description=visual_description,
            speech_transcript=speech_transcript,
            scene_text=scene_text,
            ai_context=ai_context,
            content_type=content_type,
            overview_position=overview_position,
            segment_type=segment_type,
            thumbnail_storage_path=thumbnail_storage_path,
            thumbnail_url=thumbnail_url,
            clip_storage_path=clip_storage_path,
            custom_metadata=custom_metadata or {},
        )
        self.session.add(segment)
        await self.session.commit()
        await self.session.refresh(segment)
        return segment

    async def create_segments_batch(
        self,
        segments_data: List[Dict[str, Any]]
    ) -> List[VideoSegment]:
        """
        Create multiple segments in a single transaction.

        Args:
            segments_data: List of segment data dictionaries

        Returns:
            List of created segments
        """
        segments = []
        for data in segments_data:
            segment = VideoSegment(**data)
            self.session.add(segment)
            segments.append(segment)

        await self.session.commit()

        # Refresh all segments to get generated IDs
        for segment in segments:
            await self.session.refresh(segment)

        return segments

    async def update_segment(
        self,
        segment_id: UUID,
        commit: bool = True,
        **kwargs
    ) -> Optional[VideoSegment]:
        """
        Update a segment.

        Args:
            segment_id: The segment ID
            **kwargs: Fields to update

        Returns:
            Updated segment or None if not found
        """
        # Remove None values
        values = {k: v for k, v in kwargs.items() if v is not None}

        if not values:
            return await self.get_by_id(segment_id)

        stmt = (
            update(VideoSegment)
            .where(VideoSegment.id == segment_id)
            .values(**values)
        )
        await self.session.execute(stmt)
        if commit:
            await self.session.commit()
        else:
            await self.session.flush()
        return await self.get_by_id(segment_id)

    async def upsert_segment(
        self,
        organization_video_id: UUID,
        start_time_seconds: float,
        end_time_seconds: float,
        **kwargs
    ) -> VideoSegment:
        """
        Create or update a segment based on video and time bounds.

        Args:
            organization_video_id: The video ID
            start_time_seconds: Segment start time
            end_time_seconds: Segment end time
            **kwargs: Additional fields

        Returns:
            Created or updated segment
        """
        # Check if segment exists with same time bounds
        stmt = (
            select(VideoSegment)
            .where(VideoSegment.organization_video_id == organization_video_id)
            .where(VideoSegment.start_time_seconds == start_time_seconds)
            .where(VideoSegment.end_time_seconds == end_time_seconds)
        )
        result = await self.session.execute(stmt)
        existing = result.scalar_one_or_none()

        if existing:
            return await self.update_segment(existing.id, **kwargs)
        else:
            return await self.create_segment(
                organization_video_id=organization_video_id,
                start_time_seconds=start_time_seconds,
                end_time_seconds=end_time_seconds,
                **kwargs
            )

    async def delete_segment(self, segment_id: UUID) -> bool:
        """
        Delete a segment.

        Args:
            segment_id: The segment ID

        Returns:
            True if deleted, False if not found
        """
        segment = await self.get_by_id(segment_id)
        if not segment:
            return False

        segmentation_id = segment.video_segmentation_id
        await self.session.delete(segment)
        await self.session.flush()

        # Reorder remaining siblings to close gaps
        await self.reorder_segments(segmentation_id)
        await self.session.commit()
        return True

    async def reorder_segments(self, segmentation_id: UUID) -> None:
        """
        Reorder segments for a segmentation so segment_order is sequential (0, 1, 2, ...).

        Call after deleting a segment to close gaps in the ordering.
        """
        stmt = (
            select(VideoSegment)
            .where(VideoSegment.video_segmentation_id == segmentation_id)
            .order_by(VideoSegment.segment_order)
        )
        result = await self.session.execute(stmt)
        segments = list(result.scalars().all())

        for i, segment in enumerate(segments):
            if segment.segment_order != i:
                segment.segment_order = i

    async def delete_all_for_segmentation(
        self,
        segmentation_id: UUID
    ) -> int:
        """
        Delete all segments for a segmentation.

        Args:
            segmentation_id: The segmentation ID

        Returns:
            Number of deleted segments
        """
        stmt = (
            delete(VideoSegment)
            .where(VideoSegment.video_segmentation_id == segmentation_id)
        )
        result = await self.session.execute(stmt)
        await self.session.commit()
        return result.rowcount

    async def get_segment_with_video(
        self,
        segment_id: UUID
    ) -> Optional[VideoSegment]:
        """
        Get a segment with its parent video eagerly loaded.

        Args:
            segment_id: The segment ID

        Returns:
            Segment with video loaded or None
        """
        stmt = (
            select(VideoSegment)
            .options(joinedload(VideoSegment.organization_video))
            .where(VideoSegment.id == segment_id)
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()
