from __future__ import annotations

"""
Call session repository abstractions.
"""

from typing import Optional, Protocol
from uuid import UUID

from voice_pipeline.core.models import PhoneCallSession


class PhoneCallSessionRepository(Protocol):
    """Interface for storing and retrieving browser call sessions."""

    async def create_session(self, session: PhoneCallSession) -> PhoneCallSession: ...

    async def get_by_call_id(self, call_id: UUID) -> Optional[PhoneCallSession]: ...

    async def update_session(self, session: PhoneCallSession) -> PhoneCallSession: ...
