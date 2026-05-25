"""
Presentation models for PostgreSQL database.
"""

from sqlalchemy import Column, String, Text, DateTime, ForeignKey, Integer, Boolean
from sqlalchemy.dialects.postgresql import UUID, ARRAY
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from .base import Base


class PresentationDeck(Base):
    """Presentation deck entity model for storing sales/product presentations."""

    __tablename__ = "presentation_decks"

    # Primary key
    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())

    # Foreign keys
    organization_id = Column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False
    )

    # File information
    filename = Column(Text, nullable=False)
    title = Column(Text, nullable=False)
    description = Column(Text, nullable=True)

    # Deck metadata
    total_slides = Column(Integer, nullable=False)
    storage_path = Column(Text, nullable=False)  # Supabase storage path
    is_active = Column(Boolean, default=True)  # Only one active deck per org

    # Timestamps
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    # Relationships
    organization = relationship("Organization", back_populates="presentation_decks")
    slides = relationship("PresentationSlide", back_populates="deck", cascade="all, delete-orphan")

    def __repr__(self):
        return f"<PresentationDeck(id={self.id}, org={self.organization_id}, title='{self.title}', slides={self.total_slides}, active={self.is_active})>"

    def to_dict(self) -> dict:
        """Convert model to dictionary."""
        return {
            "id": str(self.id) if self.id else None,
            "organization_id": str(self.organization_id) if self.organization_id else None,
            "filename": self.filename,
            "title": self.title,
            "description": self.description,
            "total_slides": self.total_slides,
            "storage_path": self.storage_path,
            "is_active": self.is_active,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None
        }


class PresentationSlide(Base):
    """Presentation slide entity model with AI-extracted metadata."""

    __tablename__ = "presentation_slides"

    # Primary key
    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())

    # Foreign keys
    deck_id = Column(
        UUID(as_uuid=True),
        ForeignKey("presentation_decks.id", ondelete="CASCADE"),
        nullable=False
    )

    # Slide metadata
    slide_number = Column(Integer, nullable=False)
    image_url = Column(Text, nullable=False)  # Supabase public URL

    # AI-extracted content (from Gemini Vision)
    title = Column(Text, nullable=False)
    content_summary = Column(Text, nullable=False)
    key_points = Column(ARRAY(Text), default=list)  # Array of bullet points
    visual_description = Column(Text, nullable=False)
    topics = Column(ARRAY(Text), default=list)  # Array of topics/keywords

    # Agent usage metadata
    use_case = Column(Text, nullable=False)  # When to show this slide
    is_active = Column(Boolean, nullable=False, default=False, server_default="false")
    catalog_status = Column(Text, nullable=False, default="pending", server_default="pending")
    playlist_group = Column(Text, nullable=True)

    # Timestamps
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    # Relationships
    deck = relationship("PresentationDeck", back_populates="slides")

    def __repr__(self):
        return f"<PresentationSlide(id={self.id}, deck={self.deck_id}, slide_num={self.slide_number}, title='{self.title}')>"

    def to_dict(self) -> dict:
        """Convert model to dictionary."""
        return {
            "id": str(self.id) if self.id else None,
            "deck_id": str(self.deck_id) if self.deck_id else None,
            "slide_number": self.slide_number,
            "image_url": self.image_url,
            "title": self.title,
            "content_summary": self.content_summary,
            "key_points": self.key_points or [],
            "visual_description": self.visual_description,
            "topics": self.topics or [],
            "use_case": self.use_case,
            "is_active": self.is_active,
            "catalog_status": self.catalog_status,
            "playlist_group": self.playlist_group,
            "created_at": self.created_at.isoformat() if self.created_at else None
        }
