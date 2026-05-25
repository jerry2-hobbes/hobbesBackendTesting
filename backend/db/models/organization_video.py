"""
Organization Video model for PostgreSQL database.
"""

from sqlalchemy import Column, String, Text, DateTime, ForeignKey, Float, BigInteger
from sqlalchemy.dialects.postgresql import UUID, JSON
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from .base import Base


class OrganizationVideo(Base):
    """Organization video entity model for tracking uploaded videos."""

    __tablename__ = "organization_videos"

    # Primary key
    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())

    # Foreign keys
    organization_id = Column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False
    )

    # Original file information
    original_filename = Column(Text, nullable=False)
    title = Column(Text, nullable=True)
    description = Column(Text, nullable=True)

    # Supabase storage
    supabase_storage_path = Column(Text, nullable=False)
    supabase_bucket_name = Column(Text, nullable=False, default="hobbes-storage")

    # Processing status
    status = Column(
        Text,
        nullable=False,
        default="pending"
    )
    error_message = Column(Text, nullable=True)

    # Video metadata
    duration_seconds = Column(Float, nullable=True)
    file_size_bytes = Column(BigInteger, nullable=True)
    mime_type = Column(Text, nullable=True)
    video_metadata = Column(JSON, nullable=True)

    # DOM Recording source (if video was generated from rrweb recording)
    source_dom_recording_url = Column(Text, nullable=True)  # URL to full rrweb JSON (legacy)
    source_dom_recording_path = Column(Text, nullable=True)  # Storage path to full rrweb JSON
    source_dom_audio_path = Column(Text, nullable=True)  # Storage path to audio recording

    # Timestamps
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    # Relationships
    organization = relationship("Organization", back_populates="videos")
    # Segmentation relationships
    segmentations = relationship(
        "VideoSegmentation",
        back_populates="organization_video",
        cascade="all, delete-orphan",
        order_by="VideoSegmentation.created_at.desc()"
    )
    segments = relationship(
        "VideoSegment",
        back_populates="organization_video",
        cascade="all, delete-orphan",
        order_by="VideoSegment.segment_order"
    )
    demo_recording_sessions = relationship(
        "DemoRecordingSession",
        back_populates="organization_video",
        cascade="all, delete-orphan",
    )

    def __repr__(self):
        return f"<OrganizationVideo(id={self.id}, org={self.organization_id}, filename='{self.original_filename}', status='{self.status}')>"

    def to_dict(self) -> dict:
        """Convert model to dictionary."""
        return {
            "id": str(self.id) if self.id else None,
            "organization_id": str(self.organization_id) if self.organization_id else None,
            "original_filename": self.original_filename,
            "title": self.title,
            "description": self.description,
            "supabase_storage_path": self.supabase_storage_path,
            "supabase_bucket_name": self.supabase_bucket_name,
            "status": self.status,
            "error_message": self.error_message,
            "duration_seconds": self.duration_seconds,
            "file_size_bytes": self.file_size_bytes,
            "mime_type": self.mime_type,
            "video_metadata": self.video_metadata,
            "source_dom_recording_url": self.source_dom_recording_url,
            "source_dom_recording_path": self.source_dom_recording_path,
            "source_dom_audio_path": self.source_dom_audio_path,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None
        }
