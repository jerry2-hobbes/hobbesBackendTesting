"""
PostgreSQL-backed call session repository for cross-task session sharing.

Implements the same PhoneCallSessionRepository protocol as the in-memory
version so that the API and orchestration layers require no interface changes.
"""
from __future__ import annotations

import json
import logging
from typing import Optional
from uuid import UUID

from sqlalchemy import select

from db.models.sales_demo_session import SalesDemoSessionModel
from db.postgres.postgres_session import get_postgres_session
from voice_pipeline.core.models import PhoneCallSession

logger = logging.getLogger(__name__)


class PostgresCallSessionRepository:
    """Production repository storing call sessions in PostgreSQL."""

    @staticmethod
    def _session_to_jsonb(session: PhoneCallSession) -> dict:
        """Serialize session to a JSON-safe dict for JSONB storage.

        Pydantic's .dict() leaves UUID/datetime as Python objects which
        are not JSON-serializable.  Round-tripping through .json() ensures
        everything is converted to primitive types.
        """
        return json.loads(session.json())

    async def create_session(self, session: PhoneCallSession) -> PhoneCallSession:
        async with get_postgres_session() as db:
            row = SalesDemoSessionModel(
                call_id=session.call_id,
                session_data=self._session_to_jsonb(session),
            )
            db.add(row)
            await db.commit()
        return session

    async def get_by_call_id(self, call_id: UUID) -> Optional[PhoneCallSession]:
        async with get_postgres_session() as db:
            result = await db.execute(
                select(SalesDemoSessionModel).where(
                    SalesDemoSessionModel.call_id == call_id
                )
            )
            row = result.scalar_one_or_none()
            if row is None:
                return None
            return PhoneCallSession.parse_obj(row.session_data)

    async def update_session(self, session: PhoneCallSession) -> PhoneCallSession:
        async with get_postgres_session() as db:
            result = await db.execute(
                select(SalesDemoSessionModel).where(
                    SalesDemoSessionModel.call_id == session.call_id
                )
            )
            row = result.scalar_one_or_none()
            if row is None:
                raise KeyError(f"Session {session.call_id} not found")
            row.session_data = self._session_to_jsonb(session)
            await db.commit()
        return session
