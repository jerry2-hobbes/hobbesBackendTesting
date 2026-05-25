"""
Sales demo session model for shared state across ECS tasks.

Stores the full PhoneCallSession Pydantic model as JSONB so that any task
can look up session state without relying on in-memory storage.
"""

from sqlalchemy import Column, DateTime
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.sql import func

from .base import Base


class SalesDemoSessionModel(Base):
    """Persistent sales demo session backed by PostgreSQL."""

    __tablename__ = "sales_demo_sessions"

    call_id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    session_data = Column(JSONB, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    def __repr__(self):
        return f"<SalesDemoSessionModel(call_id={self.call_id})>"
