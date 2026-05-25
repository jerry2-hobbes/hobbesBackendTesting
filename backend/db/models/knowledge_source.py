"""
Knowledge Source model for PostgreSQL database.
"""

from sqlalchemy import Column, String, Text, DateTime, ForeignKey, JSON, Float
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from .base import Base

class KnowledgeSource(Base):
    """Knowledge Source entity model."""
    
    __tablename__ = "knowledge_sources"
    
    # Primary key
    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    
    # Schema fields exactly as defined - Firestore compatible
    legacy_firestore_id = Column(Text, nullable=True, unique=True)  # For migration compatibility
    organization_id = Column(UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    created_by_user_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)  # Firestore uses userId
    name = Column(Text, nullable=False)
    source_url = Column(Text, nullable=True)
    type = Column(Text, nullable=False)  # website, file, document
    status = Column(Text, nullable=False, default='queued')  # queued, processing, ready, error
    ui_status = Column(Text, nullable=False, default='queued')  # queued, processing, synced, needsAttention
    #ui_error_message = Column(Text, nullable=True)
    crawler_service = Column(Text, nullable=True)  # lambda, kadoa, olostep
    crawler_session_id = Column(Text, nullable=True)
    weight = Column(Float, nullable=True, default=1.0)  # Weight for query prioritization, range 0-5
    
    # Content summary for page counts
    # content_summary = Column(JSON, nullable=True)  # { count: number, type: 'pages' }
    
    # Timestamps
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    
    # Relationships
    organization = relationship("Organization", back_populates="knowledge_sources")
    user = relationship("User", back_populates="created_knowledge_sources")
    processed_pages = relationship("ProcessedPage", back_populates="knowledge_source")
    
    def __repr__(self):
        return f"<KnowledgeSource(id={self.id}, name='{self.name}', type='{self.type}')>"
    
    def to_dict(self) -> dict:
        """Convert model to dictionary."""
        return {
            "id": str(self.id) if self.id else None,
            "legacy_firestore_id": self.legacy_firestore_id,
            "organizationId": str(self.organization_id) if self.organization_id else None,
            "userId": str(self.created_by_user_id) if self.created_by_user_id else None,
            "name": self.name,
            "source_url": self.source_url,
            "type": self.type,
            "status": self.status,
            "uiStatus": self.ui_status,
            #"uiErrorMessage": self.ui_error_message,
            "crawlerService": self.crawler_service,
            "crawlerSessionId": self.crawler_session_id,
            "weight": self.weight,
            #"metadata": self.metadata,
            #"contentSummary": self.content_summary,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None
        }
