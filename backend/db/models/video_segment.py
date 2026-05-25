"""
Video Segment model for PostgreSQL database.

Stores individual video segments with timing, thumbnails, and metadata.
"""

from sqlalchemy import Column, String, Text, DateTime, ForeignKey, Float, Integer, Index, Computed
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from .base import Base


class VideoSegment(Base):
    """Individual video segment with timing, content, and metadata."""

    __tablename__ = "video_segments"

    # Primary key
    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())

    # Foreign keys
    organization_video_id = Column(
        UUID(as_uuid=True),
        ForeignKey("organization_videos.id", ondelete="CASCADE"),
        nullable=False
    )
    video_segmentation_id = Column(
        UUID(as_uuid=True),
        ForeignKey("video_segmentations.id", ondelete="CASCADE"),
        nullable=True  # Can be NULL for standalone segments
    )

    # Segment timing
    start_time_seconds = Column(Float, nullable=False)
    end_time_seconds = Column(Float, nullable=False)
    # duration_seconds is a generated column in the DB, but we compute it here for convenience
    segment_order = Column(Integer, nullable=False, default=0)

    # Thumbnail (self-hosted in Supabase Storage)
    thumbnail_storage_path = Column(Text, nullable=True)  # Path in Supabase storage bucket
    thumbnail_url = Column(Text, nullable=True)  # Signed URL (can be regenerated)
    clip_storage_path = Column(Text, nullable=True)  # Path to trimmed MP4 clip in storage

    # Content analysis (from Gemini or manual input)
    visual_description = Column(Text, nullable=True)  # What's shown in this segment
    speech_transcript = Column(Text, nullable=True)   # What's said in this segment
    scene_text = Column(Text, nullable=True)          # Any on-screen text detected

    # User-defined metadata
    label = Column(Text, nullable=True)               # User-friendly name for the segment
    description = Column(Text, nullable=True)         # Detailed description
    tags = Column(JSONB, nullable=True, default=list)  # Array of tag strings
    custom_metadata = Column(JSONB, nullable=True, default=dict)  # Flexible additional data

    # AI-related fields
    ai_context = Column(Text, nullable=True)          # Instructions/context for AI
    content_type = Column(Text, nullable=True)        # demo, tutorial, overview, troubleshooting, etc.

    # Overview tour configuration
    overview_position = Column(Integer, nullable=True)  # Position in product overview tour

    # Segment type tracking
    segment_type = Column(Text, nullable=False, default="manual")  # 'manual' or 'auto'

    # Timestamps
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    # Relationships
    organization_video = relationship("OrganizationVideo", back_populates="segments")
    segmentation = relationship("VideoSegmentation", back_populates="segments")

    @property
    def duration_seconds(self) -> float:
        """Computed duration in seconds."""
        return self.end_time_seconds - self.start_time_seconds

    def __repr__(self):
        return (
            f"<VideoSegment(id={self.id}, "
            f"video_id={self.organization_video_id}, "
            f"time={self.start_time_seconds:.1f}-{self.end_time_seconds:.1f}s, "
            f"label='{self.label}')>"
        )

    def to_dict(self) -> dict:
        """Convert model to dictionary."""
        return {
            "id": str(self.id) if self.id else None,
            "organization_video_id": str(self.organization_video_id) if self.organization_video_id else None,
            "video_segmentation_id": str(self.video_segmentation_id) if self.video_segmentation_id else None,
            "start_time_seconds": self.start_time_seconds,
            "end_time_seconds": self.end_time_seconds,
            "duration_seconds": self.duration_seconds,
            "segment_order": self.segment_order,
            "thumbnail_storage_path": self.thumbnail_storage_path,
            "thumbnail_url": self.thumbnail_url,
            "clip_storage_path": self.clip_storage_path,
            "visual_description": self.visual_description,
            "speech_transcript": self.speech_transcript,
            "scene_text": self.scene_text,
            "label": self.label,
            "description": self.description,
            "tags": self.tags or [],
            "custom_metadata": self.custom_metadata or {},
            "ai_context": self.ai_context,
            "content_type": self.content_type,
            "overview_position": self.overview_position,
            "segment_type": self.segment_type,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }

    def to_search_dict(self) -> dict:
        """Convert model to dictionary optimized for search results."""
        return {
            "segment_id": str(self.id) if self.id else None,
            "video_id": str(self.organization_video_id) if self.organization_video_id else None,
            "start_time": self.start_time_seconds,
            "end_time": self.end_time_seconds,
            "start_time_formatted": self._format_timestamp(self.start_time_seconds),
            "end_time_formatted": self._format_timestamp(self.end_time_seconds),
            "thumbnail_url": self.thumbnail_url,
            "clip_storage_path": self.clip_storage_path,
            "visual_description": self.visual_description,
            "speech_transcript": self.speech_transcript,
            "scene_text": self.scene_text,
            "label": self.label,
            "description": self.description,
            "tags": self.tags or [],
            "ai_context": self.ai_context,
            "content_type": self.content_type,
        }

    @staticmethod
    def _format_timestamp(seconds: float) -> str:
        """Format seconds into MM:SS timestamp."""
        if seconds is None:
            return "0:00"
        minutes = int(seconds // 60)
        secs = int(seconds % 60)
        return f"{minutes}:{secs:02d}"
