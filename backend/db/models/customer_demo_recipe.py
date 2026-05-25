"""Draft customer demo recipes and immutable recipe snapshots."""

from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKey, Integer, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from .base import Base


CUSTOMER_DEMO_RECIPE_STATUSES = (
    "draft",
    "pending_review",
    "approved",
    "verified",
    "active",
    "archived",
)


class CustomerDemoRecipeRecord(Base):
    """Org-scoped mutable recipe metadata for customer demo drafts."""

    __tablename__ = "customer_demo_recipe_records"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "recipe_key",
            name="uq_customer_demo_recipe_records_org_key",
        ),
        CheckConstraint(
            "status IN ('draft', 'pending_review', 'approved', 'verified', 'active', 'archived')",
            name="ck_customer_demo_recipe_records_status",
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
    updated_by_user_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )

    recipe_key = Column(Text, nullable=False)
    customer_key = Column(Text, nullable=False)
    display_name = Column(Text, nullable=False)
    status = Column(Text, nullable=False, default="draft")
    latest_version_number = Column(Integer, nullable=False, default=0)
    metadata_json = Column(JSONB, nullable=False, default=dict)

    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

    organization = relationship("Organization")
    created_by_user = relationship("User", foreign_keys=[created_by_user_id])
    updated_by_user = relationship("User", foreign_keys=[updated_by_user_id])
    versions = relationship(
        "CustomerDemoRecipeVersion",
        back_populates="recipe_record",
        cascade="all, delete-orphan",
        order_by="CustomerDemoRecipeVersion.version_number",
    )

    def to_dict(self) -> dict:
        return {
            "id": str(self.id) if self.id else None,
            "organization_id": str(self.organization_id) if self.organization_id else None,
            "created_by_user_id": str(self.created_by_user_id) if self.created_by_user_id else None,
            "updated_by_user_id": str(self.updated_by_user_id) if self.updated_by_user_id else None,
            "recipe_key": self.recipe_key,
            "customer_key": self.customer_key,
            "display_name": self.display_name,
            "status": self.status,
            "latest_version_number": self.latest_version_number,
            "metadata": self.metadata_json or {},
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }


class CustomerDemoRecipeVersion(Base):
    """Immutable JSON snapshot for one customer demo recipe draft version."""

    __tablename__ = "customer_demo_recipe_versions"
    __table_args__ = (
        UniqueConstraint(
            "recipe_record_id",
            "version_number",
            name="uq_customer_demo_recipe_versions_record_version",
        ),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    recipe_record_id = Column(
        UUID(as_uuid=True),
        ForeignKey("customer_demo_recipe_records.id", ondelete="CASCADE"),
        nullable=False,
    )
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

    version_number = Column(Integer, nullable=False)
    recipe_json = Column(JSONB, nullable=False)
    metadata_json = Column(JSONB, nullable=False, default=dict)
    source = Column(Text, nullable=True)
    change_summary = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    recipe_record = relationship("CustomerDemoRecipeRecord", back_populates="versions")
    organization = relationship("Organization")
    created_by_user = relationship("User")

    def to_dict(self) -> dict:
        return {
            "id": str(self.id) if self.id else None,
            "recipe_record_id": str(self.recipe_record_id) if self.recipe_record_id else None,
            "organization_id": str(self.organization_id) if self.organization_id else None,
            "created_by_user_id": str(self.created_by_user_id) if self.created_by_user_id else None,
            "version_number": self.version_number,
            "recipe": self.recipe_json or {},
            "metadata": self.metadata_json or {},
            "source": self.source,
            "change_summary": self.change_summary,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }
