"""
Ask Hobbes History model for persisting conversation queries across sessions.
"""

from sqlalchemy import Column, Text, DateTime, ForeignKey, Integer
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from .base import Base


class AskHobbesHistory(Base):
    """Persisted Ask Hobbes Q&A entry."""

    __tablename__ = "ask_hobbes_history"

    # Primary key
    id = Column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())

    # Organization scope
    organization_id = Column(UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True)

    # User who submitted the query
    user_id = Column(UUID(as_uuid=True), nullable=False)

    # Query and response
    chat_id = Column(UUID(as_uuid=True), ForeignKey("ask_hobbes_chats.id", ondelete="CASCADE"), nullable=False, index=True)
    turn_index = Column(Integer, nullable=False)
    prompt = Column(Text, nullable=False)
    response_content = Column(Text, nullable=True)
    evidence = Column(JSONB, nullable=True)

    # Timestamps
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    chat = relationship("AskHobbesChat", back_populates="turns")

    def __repr__(self):
        return f"<AskHobbesHistory(id={self.id}, org={self.organization_id}, prompt='{(self.prompt or '')[:40]}...')>"
