"""
Canonical metadata stored for org-scoped Langfuse prompt versions.
"""

from sqlalchemy import Column, DateTime, ForeignKey, Integer, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from .base import Base


class PromptVersionMetadata(Base):
    """Stored metadata for a specific org prompt version."""

    __tablename__ = "prompt_version_metadata"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "prompt_name",
            "version",
            name="uq_prompt_version_metadata_org_prompt_version",
        ),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    organization_id = Column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    created_by_user_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    prompt_name = Column(Text, nullable=False)
    version = Column(Integer, nullable=False)
    created_by = Column(Text, nullable=True)
    summary = Column(Text, nullable=True)
    full_summary = Column(Text, nullable=True)
    source_type = Column(Text, nullable=True)
    optimization_run_id = Column(UUID(as_uuid=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    organization = relationship("Organization")
    created_by_user = relationship("User")

    def to_dict(self) -> dict:
        return {
            "id": str(self.id) if self.id else None,
            "organization_id": str(self.organization_id) if self.organization_id else None,
            "created_by_user_id": str(self.created_by_user_id) if self.created_by_user_id else None,
            "prompt_name": self.prompt_name,
            "version": self.version,
            "created_by": self.created_by,
            "summary": self.summary,
            "full_summary": self.full_summary,
            "source_type": self.source_type,
            "optimization_run_id": str(self.optimization_run_id) if self.optimization_run_id else None,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
