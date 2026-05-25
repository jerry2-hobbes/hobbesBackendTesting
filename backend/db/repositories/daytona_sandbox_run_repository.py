"""Repository helpers for Daytona sandbox run lifecycle records."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select

from .base_repository import BaseRepository
from ..models.daytona_sandbox_run import DaytonaSandboxRun


class DaytonaSandboxRunRepository(BaseRepository[DaytonaSandboxRun]):
    """Org-scoped persistence for agent, verification, and demo sandbox runs."""

    def __init__(self, session):
        super().__init__(session, DaytonaSandboxRun)

    @staticmethod
    def _coerce_uuid(value: str | UUID) -> str | UUID:
        if isinstance(value, str):
            try:
                return UUID(value)
            except ValueError:
                return value
        return value

    async def create_run(
        self,
        *,
        organization_id: str | UUID,
        run_type: str,
        status: str = "queued",
        recipe_id: str | UUID | None = None,
        created_by_user_id: str | UUID | None = None,
        candidate_id: str | None = None,
        repo_index_id: str | None = None,
        repo_url: str | None = None,
        launch_plan: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
        started_at: datetime | None = None,
        expires_at: datetime | None = None,
    ) -> DaytonaSandboxRun:
        run = DaytonaSandboxRun(
            organization_id=self._coerce_uuid(organization_id),
            recipe_id=self._coerce_uuid(recipe_id) if recipe_id else None,
            created_by_user_id=self._coerce_uuid(created_by_user_id) if created_by_user_id else None,
            run_type=run_type,
            status=status,
            candidate_id=candidate_id,
            repo_index_id=repo_index_id,
            repo_url=repo_url,
            launch_plan_json=launch_plan or {},
            metadata_json=metadata or {},
            started_at=started_at,
            expires_at=expires_at,
        )
        self.session.add(run)
        await self.session.flush()
        await self.session.refresh(run)
        return run

    async def get_for_org(
        self,
        *,
        run_id: str | UUID,
        organization_id: str | UUID,
    ) -> DaytonaSandboxRun | None:
        result = await self.session.execute(
            select(self.model_class)
            .where(self.model_class.id == self._coerce_uuid(run_id))
            .where(self.model_class.organization_id == self._coerce_uuid(organization_id))
        )
        return result.scalar_one_or_none()

    async def mark_running(
        self,
        run: DaytonaSandboxRun,
        *,
        started_at: datetime | None = None,
        sandbox_id: str | None = None,
        preview_url: str | None = None,
        preview_urls: list[dict[str, Any]] | None = None,
        launch_plan: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> DaytonaSandboxRun:
        run.status = "running"
        if started_at is not None:
            run.started_at = started_at
        if sandbox_id is not None:
            run.sandbox_id = sandbox_id
        if preview_url is not None:
            run.preview_url = preview_url
        if preview_urls is not None:
            run.preview_urls_json = preview_urls
        if launch_plan is not None:
            run.launch_plan_json = launch_plan
        if metadata:
            run.metadata_json = {**dict(run.metadata_json or {}), **metadata}
        await self.session.flush()
        await self.session.refresh(run)
        return run

    async def mark_passed(
        self,
        run: DaytonaSandboxRun,
        *,
        completed_at: datetime,
        sandbox_id: str | None = None,
        preview_url: str | None = None,
        preview_urls: list[dict[str, Any]] | None = None,
        launch_plan: dict[str, Any] | None = None,
        checks: list[dict[str, Any]] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> DaytonaSandboxRun:
        run.status = "passed"
        run.completed_at = completed_at
        if sandbox_id is not None:
            run.sandbox_id = sandbox_id
        if preview_url is not None:
            run.preview_url = preview_url
        if preview_urls is not None:
            run.preview_urls_json = preview_urls
        if launch_plan is not None:
            run.launch_plan_json = launch_plan
        if checks is not None:
            run.checks_json = checks
        if metadata:
            run.metadata_json = {**dict(run.metadata_json or {}), **metadata}
        await self.session.flush()
        await self.session.refresh(run)
        return run

    async def mark_failed(
        self,
        run: DaytonaSandboxRun,
        *,
        completed_at: datetime,
        error: str,
        failure_bundle: dict[str, Any] | None = None,
        sandbox_id: str | None = None,
        preview_url: str | None = None,
        preview_urls: list[dict[str, Any]] | None = None,
        launch_plan: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> DaytonaSandboxRun:
        run.status = "failed"
        run.completed_at = completed_at
        if sandbox_id is not None:
            run.sandbox_id = sandbox_id
        if preview_url is not None:
            run.preview_url = preview_url
        if preview_urls is not None:
            run.preview_urls_json = preview_urls
        if launch_plan is not None:
            run.launch_plan_json = launch_plan
        run.failure_bundle_json = failure_bundle or {"error": error}
        run.metadata_json = {
            **dict(run.metadata_json or {}),
            "error": error,
            **(metadata or {}),
        }
        await self.session.flush()
        await self.session.refresh(run)
        return run
