"""
Processed Page model for PostgreSQL database - Firestore compatible.
"""

from sqlalchemy import Column, String, Text, DateTime, ForeignKey
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from .base import Base

class ProcessedPage(Base):
    """Processed Page entity model - stores crawled page content."""
    
    __tablename__ = "processed_pages"
    
    # Primary key
    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    
    # Foreign key to knowledge source (parent)
    knowledge_source_id = Column(UUID(as_uuid=True), ForeignKey("knowledge_sources.id", ondelete="CASCADE"), nullable=False)
    
    # Firestore-compatible fields
    crawler_page_id = Column(Text, nullable=False)  # Kadoa page ID or Olostep retrieve_id
    original_url = Column(Text, nullable=False)
    title = Column(Text, nullable=True)
    cleaned_html_content = Column(Text, nullable=True)
    ai_content = Column(Text, nullable=True)
    
    # Crawler metadata
    crawler_type = Column(Text, nullable=False)  # kadoa, olostep
    parent_crawler_session_id = Column(Text, nullable=False)
    
    # Readability metadata (optional)
    language = Column(Text, nullable=True)
    byline = Column(Text, nullable=True)
    site_name = Column(Text, nullable=True)
    
    # Timestamps
    processed_at = Column(DateTime(timezone=True), server_default=func.now())
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    
    # Relationships
    knowledge_source = relationship("KnowledgeSource", back_populates="processed_pages")
    
    def __repr__(self):
        return f"<ProcessedPage(id={self.id}, title='{self.title}', url='{self.original_url}')>"
    
    def to_dict(self) -> dict:
        """Convert model to dictionary."""
        return {
            "id": str(self.id) if self.id else None,
            "knowledgeSourceId": str(self.knowledge_source_id) if self.knowledge_source_id else None,
            "crawlerPageId": self.crawler_page_id,
            "originalUrl": self.original_url,
            "title": self.title,
            "cleanedHtmlContent": self.cleaned_html_content,
            "aiContent": self.ai_content,
            "crawlerType": self.crawler_type,
            "parentCrawlerSessionId": self.parent_crawler_session_id,
            "language": self.language,
            "byline": self.byline,
            "siteName": self.site_name,
            "processedAt": self.processed_at.isoformat() if self.processed_at else None,
            "created_at": self.created_at.isoformat() if self.created_at else None
        }
