"""
Service layer for sales agent business logic.
"""

import asyncio
import re
import logging
from copy import deepcopy
from typing import Optional, Dict, Any
from uuid import UUID
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.exc import IntegrityError

from db.models.sales_agent_voice_revision import SalesAgentVoiceRevision
from db.repositories.sales_agent_repository import SalesAgentRepository
from db.repositories.organization_repository import OrganizationRepository
from db.repositories.organization_member_repository import OrganizationMemberRepository
from common.error_utils import describe_exception
from voice_pipeline.services.sales_agent_service import sync_sales_agent_prompt_snapshot
from services.langfuse_service import deactivate_org_sales_agent_prompt_snapshot
from .schemas import SalesAgentCreate, SalesAgentUpdate, SalesAgentResponse

logger = logging.getLogger(__name__)

PROMPT_SNAPSHOT_SYNC_TIMEOUT_SECONDS = 15.0
PROMPT_SNAPSHOT_RETRY_TIMEOUT_SECONDS = 30.0
PROMPT_SNAPSHOT_DEACTIVATE_TIMEOUT_SECONDS = 10.0
PROMPT_SNAPSHOT_DEACTIVATE_RETRY_TIMEOUT_SECONDS = 20.0
PROMPT_SNAPSHOT_SYNC_FIELDS = frozenset(
    {
        "calendar_link",
        "company_prompt_body",
        "contact_email",
        "conversation_control_mode",
        "tools_policy_prompt",
        "use_active_deck",
        "use_all_videos",
        "use_documentation",
    }
)


class SalesAgentService:
    """Service for sales agent operations."""

    def __init__(self, session: AsyncSession):
        self.session = session
        self.sales_agent_repo = SalesAgentRepository(session)
        self.organization_repo = OrganizationRepository(session)
        self.org_member_repo = OrganizationMemberRepository(session)

    @staticmethod
    def _normalize_demo_slug(raw_slug: Optional[str]) -> Optional[str]:
        if raw_slug is None:
            return None
        slug = raw_slug.strip().lower()
        if not slug:
            return None
        slug = re.sub(r'[^a-z0-9]+', '-', slug)
        slug = re.sub(r'-{2,}', '-', slug).strip('-')
        if not slug:
            raise ValueError("Invalid demo_slug")
        return slug

    async def _normalize_demo_fields(
        self,
        organization_id: UUID,
        data: Dict[str, Any]
    ) -> Dict[str, Any]:
        if "demo_slug" in data:
            normalized_slug = self._normalize_demo_slug(data.get("demo_slug"))
            data["demo_slug"] = normalized_slug
            if normalized_slug:
                existing = await self.sales_agent_repo.get_by_demo_slug(normalized_slug)
                if existing and existing.organization_id != organization_id:
                    raise ValueError("demo_slug is already in use")

        return data

    async def _build_default_demo_slug(self, organization_id: UUID) -> Optional[str]:
        org = await self.organization_repo.get_by_id(organization_id)
        if not org or not org.name:
            return None

        base_slug = self._normalize_demo_slug(org.name)
        if not base_slug:
            return None

        candidate = base_slug
        existing = await self.sales_agent_repo.get_by_demo_slug(candidate)
        if existing and existing.organization_id != organization_id:
            short_suffix = str(organization_id).split("-")[0]
            candidate = f"{base_slug}-{short_suffix}"
            existing = await self.sales_agent_repo.get_by_demo_slug(candidate)
            if existing and existing.organization_id != organization_id:
                candidate = f"{base_slug}-{organization_id}"

        return candidate

    async def _verify_org_access(self, organization_id: UUID, user_id: UUID) -> bool:
        """Verify user has access to the organization."""
        return await self.org_member_repo.is_user_organization_member(
            user_id=str(user_id),
            organization_id=str(organization_id)
        )

    @staticmethod
    def _normalize_voice_settings(value: Any) -> Any:
        if value is None:
            return None
        if hasattr(value, "model_dump"):
            value = value.model_dump(exclude_none=True)
        if isinstance(value, dict):
            source = deepcopy(value)
            normalized: dict[str, Any] = {}
            if isinstance(source.get("voice_id"), str):
                voice_id = source["voice_id"].strip()
                if voice_id:
                    normalized["voice_id"] = voice_id
            if source.get("speed") is not None:
                normalized["speed"] = source["speed"]
            if isinstance(source.get("emotion"), str):
                emotion = source["emotion"].strip().lower()
                if emotion:
                    normalized["emotion"] = emotion
            return normalized or None
        return value

    async def _record_voice_revision(
        self,
        *,
        sales_agent_id: UUID,
        organization_id: UUID,
        changed_by_user_id: UUID,
        voice_settings: dict[str, Any],
    ) -> None:
        self.session.add(
            SalesAgentVoiceRevision(
                sales_agent_id=sales_agent_id,
                organization_id=organization_id,
                changed_by_user_id=changed_by_user_id,
                voice_settings=voice_settings,
            )
        )

    async def _retry_prompt_snapshot_sync(
        self,
        organization_id: UUID,
        sales_agent,
        organization_name: Optional[str],
        created_by_user_id: Optional[UUID] = None,
    ) -> None:
        """Retry prompt snapshot sync once after an initial timeout."""
        try:
            synced = await asyncio.wait_for(
                sync_sales_agent_prompt_snapshot(
                    sales_agent=sales_agent,
                    organization_name=organization_name,
                    created_by_user_id=str(created_by_user_id) if created_by_user_id else None,
                ),
                timeout=PROMPT_SNAPSHOT_RETRY_TIMEOUT_SECONDS,
            )
            if synced:
                logger.info(
                    "Langfuse org prompt snapshot retry succeeded for org %s",
                    organization_id,
                )
            else:
                logger.warning(
                    "Langfuse org prompt snapshot retry returned false for org %s",
                    organization_id,
                )
        except Exception as retry_error:
            logger.warning(
                "Langfuse org prompt snapshot retry failed for org %s: %s",
                organization_id,
                describe_exception(retry_error),
                exc_info=True,
            )

    async def _sync_prompt_snapshot_best_effort(
        self,
        organization_id: UUID,
        sales_agent,
        organization_name: Optional[str],
        created_by_user_id: Optional[UUID] = None,
    ) -> None:
        """Sync org prompt snapshot with timeout and background retry."""
        try:
            synced = await asyncio.wait_for(
                sync_sales_agent_prompt_snapshot(
                    sales_agent=sales_agent,
                    organization_name=organization_name,
                    created_by_user_id=str(created_by_user_id) if created_by_user_id else None,
                ),
                timeout=PROMPT_SNAPSHOT_SYNC_TIMEOUT_SECONDS,
            )
            if not synced:
                logger.warning(
                    "Langfuse org prompt snapshot sync returned false for org %s",
                    organization_id,
                )
        except asyncio.TimeoutError:
            logger.warning(
                "Langfuse org prompt snapshot sync timed out for org %s after %.1fs; scheduling retry",
                organization_id,
                PROMPT_SNAPSHOT_SYNC_TIMEOUT_SECONDS,
            )
            asyncio.create_task(
                self._retry_prompt_snapshot_sync(
                    organization_id=organization_id,
                    sales_agent=sales_agent,
                    organization_name=organization_name,
                    created_by_user_id=created_by_user_id,
                )
            )
        except Exception as sync_error:
            logger.warning(
                "Failed to sync Langfuse org prompt snapshot for org %s: %s",
                organization_id,
                describe_exception(sync_error),
                exc_info=True,
            )

    @staticmethod
    def _should_sync_prompt_snapshot_for_update(
        existing_agent,
        update_data: Dict[str, Any],
    ) -> bool:
        """Only sync Langfuse prompt snapshots when prompt-bearing fields changed."""
        for key, new_value in update_data.items():
            if key not in PROMPT_SNAPSHOT_SYNC_FIELDS:
                continue
            if getattr(existing_agent, key, None) != new_value:
                return True
        return False

    async def _retry_prompt_snapshot_deactivate(
        self,
        organization_id: UUID,
        company_name_candidates: list[str],
    ) -> None:
        """Retry prompt snapshot deactivation once after a timeout."""
        try:
            cleaned = await asyncio.wait_for(
                deactivate_org_sales_agent_prompt_snapshot(
                    organization_id=organization_id,
                    company_names=company_name_candidates,
                    label="production",
                ),
                timeout=PROMPT_SNAPSHOT_DEACTIVATE_RETRY_TIMEOUT_SECONDS,
            )
            if cleaned:
                logger.info(
                    "Langfuse org prompt snapshot deactivation retry succeeded for org %s",
                    organization_id,
                )
            else:
                logger.warning(
                    "Langfuse org prompt snapshot deactivation retry returned false for org %s",
                    organization_id,
                )
        except Exception as retry_error:
            logger.warning(
                "Langfuse org prompt snapshot deactivation retry failed for org %s: %s",
                organization_id,
                describe_exception(retry_error),
                exc_info=True,
            )

    async def _deactivate_prompt_snapshot_best_effort(
        self,
        organization_id: UUID,
        company_name_candidates: list[str],
    ) -> None:
        """Deactivate org prompt snapshot with timeout and background retry."""
        try:
            cleaned = await asyncio.wait_for(
                deactivate_org_sales_agent_prompt_snapshot(
                    organization_id=organization_id,
                    company_names=company_name_candidates,
                    label="production",
                ),
                timeout=PROMPT_SNAPSHOT_DEACTIVATE_TIMEOUT_SECONDS,
            )
            if not cleaned:
                logger.warning(
                    "Failed to deactivate Langfuse org prompt snapshot for org %s",
                    organization_id,
                )
        except asyncio.TimeoutError:
            logger.warning(
                "Langfuse org prompt snapshot deactivation timed out for org %s after %.1fs; scheduling retry",
                organization_id,
                PROMPT_SNAPSHOT_DEACTIVATE_TIMEOUT_SECONDS,
            )
            asyncio.create_task(
                self._retry_prompt_snapshot_deactivate(
                    organization_id=organization_id,
                    company_name_candidates=company_name_candidates,
                )
            )
        except Exception as sync_error:
            logger.warning(
                "Error deactivating Langfuse org prompt snapshot for org %s: %s",
                organization_id,
                describe_exception(sync_error),
                exc_info=True,
            )

    async def get_agent_for_organization(
        self,
        organization_id: UUID,
        user_id: UUID
    ) -> Optional[SalesAgentResponse]:
        """
        Get the sales agent for an organization.

        Args:
            organization_id: The organization UUID
            user_id: The requesting user's UUID (for access control)

        Returns:
            SalesAgentResponse if found, None otherwise

        Raises:
            ValueError: If user doesn't have access to the organization
        """
        # Verify access
        if not await self._verify_org_access(organization_id, user_id):
            raise ValueError("User does not have access to this organization")

        agent = await self.sales_agent_repo.get_by_organization_id(organization_id)
        if agent:
            return SalesAgentResponse.model_validate(agent)
        return None

    async def create_agent(
        self,
        organization_id: UUID,
        user_id: UUID,
        request: SalesAgentCreate
    ) -> SalesAgentResponse:
        """
        Create a sales agent for an organization.

        Args:
            organization_id: The organization UUID
            user_id: The creating user's UUID
            request: The agent creation request

        Returns:
            SalesAgentResponse for the created agent

        Raises:
            ValueError: If user doesn't have access or agent already exists
        """
        # Verify access
        if not await self._verify_org_access(organization_id, user_id):
            raise ValueError("User does not have access to this organization")

        # Check if agent already exists
        existing = await self.sales_agent_repo.get_by_organization_id(organization_id)
        if existing:
            raise ValueError("Sales agent already exists for this organization")

        # Create agent
        try:
            create_data = request.model_dump()
            create_data["voice_settings"] = self._normalize_voice_settings(create_data.get("voice_settings"))
            if not create_data.get("demo_slug"):
                default_slug = await self._build_default_demo_slug(organization_id)
                if default_slug:
                    create_data["demo_slug"] = default_slug
            create_data = await self._normalize_demo_fields(organization_id, create_data)
            agent = await self.sales_agent_repo.create_agent(
                organization_id=organization_id,
                created_by_user_id=user_id,
                **create_data
            )
            if create_data.get("voice_settings") is not None:
                await self._record_voice_revision(
                    sales_agent_id=agent.id,
                    organization_id=organization_id,
                    changed_by_user_id=user_id,
                    voice_settings=create_data["voice_settings"],
                )
            await self.session.commit()
            organization = await self.organization_repo.get_by_id(organization_id)
            await self._sync_prompt_snapshot_best_effort(
                organization_id=organization_id,
                sales_agent=agent,
                organization_name=organization.name if organization else None,
                created_by_user_id=user_id,
            )
            return SalesAgentResponse.model_validate(agent)
        except IntegrityError:
            await self.session.rollback()
            raise ValueError("Failed to create sales agent due to constraint violation")

    async def update_agent(
        self,
        organization_id: UUID,
        user_id: UUID,
        request: SalesAgentUpdate
    ) -> SalesAgentResponse:
        """
        Update the sales agent for an organization.

        Args:
            organization_id: The organization UUID
            user_id: The updating user's UUID
            request: The update request with fields to change

        Returns:
            Updated SalesAgentResponse

        Raises:
            ValueError: If user doesn't have access or agent doesn't exist
        """
        # Verify access
        if not await self._verify_org_access(organization_id, user_id):
            raise ValueError("User does not have access to this organization")

        # Get existing agent
        agent = await self.sales_agent_repo.get_by_organization_id(organization_id)
        if not agent:
            raise ValueError("Sales agent not found for this organization")

        # Update with non-None fields
        update_data = request.model_dump(exclude_unset=True)
        if not update_data:
            # No fields to update
            return SalesAgentResponse.model_validate(agent)

        update_data["voice_settings"] = self._normalize_voice_settings(update_data.get("voice_settings")) \
            if "voice_settings" in update_data else update_data.get("voice_settings")
        existing_voice_settings = self._normalize_voice_settings(agent.voice_settings)
        update_data = await self._normalize_demo_fields(organization_id, update_data)
        should_sync_prompt_snapshot = self._should_sync_prompt_snapshot_for_update(agent, update_data)

        updated_agent = await self.sales_agent_repo.update_agent(
            agent_id=agent.id,
            **update_data
        )
        if "voice_settings" in update_data and update_data["voice_settings"] != existing_voice_settings:
            await self._record_voice_revision(
                sales_agent_id=agent.id,
                organization_id=organization_id,
                changed_by_user_id=user_id,
                voice_settings=update_data["voice_settings"] or {},
            )
        await self.session.commit()
        if should_sync_prompt_snapshot:
            organization = await self.organization_repo.get_by_id(organization_id)
            await self._sync_prompt_snapshot_best_effort(
                organization_id=organization_id,
                sales_agent=updated_agent,
                organization_name=organization.name if organization else None,
                created_by_user_id=user_id,
            )
        return SalesAgentResponse.model_validate(updated_agent)

    async def delete_agent(
        self,
        organization_id: UUID,
        user_id: UUID
    ) -> bool:
        """
        Delete the sales agent for an organization.

        Args:
            organization_id: The organization UUID
            user_id: The deleting user's UUID

        Returns:
            True if deleted, False if not found

        Raises:
            ValueError: If user doesn't have access
        """
        # Verify access
        if not await self._verify_org_access(organization_id, user_id):
            raise ValueError("User does not have access to this organization")

        existing_agent = await self.sales_agent_repo.get_by_organization_id(organization_id)
        organization = await self.organization_repo.get_by_id(organization_id)
        company_name_candidates: list[str] = []
        if existing_agent and existing_agent.company_name:
            company_name_candidates.append(existing_agent.company_name)
        if organization and organization.name:
            company_name_candidates.append(organization.name)

        deleted = await self.sales_agent_repo.delete_by_organization_id(organization_id)
        if deleted:
            await self.session.commit()
            await self._deactivate_prompt_snapshot_best_effort(
                organization_id=organization_id,
                company_name_candidates=company_name_candidates,
            )
        return deleted

    async def get_widget_config(self, organization_id: UUID) -> Optional[dict]:
        """
        Get widget customization config (PUBLIC - no auth verification).

        Returns entry modal fields and other widget configuration.

        Args:
            organization_id: The organization UUID

        Returns:
            Dict with widget config fields, or None if no agent exists
        """
        agent = await self.sales_agent_repo.get_by_organization_id(organization_id)
        if not agent:
            return None

        return {
            "entry_modal_logo_url": agent.entry_modal_logo_url,
            "header_logo_url": agent.header_logo_url,
            "entry_modal_title": agent.entry_modal_title,
            "entry_modal_description": agent.entry_modal_description,
            "entry_modal_button_text": agent.entry_modal_button_text,
            "lead_capture_name": agent.lead_capture_name,
            "lead_capture_email": agent.lead_capture_email,
            "lead_capture_phone": agent.lead_capture_phone,
            "lead_capture_business": agent.lead_capture_business,
            "calendar_link": agent.calendar_link,
            "recap_email": agent.recap_email,
            "background_screenshot_url": agent.background_screenshot_url,
            "company_name": (
                agent.organization.name
                if getattr(agent, "organization", None) and agent.organization.name
                else agent.company_name
            ),
            "demo_slug": agent.demo_slug,
            "phone_transport": agent.phone_transport or "websocket",
            # Sticky trigger customization
            "sticky_trigger_icon_url": agent.sticky_trigger_icon_url,
            "sticky_trigger_text": agent.sticky_trigger_text,
            "sticky_trigger_bg_color": agent.sticky_trigger_bg_color,
            "sticky_trigger_text_color": agent.sticky_trigger_text_color,
            "sticky_trigger_font_family": agent.sticky_trigger_font_family,
            "sticky_trigger_placement": agent.sticky_trigger_placement,
            "sticky_trigger_thumbnail_url": agent.sticky_trigger_thumbnail_url,
            "launcher_icon_bg_color": agent.launcher_icon_bg_color,
            "browser_analytics_enabled": agent.browser_analytics_enabled,
            "standalone_container_type": agent.standalone_container_type or "none",
            "standalone_container_id": agent.standalone_container_id,
        }
