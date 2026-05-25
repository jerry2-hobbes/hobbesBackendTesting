"""
Video Segmentation model for PostgreSQL database.

Groups video segments together (replaces CloudGlue segmentation jobs).
"""

from sqlalchemy import Column, String, Text, DateTime, ForeignKey, Index
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from .base import Base


class VideoSegmentation(Base):
    """
    Video segmentation entity - groups segments together.

    Replaces CloudGlue segmentation jobs with local storage.
    """

    __tablename__ = "video_segmentations"

    # Primary key
    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())

    # Foreign key to video
    organization_video_id = Column(
        UUID(as_uuid=True),
        ForeignKey("organization_videos.id", ondelete="CASCADE"),
        nullable=False
    )

    # Segmentation metadata
    name = Column(Text, nullable=True)  # Optional user-friendly name
    segmentation_type = Column(Text, nullable=False, default="manual")  # 'manual' or 'auto'

    # Status tracking
    status = Column(Text, nullable=False, default="pending")  # pending, processing, completed, failed
    error_message = Column(Text, nullable=True)

    # Timestamps
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    # Relationships
    organization_video = relationship("OrganizationVideo", back_populates="segmentations")
    segments = relationship(
        "VideoSegment",
        back_populates="segmentation",
        cascade="all, delete-orphan",
        order_by="VideoSegment.segment_order"
    )

    def __repr__(self):
        return (
            f"<VideoSegmentation(id={self.id}, "
            f"video_id={self.organization_video_id}, "
            f"type='{self.segmentation_type}', "
            f"status='{self.status}')>"
        )

    def to_dict(self) -> dict:
        """Convert model to dictionary."""
        return {
            "id": str(self.id) if self.id else None,
            "organization_video_id": str(self.organization_video_id) if self.organization_video_id else None,
            "name": self.name,
            "segmentation_type": self.segmentation_type,
            "status": self.status,
            "error_message": self.error_message,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
            "segment_count": len(self.segments) if self.segments else 0,
        }
