"""
SessionDiagnostics repository with diagnostics operations.
"""

from typing import Optional, Dict, Any
from sqlalchemy import select
from ..models.session_diagnostics import SessionDiagnostics


class SessionDiagnosticsRepository:
    """Repository for SessionDiagnostics operations."""

    def __init__(self, session):
        self.session = session

    async def get_by_session_id(self, session_id: str) -> Optional[SessionDiagnostics]:
        """Get diagnostics for a session."""
        result = await self.session.execute(
            select(SessionDiagnostics).where(SessionDiagnostics.session_recording_id == session_id)
        )
        return result.scalar_one_or_none()

    async def find_one(self, filters: Dict[str, Any]) -> Optional[SessionDiagnostics]:
        """Find a diagnostics row by simple equality filters."""
        query = select(SessionDiagnostics)
        for field, value in filters.items():
            column = getattr(SessionDiagnostics, field, None)
            if column is None:
                raise AttributeError(f"SessionDiagnostics has no column '{field}'")
            query = query.where(column == value)

        result = await self.session.execute(query)
        return result.scalar_one_or_none()

    async def create_or_update(
        self,
        session_id: str,
        organization_id: str,
        diagnostics_data: Dict[str, Any],
    ) -> SessionDiagnostics:
        """Create or update diagnostics for a session."""
        existing = await self.get_by_session_id(session_id)
        if existing:
            for field, value in diagnostics_data.items():
                if hasattr(existing, field) and value is not None:
                    setattr(existing, field, value)
            await self.session.commit()
            await self.session.refresh(existing)
            return existing

        diagnostics = SessionDiagnostics(
            session_recording_id=session_id,
            organization_id=organization_id,
            **diagnostics_data,
        )
        self.session.add(diagnostics)
        await self.session.commit()
        await self.session.refresh(diagnostics)
        return diagnostics
