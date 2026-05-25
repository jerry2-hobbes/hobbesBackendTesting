"""Repository helpers for customer demo recipe draft persistence."""

from __future__ import annotations

from copy import deepcopy
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.sql import func

from .base_repository import BaseRepository
from ..models.customer_demo_recipe import (
    CUSTOMER_DEMO_RECIPE_STATUSES,
    CustomerDemoRecipeRecord,
    CustomerDemoRecipeVersion,
)


class CustomerDemoRecipeRepository(BaseRepository[CustomerDemoRecipeRecord]):
    """Org-scoped metadata and version storage for customer demo drafts."""

    valid_statuses = frozenset(CUSTOMER_DEMO_RECIPE_STATUSES)

    def __init__(self, session):
        super().__init__(session, CustomerDemoRecipeRecord)

    @staticmethod
    def _coerce_uuid(value: str | UUID | None) -> str | UUID | None:
        if isinstance(value, str):
            try:
                return UUID(value)
            except ValueError:
                return value
        return value

    @classmethod
    def _validate_status(cls, status: str) -> str:
        normalized = (status or "").strip()
        if normalized not in cls.valid_statuses:
            known = ", ".join(sorted(cls.valid_statuses))
            raise ValueError(f"Unknown customer demo recipe status '{status}'. Expected one of: {known}.")
        return normalized

    @staticmethod
    def _required_text(value: str, field: str, *, lowercase: bool = False) -> str:
        normalized = (value or "").strip()
        if not normalized:
            raise ValueError(f"{field} is required.")
        return normalized.lower() if lowercase else normalized

    async def create_draft(
        self,
        *,
        organization_id: str | UUID,
        recipe_key: str,
        customer_key: str,
        display_name: str,
        status: str = "draft",
        metadata: dict[str, Any] | None = None,
        created_by_user_id: str | UUID | None = None,
    ) -> CustomerDemoRecipeRecord:
        record = CustomerDemoRecipeRecord(
            organization_id=self._coerce_uuid(organization_id),
            created_by_user_id=self._coerce_uuid(created_by_user_id),
            updated_by_user_id=self._coerce_uuid(created_by_user_id),
            recipe_key=self._required_text(recipe_key, "recipe_key", lowercase=True),
            customer_key=self._required_text(customer_key, "customer_key"),
            display_name=self._required_text(display_name, "display_name"),
            status=self._validate_status(status),
            latest_version_number=0,
            metadata_json=deepcopy(metadata or {}),
        )
        self.session.add(record)
        await self.session.flush()
        await self.session.refresh(record)
        return record

    async def list_for_org(self, organization_id: str | UUID) -> list[CustomerDemoRecipeRecord]:
        result = await self.session.execute(
            select(self.model_class)
            .where(self.model_class.organization_id == self._coerce_uuid(organization_id))
            .order_by(self.model_class.updated_at.desc())
        )
        return list(result.scalars().all())

    async def get_for_org(
        self,
        *,
        recipe_record_id: str | UUID,
        organization_id: str | UUID,
    ) -> CustomerDemoRecipeRecord | None:
        result = await self.session.execute(
            select(self.model_class)
            .where(self.model_class.id == self._coerce_uuid(recipe_record_id))
            .where(self.model_class.organization_id == self._coerce_uuid(organization_id))
        )
        return result.scalar_one_or_none()

    async def get_by_key_for_org(
        self,
        *,
        organization_id: str | UUID,
        recipe_key: str,
    ) -> CustomerDemoRecipeRecord | None:
        result = await self.session.execute(
            select(self.model_class)
            .where(self.model_class.organization_id == self._coerce_uuid(organization_id))
            .where(self.model_class.recipe_key == self._required_text(recipe_key, "recipe_key", lowercase=True))
        )
        return result.scalar_one_or_none()

    async def update_draft_metadata(
        self,
        record: CustomerDemoRecipeRecord,
        *,
        customer_key: str | None = None,
        display_name: str | None = None,
        status: str | None = None,
        metadata: dict[str, Any] | None = None,
        updated_by_user_id: str | UUID | None = None,
    ) -> CustomerDemoRecipeRecord:
        if customer_key is not None:
            record.customer_key = self._required_text(customer_key, "customer_key")
        if display_name is not None:
            record.display_name = self._required_text(display_name, "display_name")
        if status is not None:
            record.status = self._validate_status(status)
        if metadata is not None:
            record.metadata_json = deepcopy(metadata)
        if updated_by_user_id is not None:
            record.updated_by_user_id = self._coerce_uuid(updated_by_user_id)

        await self.session.flush()
        await self.session.refresh(record)
        return record

    async def update_status(
        self,
        record: CustomerDemoRecipeRecord,
        *,
        status: str,
        updated_by_user_id: str | UUID | None = None,
    ) -> CustomerDemoRecipeRecord:
        return await self.update_draft_metadata(
            record,
            status=status,
            updated_by_user_id=updated_by_user_id,
        )

    async def create_version(
        self,
        record: CustomerDemoRecipeRecord,
        *,
        recipe: dict[str, Any],
        metadata: dict[str, Any] | None = None,
        source: str | None = None,
        change_summary: str | None = None,
        created_by_user_id: str | UUID | None = None,
    ) -> CustomerDemoRecipeVersion:
        result = await self.session.execute(
            select(func.coalesce(func.max(CustomerDemoRecipeVersion.version_number), 0)).where(
                CustomerDemoRecipeVersion.recipe_record_id == record.id
            )
        )
        next_version_number = int(result.scalar_one()) + 1
        version = CustomerDemoRecipeVersion(
            recipe_record_id=record.id,
            organization_id=record.organization_id,
            created_by_user_id=self._coerce_uuid(created_by_user_id),
            version_number=next_version_number,
            recipe_json=deepcopy(recipe),
            metadata_json=deepcopy(metadata or {}),
            source=(source or "").strip() or None,
            change_summary=(change_summary or "").strip() or None,
        )
        record.latest_version_number = next_version_number
        if created_by_user_id is not None:
            record.updated_by_user_id = self._coerce_uuid(created_by_user_id)

        self.session.add(version)
        await self.session.flush()
        await self.session.refresh(version)
        await self.session.refresh(record)
        return version

    async def list_versions(self, record: CustomerDemoRecipeRecord) -> list[CustomerDemoRecipeVersion]:
        result = await self.session.execute(
            select(CustomerDemoRecipeVersion)
            .where(CustomerDemoRecipeVersion.recipe_record_id == record.id)
            .order_by(CustomerDemoRecipeVersion.version_number.asc())
        )
        return list(result.scalars().all())

    async def get_latest_version(
        self,
        record: CustomerDemoRecipeRecord,
    ) -> CustomerDemoRecipeVersion | None:
        result = await self.session.execute(
            select(CustomerDemoRecipeVersion)
            .where(CustomerDemoRecipeVersion.recipe_record_id == record.id)
            .order_by(CustomerDemoRecipeVersion.version_number.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def get_version_for_org(
        self,
        *,
        version_id: str | UUID,
        organization_id: str | UUID,
    ) -> CustomerDemoRecipeVersion | None:
        result = await self.session.execute(
            select(CustomerDemoRecipeVersion)
            .where(CustomerDemoRecipeVersion.id == self._coerce_uuid(version_id))
            .where(CustomerDemoRecipeVersion.organization_id == self._coerce_uuid(organization_id))
        )
        return result.scalar_one_or_none()
