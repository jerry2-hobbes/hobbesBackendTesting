"""
Repository helpers for prompt version metadata.
"""

from __future__ import annotations

from typing import Any, Optional
from uuid import UUID

from sqlalchemy import Select, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.sql import func

from .base_repository import BaseRepository
from ..models.prompt_version_metadata import PromptVersionMetadata


class PromptVersionMetadataRepository(BaseRepository[PromptVersionMetadata]):
    """Repository for canonical prompt version metadata."""

    def __init__(self, session):
        super().__init__(session, PromptVersionMetadata)

    @staticmethod
    def _coerce_uuid(value: str | UUID | None) -> str | UUID | None:
        if isinstance(value, str):
            try:
                return UUID(value)
            except ValueError:
                return value
        return value

    async def upsert_metadata(
        self,
        *,
        organization_id: str | UUID,
        prompt_name: str,
        version: int,
        created_by_user_id: str | UUID | None = None,
        created_by: Optional[str] = None,
        summary: Optional[str] = None,
        full_summary: Optional[str] = None,
        source_type: Optional[str] = None,
        optimization_run_id: str | UUID | None = None,
    ) -> PromptVersionMetadata:
        coerced_created_by_user_id = self._coerce_uuid(created_by_user_id)
        coerced_optimization_run_id = self._coerce_uuid(optimization_run_id)
        values: dict[str, Any] = {
            "organization_id": self._coerce_uuid(organization_id),
            "prompt_name": prompt_name,
            "version": version,
            "created_by_user_id": coerced_created_by_user_id,
            "created_by": created_by,
            "summary": summary,
            "full_summary": full_summary,
            "source_type": source_type,
            "optimization_run_id": coerced_optimization_run_id,
        }

        stmt = (
            insert(self.model_class)
            .values(**values)
            .on_conflict_do_update(
                index_elements=[
                    self.model_class.organization_id,
                    self.model_class.prompt_name,
                    self.model_class.version,
                ],
                set_={
                    "created_by_user_id": coerced_created_by_user_id,
                    "created_by": created_by,
                    "summary": summary,
                    "full_summary": full_summary,
                    "source_type": source_type,
                    "optimization_run_id": coerced_optimization_run_id,
                    "updated_at": func.now(),
                },
            )
            .returning(self.model_class)
        )
        result = await self.session.execute(stmt)
        await self.session.flush()
        return result.scalar_one()

    async def get_by_prompt_versions(
        self,
        *,
        organization_id: str | UUID,
        prompt_name: str,
        versions: list[int],
    ) -> list[PromptVersionMetadata]:
        if not versions:
            return []

        stmt: Select[tuple[PromptVersionMetadata]] = (
            select(self.model_class)
            .where(self.model_class.organization_id == self._coerce_uuid(organization_id))
            .where(self.model_class.prompt_name == prompt_name)
            .where(self.model_class.version.in_(versions))
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())
