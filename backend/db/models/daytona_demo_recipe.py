"""Stored launch recipes for repeatable Daytona-backed product demos."""

from sqlalchemy import Column, DateTime, ForeignKey, Text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from .base import Base


class DaytonaDemoRecipe(Base):
    """Customer repo launch recipe verified during onboarding."""

    __tablename__ = "daytona_demo_recipes"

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

    name = Column(Text, nullable=False)
    repo_provider = Column(Text, nullable=False, default="github")
    repo_url = Column(Text, nullable=False)
    repo_full_name = Column(Text, nullable=True)
    github_installation_id = Column(Text, nullable=True)
    github_repository_id = Column(Text, nullable=True)
    branch = Column(Text, nullable=True)
    root_dir = Column(Text, nullable=True)
    package_manager = Column(Text, nullable=False, default="npm")

    config_json = Column(JSONB, nullable=False)
    env_template_json = Column(JSONB, nullable=False, default=dict)
    demo_json = Column(JSONB, nullable=False, default=dict)
    metadata_json = Column(JSONB, nullable=False, default=dict)

    status = Column(Text, nullable=False, default="draft")
    last_verified_at = Column(DateTime(timezone=True), nullable=True)
    verified_commit_sha = Column(Text, nullable=True)
    verified_branch = Column(Text, nullable=True)
    last_sandbox_id = Column(Text, nullable=True)
    last_preview_url = Column(Text, nullable=True)
    last_launch_metadata_json = Column(JSONB, nullable=True)
    last_error = Column(Text, nullable=True)

    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

    organization = relationship("Organization")
    created_by_user = relationship("User")

    def to_dict(self) -> dict:
        return {
            "id": str(self.id) if self.id else None,
            "organization_id": str(self.organization_id) if self.organization_id else None,
            "created_by_user_id": str(self.created_by_user_id) if self.created_by_user_id else None,
            "name": self.name,
            "repo_provider": self.repo_provider,
            "repo_url": self.repo_url,
            "repo_full_name": self.repo_full_name,
            "github_installation_id": self.github_installation_id,
            "github_repository_id": self.github_repository_id,
            "branch": self.branch,
            "root_dir": self.root_dir,
            "package_manager": self.package_manager,
            "config": self.config_json or {},
            "env_template": self.env_template_json or {},
            "demo": self.demo_json or {},
            "metadata": self.metadata_json or {},
            "status": self.status,
            "last_verified_at": self.last_verified_at.isoformat() if self.last_verified_at else None,
            "verified_commit_sha": self.verified_commit_sha,
            "verified_branch": self.verified_branch,
            "last_sandbox_id": self.last_sandbox_id,
            "last_preview_url": self.last_preview_url,
            "last_launch_metadata": self.last_launch_metadata_json,
            "last_error": self.last_error,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
