"""
Video Segmentation Repository for PostgreSQL database operations.
"""

from typing import List, Optional
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from db.models.video_segmentation import VideoSegmentation
from .base_repository import BaseRepository


class VideoSegmentationRepository(BaseRepository[VideoSegmentation]):
    """Repository for VideoSegmentation database operations."""

    def __init__(self, session: AsyncSession):
        super().__init__(session, VideoSegmentation)

    async def get_all_for_video(self, video_id: UUID) -> List[VideoSegmentation]:
        """
        Get all segmentations for a video.

        Args:
            video_id: The video ID

        Returns:
            List of segmentations ordered by creation date (newest first)
        """
        stmt = (
            select(VideoSegmentation)
            .where(VideoSegmentation.organization_video_id == video_id)
            .order_by(VideoSegmentation.created_at.desc())
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def get_by_status(
        self,
        video_id: UUID,
        status: str
    ) -> List[VideoSegmentation]:
        """
        Get segmentations by status.

        Args:
            video_id: The video ID
            status: Status to filter by

        Returns:
            List of matching segmentations
        """
        stmt = (
            select(VideoSegmentation)
            .where(VideoSegmentation.organization_video_id == video_id)
            .where(VideoSegmentation.status == status)
            .order_by(VideoSegmentation.created_at.desc())
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def create_segmentation(
        self,
        organization_video_id: UUID,
        name: Optional[str] = None,
        segmentation_type: str = "manual",
        status: str = "pending",
    ) -> VideoSegmentation:
        """
        Create a new segmentation.

        Args:
            organization_video_id: The video ID
            name: Optional name for the segmentation
            segmentation_type: 'manual' or 'auto'
            status: Initial status

        Returns:
            Created segmentation
        """
        segmentation = VideoSegmentation(
            organization_video_id=organization_video_id,
            name=name,
            segmentation_type=segmentation_type,
            status=status,
        )
        self.session.add(segmentation)
        await self.session.commit()
        await self.session.refresh(segmentation)
        return segmentation

    async def update_status(
        self,
        segmentation_id: UUID,
        status: str,
        error_message: Optional[str] = None,
    ) -> Optional[VideoSegmentation]:
        """
        Update segmentation status.

        Args:
            segmentation_id: The segmentation ID
            status: New status
            error_message: Optional error message (for failed status)

        Returns:
            Updated segmentation or None if not found
        """
        values = {"status": status}
        if error_message is not None:
            values["error_message"] = error_message

        stmt = (
            update(VideoSegmentation)
            .where(VideoSegmentation.id == segmentation_id)
            .values(**values)
        )
        await self.session.execute(stmt)
        await self.session.commit()
        return await self.get_by_id(segmentation_id)

    async def delete_segmentation(self, segmentation_id: UUID) -> bool:
        """
        Delete a segmentation and all its segments.

        Args:
            segmentation_id: The segmentation ID

        Returns:
            True if deleted, False if not found
        """
        segmentation = await self.get_by_id(segmentation_id)
        if not segmentation:
            return False

        await self.session.delete(segmentation)
        await self.session.commit()
        return True
