"""Service layer for customer demo recipe draft persistence.

This intentionally stores recipe metadata and draft JSON snapshots only. The
runtime launch path still resolves registered recipes from code.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, AsyncIterator
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from db.models.customer_demo_recipe import CustomerDemoRecipeRecord, CustomerDemoRecipeVersion
from db.postgres.postgres_session import get_postgres_session
from db.repositories.customer_demo_recipe_repository import CustomerDemoRecipeRepository


@dataclass(frozen=True)
class CustomerDemoRecipeDraftResult:
    """Result returned when a draft write may also create a version snapshot."""

    record: CustomerDemoRecipeRecord
    version: CustomerDemoRecipeVersion | None = None


class CustomerDemoRecipePersistenceService:
    """Coordinates customer demo recipe draft metadata and version snapshots."""

    def __init__(self, repository_factory=CustomerDemoRecipeRepository):
        self.repository_factory = repository_factory

    async def create_draft(
        self,
        *,
        organization_id: str | UUID,
        recipe_key: str,
        customer_key: str,
        display_name: str,
        status: str = "draft",
        metadata: dict[str, Any] | None = None,
        recipe: BaseModel | dict[str, Any] | None = None,
        version_metadata: dict[str, Any] | None = None,
        source: str | None = None,
        change_summary: str | None = None,
        created_by_user_id: str | UUID | None = None,
        session: AsyncSession | None = None,
    ) -> CustomerDemoRecipeDraftResult:
        owns_session = session is None
        async with self._session_scope(session) as active_session:
            try:
                repo = self.repository_factory(active_session)
                record = await repo.create_draft(
                    organization_id=organization_id,
                    recipe_key=recipe_key,
                    customer_key=customer_key,
                    display_name=display_name,
                    status=status,
                    metadata=metadata,
                    created_by_user_id=created_by_user_id,
                )
                version = None
                if recipe is not None:
                    version = await repo.create_version(
                        record,
                        recipe=self._recipe_payload(recipe),
                        metadata=version_metadata,
                        source=source,
                        change_summary=change_summary,
                        created_by_user_id=created_by_user_id,
                    )
                if owns_session:
                    await active_session.commit()
                return CustomerDemoRecipeDraftResult(record=record, version=version)
            except Exception:
                if owns_session:
                    await active_session.rollback()
                raise

    async def save_draft(
        self,
        *,
        organization_id: str | UUID,
        recipe_key: str,
        customer_key: str,
        display_name: str,
        status: str = "draft",
        metadata: dict[str, Any] | None = None,
        recipe: BaseModel | dict[str, Any] | None = None,
        version_metadata: dict[str, Any] | None = None,
        source: str | None = None,
        change_summary: str | None = None,
        updated_by_user_id: str | UUID | None = None,
        session: AsyncSession | None = None,
    ) -> CustomerDemoRecipeDraftResult:
        """Create or update mutable draft metadata, optionally adding a snapshot."""
        owns_session = session is None
        async with self._session_scope(session) as active_session:
            try:
                repo = self.repository_factory(active_session)
                record = await repo.get_by_key_for_org(
                    organization_id=organization_id,
                    recipe_key=recipe_key,
                )
                if record is None:
                    record = await repo.create_draft(
                        organization_id=organization_id,
                        recipe_key=recipe_key,
                        customer_key=customer_key,
                        display_name=display_name,
                        status=status,
                        metadata=metadata,
                        created_by_user_id=updated_by_user_id,
                    )
                else:
                    record = await repo.update_draft_metadata(
                        record,
                        customer_key=customer_key,
                        display_name=display_name,
                        status=status,
                        metadata=metadata,
                        updated_by_user_id=updated_by_user_id,
                    )

                version = None
                if recipe is not None:
                    version = await repo.create_version(
                        record,
                        recipe=self._recipe_payload(recipe),
                        metadata=version_metadata,
                        source=source,
                        change_summary=change_summary,
                        created_by_user_id=updated_by_user_id,
                    )
                if owns_session:
                    await active_session.commit()
                return CustomerDemoRecipeDraftResult(record=record, version=version)
            except Exception:
                if owns_session:
                    await active_session.rollback()
                raise

    async def update_draft_metadata(
        self,
        *,
        organization_id: str | UUID,
        recipe_record_id: str | UUID,
        customer_key: str | None = None,
        display_name: str | None = None,
        status: str | None = None,
        metadata: dict[str, Any] | None = None,
        updated_by_user_id: str | UUID | None = None,
        session: AsyncSession | None = None,
    ) -> CustomerDemoRecipeRecord | None:
        owns_session = session is None
        async with self._session_scope(session) as active_session:
            try:
                repo = self.repository_factory(active_session)
                record = await repo.get_for_org(
                    recipe_record_id=recipe_record_id,
                    organization_id=organization_id,
                )
                if record is None:
                    return None
                updated = await repo.update_draft_metadata(
                    record,
                    customer_key=customer_key,
                    display_name=display_name,
                    status=status,
                    metadata=metadata,
                    updated_by_user_id=updated_by_user_id,
                )
                if owns_session:
                    await active_session.commit()
                return updated
            except Exception:
                if owns_session:
                    await active_session.rollback()
                raise

    async def create_version(
        self,
        *,
        organization_id: str | UUID,
        recipe_record_id: str | UUID,
        recipe: BaseModel | dict[str, Any],
        metadata: dict[str, Any] | None = None,
        source: str | None = None,
        change_summary: str | None = None,
        created_by_user_id: str | UUID | None = None,
        session: AsyncSession | None = None,
    ) -> CustomerDemoRecipeVersion | None:
        owns_session = session is None
        async with self._session_scope(session) as active_session:
            try:
                repo = self.repository_factory(active_session)
                record = await repo.get_for_org(
                    recipe_record_id=recipe_record_id,
                    organization_id=organization_id,
                )
                if record is None:
                    return None
                version = await repo.create_version(
                    record,
                    recipe=self._recipe_payload(recipe),
                    metadata=metadata,
                    source=source,
                    change_summary=change_summary,
                    created_by_user_id=created_by_user_id,
                )
                if owns_session:
                    await active_session.commit()
                return version
            except Exception:
                if owns_session:
                    await active_session.rollback()
                raise

    async def list_drafts(
        self,
        *,
        organization_id: str | UUID,
        session: AsyncSession | None = None,
    ) -> list[CustomerDemoRecipeRecord]:
        async with self._session_scope(session) as active_session:
            repo = self.repository_factory(active_session)
            return await repo.list_for_org(organization_id)

    async def list_versions(
        self,
        *,
        organization_id: str | UUID,
        recipe_record_id: str | UUID,
        session: AsyncSession | None = None,
    ) -> list[CustomerDemoRecipeVersion]:
        async with self._session_scope(session) as active_session:
            repo = self.repository_factory(active_session)
            record = await repo.get_for_org(
                recipe_record_id=recipe_record_id,
                organization_id=organization_id,
            )
            if record is None:
                return []
            return await repo.list_versions(record)

    @staticmethod
    def _recipe_payload(recipe: BaseModel | dict[str, Any]) -> dict[str, Any]:
        if isinstance(recipe, BaseModel):
            return recipe.model_dump(mode="json")
        return deepcopy(recipe)

    @asynccontextmanager
    async def _session_scope(
        self,
        session: AsyncSession | None,
    ) -> AsyncIterator[AsyncSession]:
        if session is not None:
            yield session
            return

        async with get_postgres_session() as new_session:
            yield new_session
