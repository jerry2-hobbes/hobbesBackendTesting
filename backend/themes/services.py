"""
Theme service with business logic and organization verification.
"""

import logging
from typing import List, Optional
from sqlalchemy.ext.asyncio import AsyncSession
from db.repositories.theme_repository import ThemeRepository
from db.repositories.organization_member_repository import OrganizationMemberRepository

logger = logging.getLogger(__name__)
from .schemas import (
    ThemeCreateRequest,
    ThemeUpdateRequest,
    ThemeResponse,
    ThemeListResponse,
    ThemeDeleteResponse,
)


class ThemeService:
    """Service for theme operations with organization verification."""

    def __init__(self, session: AsyncSession):
        self.session = session
        self.theme_repo = ThemeRepository(session)
        self.org_member_repo = OrganizationMemberRepository(session)

    async def _verify_organization_access(
        self, user_id: str, organization_id: str
    ) -> bool:
        """Verify user is a member of the organization."""
        try:
            has_access = await self.org_member_repo.is_user_organization_member(
                user_id, organization_id
            )
            return has_access
        except Exception as e:
            logger.error("Error in _verify_organization_access: %s: %s", type(e).__name__, e, exc_info=True)
            raise

    async def create_theme(
        self, organization_id: str, user_id: str, request: ThemeCreateRequest
    ) -> ThemeResponse:
        """Create a new theme in an organization."""
        try:
            # Verify user has access to organization
            has_access = await self._verify_organization_access(user_id, organization_id)
            if not has_access:
                raise ValueError("User does not have access to this organization")

            # Create theme
            theme_data = {
                "organization_id": organization_id,
                "created_by_user_id": user_id,
                "name": request.name,
                "styles": request.styles,
            }

            theme = await self.theme_repo.create_theme(theme_data)
            logger.info("Theme created for org=%s by user=%s", organization_id, user_id)

            return ThemeResponse.model_validate(theme)
        except Exception as e:
            logger.error("Error in create_theme: %s: %s", type(e).__name__, e, exc_info=True)
            raise

    async def get_theme(self, theme_id: str, user_id: str) -> Optional[ThemeResponse]:
        """Get a single theme, verifying user has access."""
        theme = await self.theme_repo.get_by_id(theme_id)
        if not theme:
            return None

        # Verify user has access to this organization
        has_access = await self._verify_organization_access(
            user_id, str(theme.organization_id)
        )
        if not has_access:
            raise ValueError("User does not have access to this theme's organization")

        return ThemeResponse.model_validate(theme)

    async def list_organization_themes(
        self, organization_id: str, user_id: str, limit: int = 50, offset: int = 0
    ) -> ThemeListResponse:
        """List all themes in an organization."""
        try:
            # Verify user has access to organization
            has_access = await self._verify_organization_access(user_id, organization_id)
            if not has_access:
                raise ValueError("User does not have access to this organization")

            themes = await self.theme_repo.get_by_organization_id(
                organization_id, limit, offset
            )

            theme_responses = [ThemeResponse.model_validate(theme) for theme in themes]
            return ThemeListResponse(themes=theme_responses, total=len(theme_responses))
        except Exception as e:
            logger.error("Error in list_organization_themes: %s: %s", type(e).__name__, e, exc_info=True)
            raise

    async def update_theme(
        self, theme_id: str, user_id: str, request: ThemeUpdateRequest
    ) -> Optional[ThemeResponse]:
        """Update a theme, verifying user has access."""
        # First get theme to verify org access
        theme = await self.theme_repo.get_by_id(theme_id)
        if not theme:
            return None

        # Verify user has access to this organization
        has_access = await self._verify_organization_access(
            user_id, str(theme.organization_id)
        )
        if not has_access:
            raise ValueError("User does not have access to this theme's organization")

        # Update theme
        update_data = {}
        if request.name is not None:
            update_data["name"] = request.name
        if request.styles is not None:
            update_data["styles"] = request.styles

        if not update_data:
            # Nothing to update
            return ThemeResponse.model_validate(theme)

        updated_theme = await self.theme_repo.update_theme(
            theme_id, str(theme.organization_id), update_data
        )

        if not updated_theme:
            return None

        return ThemeResponse.model_validate(updated_theme)

    async def delete_theme(
        self, theme_id: str, user_id: str
    ) -> Optional[ThemeDeleteResponse]:
        """Delete a theme, verifying user has access."""
        # First get theme to verify org access
        theme = await self.theme_repo.get_by_id(theme_id)
        if not theme:
            return None

        # Verify user has access to this organization
        has_access = await self._verify_organization_access(
            user_id, str(theme.organization_id)
        )
        if not has_access:
            raise ValueError("User does not have access to this theme's organization")

        # Delete theme
        success = await self.theme_repo.delete_theme(
            theme_id, str(theme.organization_id)
        )

        if not success:
            return None

        return ThemeDeleteResponse(
            message="Theme deleted successfully", theme_id=theme_id
        )
