"""
Repository for managing organization videos.
"""

from typing import List, Optional
from uuid import UUID
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from db.models.organization_video import OrganizationVideo
from db.repositories.base_repository import BaseRepository


class OrganizationVideoRepository(BaseRepository[OrganizationVideo]):
    """Repository for organization video operations."""

    def __init__(self, session: AsyncSession):
        super().__init__(session, OrganizationVideo)

    async def get_all_for_organization(
        self,
        organization_id: UUID,
        status: Optional[str] = None
    ) -> List[OrganizationVideo]:
        """Get all videos for an organization, optionally filtered by status."""
        query = select(OrganizationVideo).where(
            OrganizationVideo.organization_id == organization_id
        )

        if status:
            query = query.where(OrganizationVideo.status == status)

        query = query.order_by(OrganizationVideo.created_at.desc())
        result = await self.session.execute(query)
        return list(result.scalars().all())

    async def get_by_ids(self, video_ids: List[UUID]) -> List[OrganizationVideo]:
        """Get a set of videos by ID."""
        if not video_ids:
            return []
        query = select(OrganizationVideo).where(OrganizationVideo.id.in_(video_ids))
        result = await self.session.execute(query)
        return list(result.scalars().all())

    async def get_ready_videos_for_organization(
        self,
        organization_id: UUID
    ) -> List[OrganizationVideo]:
        """Get all ready-for-use videos for an organization."""
        return await self.get_all_for_organization(organization_id, status="ready")

    async def create_video(
        self,
        organization_id: UUID,
        original_filename: str,
        supabase_storage_path: str,
        supabase_bucket_name: str = "hobbes-storage",
        title: Optional[str] = None,
        description: Optional[str] = None,
        file_size_bytes: Optional[int] = None,
        mime_type: Optional[str] = None,
        video_metadata: Optional[dict] = None,
        video_id: Optional[UUID] = None,
        source_dom_recording_url: Optional[str] = None,
        source_dom_recording_path: Optional[str] = None,
        source_dom_audio_path: Optional[str] = None,
    ) -> OrganizationVideo:
        """Create a new video record."""
        video = OrganizationVideo(
            organization_id=organization_id,
            original_filename=original_filename,
            title=title or original_filename,
            description=description,
            supabase_storage_path=supabase_storage_path,
            supabase_bucket_name=supabase_bucket_name,
            file_size_bytes=file_size_bytes,
            mime_type=mime_type,
            video_metadata=video_metadata or {},
            status="pending",
            source_dom_recording_url=source_dom_recording_url,
            source_dom_recording_path=source_dom_recording_path,
            source_dom_audio_path=source_dom_audio_path,
        )
        # Use provided video_id if given
        if video_id:
            video.id = video_id
        self.session.add(video)
        await self.session.flush()
        await self.session.refresh(video)
        return video

    async def update_status(
        self,
        video_id: UUID,
        status: str,
        error_message: Optional[str] = None
    ) -> Optional[OrganizationVideo]:
        """Update the processing status of a video."""
        video = await self.get_by_id(video_id)
        if video:
            video.status = status
            if error_message:
                video.error_message = error_message
            await self.session.flush()
            await self.session.refresh(video)
        return video

    async def update_video_ready(
        self,
        video_id: UUID,
        supabase_storage_path: str,
        file_size_bytes: Optional[int] = None,
        mime_type: Optional[str] = None,
        status: str = "ready",
    ) -> Optional[OrganizationVideo]:
        """Update video after conversion completes.

        By default the status is set to ``"ready"``.  Callers that will
        trigger auto-segmentation immediately after should pass
        ``status="segmenting"`` so the platform does not show the video
        as ready before segments are available.
        """
        video = await self.get_by_id(video_id)
        if video:
            video.status = status
            video.supabase_storage_path = supabase_storage_path
            if file_size_bytes is not None:
                video.file_size_bytes = file_size_bytes
            if mime_type is not None:
                video.mime_type = mime_type
            video.error_message = None
            await self.session.flush()
            await self.session.refresh(video)
        return video

    async def update_metadata(
        self,
        video_id: UUID,
        duration_seconds: Optional[float] = None,
        video_metadata: Optional[dict] = None
    ) -> Optional[OrganizationVideo]:
        """Update video metadata."""
        video = await self.get_by_id(video_id)
        if video:
            if duration_seconds is not None:
                video.duration_seconds = duration_seconds
            if video_metadata is not None:
                video.video_metadata = video_metadata
            await self.session.flush()
            await self.session.refresh(video)
        return video

    async def delete_by_id(self, video_id: UUID) -> bool:
        """Delete a video record by ID."""
        video = await self.get_by_id(video_id)
        if video:
            await self.session.delete(video)
            await self.session.flush()
            return True
        return False
