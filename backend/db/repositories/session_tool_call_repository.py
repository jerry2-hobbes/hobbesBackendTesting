"""
SessionToolCall repository with tool-call-specific operations.
"""

from typing import List, Optional, Dict, Any
from sqlalchemy import select, func, update

from .base_repository import BaseRepository
from ..models.session_tool_call import SessionToolCall


class SessionToolCallRepository(BaseRepository[SessionToolCall]):
    """Repository for SessionToolCall operations."""

    _VALID_STATUSES = {"success", "error"}
    _LOCK_KEY_PREFIX = "session_tool_calls"

    def __init__(self, session):
        super().__init__(session, SessionToolCall)

    async def get_by_session_id_ordered(
        self, session_id: str, status: Optional[str] = None
    ) -> List[SessionToolCall]:
        """Get all tool calls for a session ordered by sequence ASC.

        Args:
            session_id: Session recording UUID.
            status: Optional filter (e.g. "success" to exclude errors).

        Returns:
            List of SessionToolCall ordered by sequence.
        """
        stmt = select(SessionToolCall).where(
            SessionToolCall.session_recording_id == session_id
        )
        if status:
            stmt = stmt.where(SessionToolCall.status == status)
        stmt = stmt.order_by(SessionToolCall.sequence.asc())

        result = await self.session.execute(stmt)
        return result.scalars().all()

    async def add_tool_call(
        self, session_id: Optional[str], call_id: str, tool_call_data: Dict[str, Any]
    ) -> SessionToolCall:
        """Add a new tool call record.

        Auto-assigns the next sequence number scoped to the call_id.

        Args:
            session_id: Session recording UUID (may be None).
            call_id: Phone call UUID (always available).
            tool_call_data: Dict with keys matching SessionToolCall columns
                (tool_name, status, error_code, duration_ms, inputs_json,
                 outputs_json, metadata_json).

        Returns:
            The created SessionToolCall.
        """
        tool_name = (tool_call_data.get("tool_name") or "").strip()
        if not tool_name:
            raise ValueError("tool_name cannot be empty")

        status = (tool_call_data.get("status") or "success").strip().lower()
        if status not in self._VALID_STATUSES:
            raise ValueError(f"Invalid status: {status}")

        duration_ms = tool_call_data.get("duration_ms")
        if duration_ms is not None and int(duration_ms) < 0:
            raise ValueError("duration_ms cannot be negative")

        # Serialize all sequence/backfill operations for this call_id.
        await self._acquire_call_lock(call_id)

        # If we now have a session_recording_id, attach any early tool calls
        # created with only call_id so they appear in session-scoped reads.
        if session_id:
            await self.attach_session_to_call_records(session_id=session_id, call_id=call_id)

        # Determine next sequence number for this call.
        # This avoids transition races while session_recording_id is being attached.
        stmt = select(
            func.coalesce(func.max(SessionToolCall.sequence), 0) + 1
        ).where(SessionToolCall.call_id == call_id)

        result = await self.session.execute(stmt)
        next_sequence = result.scalar()

        tool_call = SessionToolCall(
            session_recording_id=session_id,
            call_id=call_id,
            tool_name=tool_name,
            status=status,
            error_code=tool_call_data.get("error_code"),
            duration_ms=int(duration_ms) if duration_ms is not None else None,
            inputs_json=tool_call_data.get("inputs_json"),
            outputs_json=tool_call_data.get("outputs_json"),
            metadata_json=tool_call_data.get("metadata_json"),
            sequence=next_sequence,
        )

        created = await self.create(tool_call)
        return created

    async def attach_session_to_call_records(self, session_id: str, call_id: str) -> None:
        """Backfill session_recording_id onto early tool calls for the same call_id."""
        await self._acquire_call_lock(call_id)
        await self.session.execute(
            update(SessionToolCall)
            .where(
                SessionToolCall.call_id == call_id,
                SessionToolCall.session_recording_id.is_(None),
            )
            .values(session_recording_id=session_id)
        )

    async def _acquire_call_lock(self, call_id: str) -> None:
        """Acquire a transaction-scoped advisory lock for a call_id."""
        await self.session.execute(
            select(
                func.pg_advisory_xact_lock(
                    func.hashtext(f"{self._LOCK_KEY_PREFIX}:{call_id}")
                )
            )
        )
