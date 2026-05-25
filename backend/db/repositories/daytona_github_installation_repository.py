"""Repository helpers for Daytona GitHub App installations."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import select

from .base_repository import BaseRepository
from ..models.daytona_github_installation import DaytonaGithubInstallation


class DaytonaGithubInstallationRepository(BaseRepository[DaytonaGithubInstallation]):
    """Org-scoped persistence for GitHub App installations."""

    def __init__(self, session):
        super().__init__(session, DaytonaGithubInstallation)

    @staticmethod
    def _coerce_uuid(value: str | UUID) -> str | UUID:
        if isinstance(value, str):
            try:
                return UUID(value)
            except ValueError:
                return value
        return value

    async def create_or_update(
        self,
        *,
        organization_id: str | UUID,
        installation_id: str | int,
        created_by_user_id: str | UUID | None = None,
        account_login: str | None = None,
        account_type: str | None = None,
        account_id: str | int | None = None,
        repository_selection: str | None = None,
        permissions: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> DaytonaGithubInstallation:
        installation = await self.get_for_org(
            organization_id=organization_id,
            installation_id=installation_id,
        )
        if installation is None:
            installation = DaytonaGithubInstallation(
                organization_id=self._coerce_uuid(organization_id),
                created_by_user_id=self._coerce_uuid(created_by_user_id) if created_by_user_id else None,
                installation_id=str(installation_id),
            )
            self.session.add(installation)

        installation.account_login = account_login
        installation.account_type = account_type
        installation.account_id = str(account_id) if account_id is not None else None
        installation.repository_selection = repository_selection
        installation.permissions_json = permissions or {}
        installation.metadata_json = metadata or {}

        await self.session.flush()
        await self.session.refresh(installation)
        return installation

    async def list_for_org(self, organization_id: str | UUID) -> list[DaytonaGithubInstallation]:
        result = await self.session.execute(
            select(self.model_class)
            .where(self.model_class.organization_id == self._coerce_uuid(organization_id))
            .order_by(self.model_class.updated_at.desc())
        )
        return list(result.scalars().all())

    async def get_for_org(
        self,
        *,
        organization_id: str | UUID,
        installation_id: str | int,
    ) -> DaytonaGithubInstallation | None:
        result = await self.session.execute(
            select(self.model_class)
            .where(self.model_class.organization_id == self._coerce_uuid(organization_id))
            .where(self.model_class.installation_id == str(installation_id))
        )
        return result.scalar_one_or_none()
