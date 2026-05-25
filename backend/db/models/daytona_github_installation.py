"""GitHub App installations available for Daytona repo demos."""

from sqlalchemy import Column, DateTime, ForeignKey, Text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from .base import Base


class DaytonaGithubInstallation(Base):
    """Organization-scoped GitHub App installation metadata."""

    __tablename__ = "daytona_github_installations"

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

    installation_id = Column(Text, nullable=False)
    account_login = Column(Text, nullable=True)
    account_type = Column(Text, nullable=True)
    account_id = Column(Text, nullable=True)
    repository_selection = Column(Text, nullable=True)
    permissions_json = Column(JSONB, nullable=False, default=dict)
    metadata_json = Column(JSONB, nullable=False, default=dict)

    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

    organization = relationship("Organization")
    created_by_user = relationship("User")

    def to_dict(self) -> dict:
        return {
            "id": str(self.id) if self.id else None,
            "organization_id": str(self.organization_id) if self.organization_id else None,
            "created_by_user_id": str(self.created_by_user_id) if self.created_by_user_id else None,
            "installation_id": self.installation_id,
            "account_login": self.account_login,
            "account_type": self.account_type,
            "account_id": self.account_id,
            "repository_selection": self.repository_selection,
            "permissions": self.permissions_json or {},
            "metadata": self.metadata_json or {},
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
