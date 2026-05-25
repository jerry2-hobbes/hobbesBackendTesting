"""Durable Daytona sandbox run records for repo-demo orchestration."""

from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKey, Text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from .base import Base


class DaytonaSandboxRun(Base):
    """Tracks one agent, verification, or customer-facing Daytona sandbox run."""

    __tablename__ = "daytona_sandbox_runs"

    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    organization_id = Column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    recipe_id = Column(
        UUID(as_uuid=True),
        ForeignKey("daytona_demo_recipes.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_by_user_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )

    run_type = Column(Text, nullable=False)
    status = Column(Text, nullable=False, default="queued")
    candidate_id = Column(Text, nullable=True)
    repo_index_id = Column(Text, nullable=True)
    repo_url = Column(Text, nullable=True)
    sandbox_id = Column(Text, nullable=True)
    daytona_region = Column(Text, nullable=True)
    preview_url = Column(Text, nullable=True)

    preview_urls_json = Column(JSONB, nullable=False, default=list)
    launch_plan_json = Column(JSONB, nullable=False, default=dict)
    checks_json = Column(JSONB, nullable=False, default=list)
    failure_bundle_json = Column(JSONB, nullable=True)
    metadata_json = Column(JSONB, nullable=False, default=dict)

    started_at = Column(DateTime(timezone=True), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)
    expires_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

    organization = relationship("Organization")
    recipe = relationship("DaytonaDemoRecipe")
    created_by_user = relationship("User")

    __table_args__ = (
        CheckConstraint(
            "run_type IN ('agent', 'verification', 'demo')",
            name="daytona_sandbox_runs_run_type_check",
        ),
        CheckConstraint(
            "status IN ('queued', 'creating', 'running', 'passed', 'failed', 'stopped', 'expired', 'deleted')",
            name="daytona_sandbox_runs_status_check",
        ),
    )

    def to_dict(self) -> dict:
        return {
            "id": str(self.id) if self.id else None,
            "organization_id": str(self.organization_id) if self.organization_id else None,
            "recipe_id": str(self.recipe_id) if self.recipe_id else None,
            "created_by_user_id": str(self.created_by_user_id) if self.created_by_user_id else None,
            "run_type": self.run_type,
            "status": self.status,
            "candidate_id": self.candidate_id,
            "repo_index_id": self.repo_index_id,
            "repo_url": self.repo_url,
            "sandbox_id": self.sandbox_id,
            "daytona_region": self.daytona_region,
            "preview_url": self.preview_url,
            "preview_urls": self.preview_urls_json or [],
            "launch_plan": self.launch_plan_json or {},
            "checks": self.checks_json or [],
            "failure_bundle": self.failure_bundle_json,
            "metadata": self.metadata_json or {},
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "completed_at": self.completed_at.isoformat() if self.completed_at else None,
            "expires_at": self.expires_at.isoformat() if self.expires_at else None,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
