"""
Organization model for PostgreSQL database.
"""

from sqlalchemy import Column, String, Text, DateTime, ForeignKey
from sqlalchemy.dialects.postgresql import UUID, JSON
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from .base import Base

class Organization(Base):
    """Organization entity model."""
    
    __tablename__ = "organizations"
    
    # Primary key
    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    
    # Schema fields exactly as defined
    legacy_firestore_id = Column(String, nullable=True, unique=True)
    name = Column(Text, nullable=False)
    company_url = Column(Text, nullable=True)
    logo_url = Column(Text, nullable=True)
    support_email = Column(Text, nullable=True)
    platform_resources = Column(JSON, nullable=True)
    timezone = Column(String(50), nullable=True, default="UTC")  # IANA timezone (e.g., "America/New_York")
    #company = Column(JSON, nullable=True)
    #hyperspell_api_key = Column(Text, nullable=True)
    #member_ids = Column(JSON, nullable=True)  # JSON array of member IDs
    created_by_user_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=True)
    
    # Timestamps
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    
    # Relationships
    company_profile = relationship("CompanyProfile", back_populates="organization", uselist=False)
    hyperspell_credential = relationship("HyperspellCredential", back_populates="organization", uselist=False)
    scraping_metadata = relationship("OrganizationScrapingMetadata", back_populates="organization", uselist=False)
    members = relationship("OrganizationMember", back_populates="organization")
    invitations = relationship("OrganizationInvitation", back_populates="organization")
    walkthroughs = relationship("Walkthrough", back_populates="organization")
    knowledge_sources = relationship("KnowledgeSource", back_populates="organization")
    session_recordings = relationship("SessionRecording", back_populates="organization")
    themes = relationship("Theme", back_populates="organization")
    created_by_user = relationship("User", back_populates="created_organizations")
    videos = relationship("OrganizationVideo", back_populates="organization")
    presentation_decks = relationship("PresentationDeck", back_populates="organization")
    sales_agent = relationship("SalesAgent", back_populates="organization", uselist=False)
    custom_domain = relationship("CustomDomain", back_populates="organization", uselist=False)
    pronunciation_library = relationship("OrganizationPronunciationLibrary", back_populates="organization", uselist=False)
    documentation_sources = relationship("OrganizationDocumentationSource", back_populates="organization")
    slack_integration = relationship("SlackIntegration", back_populates="organization", uselist=False)
    knowledge_assets = relationship("OrganizationKnowledgeAsset", back_populates="organization")
    interviewer_ingestion_batches = relationship(
        "OnboardingInterviewerIngestionBatch",
        back_populates="organization",
    )
    interviewer_knowledge_profiles = relationship(
        "OnboardingInterviewerKnowledgeProfile",
        back_populates="organization",
    )
    demo_recording_sessions = relationship(
        "DemoRecordingSession",
        back_populates="organization",
        cascade="all, delete-orphan",
    )

    def __repr__(self):
        return f"<Organization(id={self.id}, name='{self.name}')>"
    
    def to_dict(self) -> dict:
        """Convert model to dictionary."""
        return {
            "id": str(self.id) if self.id else None,
            "legacy_firestore_id": str(self.legacy_firestore_id) if self.legacy_firestore_id else None,
            "name": self.name,
            "company_url": self.company_url,
            "logo_url": self.logo_url,
            "support_email": self.support_email,
            "platform_resources": self.platform_resources,
            "timezone": self.timezone,
            #"company": self.company,
            #"hyperspell_api_key": self.hyperspell_api_key,
            #"member_ids": self.member_ids,
            "created_by_user_id": str(self.created_by_user_id) if self.created_by_user_id else None,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None
        }  
