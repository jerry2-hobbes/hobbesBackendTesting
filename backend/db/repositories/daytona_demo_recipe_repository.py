"""Repository helpers for Daytona demo launch recipes."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.sql import func

from .base_repository import BaseRepository
from ..models.daytona_demo_recipe import DaytonaDemoRecipe


class DaytonaDemoRecipeRepository(BaseRepository[DaytonaDemoRecipe]):
    """Org-scoped persistence for verified Daytona demo recipes."""

    def __init__(self, session):
        super().__init__(session, DaytonaDemoRecipe)

    @staticmethod
    def _coerce_uuid(value: str | UUID) -> str | UUID:
        if isinstance(value, str):
            try:
                return UUID(value)
            except ValueError:
                return value
        return value

    async def create_recipe(
        self,
        *,
        organization_id: str | UUID,
        created_by_user_id: str | UUID | None = None,
        name: str,
        repo_provider: str = "github",
        repo_url: str,
        repo_full_name: str | None = None,
        github_installation_id: str | int | None = None,
        github_repository_id: str | int | None = None,
        branch: str | None,
        root_dir: str | None,
        package_manager: str,
        config: dict[str, Any],
        env_template: dict[str, str] | None = None,
        demo: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> DaytonaDemoRecipe:
        recipe = DaytonaDemoRecipe(
            organization_id=self._coerce_uuid(organization_id),
            created_by_user_id=self._coerce_uuid(created_by_user_id) if created_by_user_id else None,
            name=name,
            repo_provider=repo_provider,
            repo_url=repo_url,
            repo_full_name=repo_full_name,
            github_installation_id=str(github_installation_id) if github_installation_id is not None else None,
            github_repository_id=str(github_repository_id) if github_repository_id is not None else None,
            branch=branch,
            root_dir=root_dir,
            package_manager=package_manager,
            config_json=config,
            env_template_json=env_template or {},
            demo_json=demo or {},
            metadata_json=metadata or {},
            status="draft",
        )
        self.session.add(recipe)
        await self.session.flush()
        await self.session.refresh(recipe)
        return recipe

    async def list_for_org(self, organization_id: str | UUID) -> list[DaytonaDemoRecipe]:
        result = await self.session.execute(
            select(self.model_class)
            .where(self.model_class.organization_id == self._coerce_uuid(organization_id))
            .order_by(self.model_class.updated_at.desc())
        )
        return list(result.scalars().all())

    async def get_for_org(
        self,
        *,
        recipe_id: str | UUID,
        organization_id: str | UUID,
    ) -> DaytonaDemoRecipe | None:
        result = await self.session.execute(
            select(self.model_class)
            .where(self.model_class.id == self._coerce_uuid(recipe_id))
            .where(self.model_class.organization_id == self._coerce_uuid(organization_id))
        )
        return result.scalar_one_or_none()

    async def mark_verifying(self, recipe: DaytonaDemoRecipe) -> DaytonaDemoRecipe:
        recipe.status = "verifying"
        recipe.last_error = None
        recipe.updated_at = func.now()
        await self.session.flush()
        await self.session.refresh(recipe)
        return recipe

    async def mark_verified(
        self,
        recipe: DaytonaDemoRecipe,
        *,
        sandbox_id: str,
        preview_url: str | None,
        launch_metadata: dict[str, Any],
        verified_commit_sha: str | None = None,
        verified_branch: str | None = None,
    ) -> DaytonaDemoRecipe:
        recipe.status = "verified"
        recipe.last_verified_at = datetime.now(timezone.utc)
        recipe.verified_commit_sha = verified_commit_sha
        recipe.verified_branch = verified_branch or recipe.branch
        recipe.last_sandbox_id = sandbox_id
        recipe.last_preview_url = preview_url
        recipe.last_launch_metadata_json = launch_metadata
        recipe.last_error = None
        await self.session.flush()
        await self.session.refresh(recipe)
        return recipe

    async def mark_failed(self, recipe: DaytonaDemoRecipe, *, error: str) -> DaytonaDemoRecipe:
        recipe.status = "failed"
        recipe.last_error = error
        await self.session.flush()
        await self.session.refresh(recipe)
        return recipe
