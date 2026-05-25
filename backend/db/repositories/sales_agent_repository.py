"""
Repository for managing sales agent configurations.
"""

from typing import Optional, Dict, Any
from uuid import UUID
from datetime import datetime, timezone
from sqlalchemy import select
from sqlalchemy.orm import joinedload
from sqlalchemy.ext.asyncio import AsyncSession

from db.models.sales_agent import SalesAgent
from db.models.sales_agent_prompt_config import (
    PROMPT_CONFIG_FIELD_NAMES,
    SalesAgentPromptConfig,
)
from db.repositories.base_repository import BaseRepository


class SalesAgentRepository(BaseRepository[SalesAgent]):
    """Repository for sales agent operations."""

    def __init__(self, session: AsyncSession):
        super().__init__(session, SalesAgent)

    @staticmethod
    def _query_with_relationships():
        return select(SalesAgent).options(
            joinedload(SalesAgent.organization),
            joinedload(SalesAgent.prompt_config),
        )

    async def get_by_id(self, id: str) -> Optional[SalesAgent]:
        stmt = self._query_with_relationships().where(SalesAgent.id == id)
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_organization_id(
        self,
        organization_id: UUID
    ) -> Optional[SalesAgent]:
        """Get the sales agent for an organization (one per org)."""
        stmt = self._query_with_relationships().where(
            SalesAgent.organization_id == organization_id
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_demo_slug(self, demo_slug: str) -> Optional[SalesAgent]:
        """Get the sales agent by demo slug."""
        stmt = self._query_with_relationships().where(
            SalesAgent.demo_slug == demo_slug
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_staging_slug(self, staging_slug: str) -> Optional[SalesAgent]:
        """Get the sales agent by staging slug."""
        stmt = self._query_with_relationships().where(
            SalesAgent.staging_slug == staging_slug
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def create_agent(
        self,
        organization_id: UUID,
        name: str,
        created_by_user_id: Optional[UUID] = None,
        description: Optional[str] = None,
        is_active: bool = True,
        tone: str = 'professional',
        response_style: str = 'detailed',
        language: str = 'en',
        custom_instructions: Optional[str] = None,
        use_active_deck: bool = True,
        use_all_videos: bool = True,
        **kwargs
    ) -> SalesAgent:
        """
        Create a new sales agent for an organization.

        Note: Only one agent per organization is allowed (enforced by unique constraint).

        Args:
            organization_id: The organization's UUID
            name: Agent display name
            created_by_user_id: Optional user who created the agent
            **kwargs: Additional white-label fields (agent_name, company_name, etc.)
        """
        prompt_config_data = {
            field_name: kwargs.pop(field_name)
            for field_name in list(kwargs.keys())
            if field_name in PROMPT_CONFIG_FIELD_NAMES
        }

        agent = SalesAgent(
            organization_id=organization_id,
            created_by_user_id=created_by_user_id,
            name=name,
            description=description,
            is_active=is_active,
            prompt_config=SalesAgentPromptConfig(
                tone=tone,
                response_style=response_style,
                language=language,
                custom_instructions=custom_instructions,
                use_active_deck=use_active_deck,
                use_all_videos=use_all_videos,
                **prompt_config_data,
            ),
        )

        # Apply additional white-label fields from kwargs
        for key, value in kwargs.items():
            if hasattr(agent, key) and value is not None:
                setattr(agent, key, value)

        self.session.add(agent)
        await self.session.flush()
        await self.session.refresh(agent)
        return agent

    async def update_agent(
        self,
        agent_id: UUID,
        **kwargs
    ) -> Optional[SalesAgent]:
        """
        Update sales agent fields.

        Args:
            agent_id: The agent's UUID
            **kwargs: Fields to update (name, description, is_active, tone,
                     response_style, language, custom_instructions,
                     use_active_deck, use_all_videos)
        """
        agent = await self.get_by_id(agent_id)
        if agent:
            for key, value in kwargs.items():
                if hasattr(agent, key):
                    setattr(agent, key, value)
            await self.session.flush()
            await self.session.refresh(agent)
        return agent

    async def update_by_organization_id(
        self,
        organization_id: UUID,
        **kwargs
    ) -> Optional[SalesAgent]:
        """Update sales agent by organization ID."""
        agent = await self.get_by_organization_id(organization_id)
        if agent:
            return await self.update_agent(agent.id, **kwargs)
        return None

    async def delete_by_id(self, agent_id: UUID) -> bool:
        """Delete a sales agent by ID."""
        agent = await self.get_by_id(agent_id)
        if agent:
            await self.session.delete(agent)
            await self.session.flush()
            return True
        return False

    async def delete_by_organization_id(self, organization_id: UUID) -> bool:
        """Delete the sales agent for an organization."""
        agent = await self.get_by_organization_id(organization_id)
        if agent:
            await self.session.delete(agent)
            await self.session.flush()
            return True
        return False

    async def activate_agent(self, agent_id: UUID) -> Optional[SalesAgent]:
        """Activate a sales agent."""
        return await self.update_agent(agent_id, is_active=True)

    async def deactivate_agent(self, agent_id: UUID) -> Optional[SalesAgent]:
        """Deactivate a sales agent."""
        return await self.update_agent(agent_id, is_active=False)

    # Config generation tracking methods (merged from ConfigGenerationRepository)

    async def start_generation(
        self,
        organization_id: UUID,
        company_website_url: str,
        created_by_user_id: Optional[UUID] = None,
    ) -> Optional[SalesAgent]:
        """
        Start a config generation job on the sales agent.

        If no agent exists, creates one first.
        """
        agent = await self.get_by_organization_id(organization_id)

        if not agent:
            # Create a placeholder agent
            agent = await self.create_agent(
                organization_id=organization_id,
                name="AI Sales Agent (Generating...)",
                created_by_user_id=created_by_user_id,
            )

        # Update generation tracking fields
        agent.generation_status = "pending"
        agent.generation_input_url = company_website_url
        agent.generation_started_at = None
        agent.generation_completed_at = None
        agent.generation_error_message = None
        agent.generation_token_usage = None

        await self.session.flush()
        await self.session.refresh(agent)
        return agent

    async def update_generation_status(
        self,
        organization_id: UUID,
        status: str,
        error_message: Optional[str] = None,
        started_at: Optional[datetime] = None,
        completed_at: Optional[datetime] = None
    ) -> Optional[SalesAgent]:
        """Update generation status on the sales agent."""
        agent = await self.get_by_organization_id(organization_id)
        if not agent:
            return None

        agent.generation_status = status
        if error_message is not None:
            agent.generation_error_message = error_message
        if started_at is not None:
            agent.generation_started_at = started_at
        if completed_at is not None:
            agent.generation_completed_at = completed_at

        await self.session.flush()
        await self.session.refresh(agent)
        return agent

    async def complete_generation(
        self,
        organization_id: UUID,
        token_usage: Optional[Dict[str, Any]] = None
    ) -> Optional[SalesAgent]:
        """Mark generation as completed."""
        agent = await self.get_by_organization_id(organization_id)
        if not agent:
            return None

        agent.generation_status = "completed"
        agent.generation_completed_at = datetime.now(timezone.utc)
        if token_usage is not None:
            agent.generation_token_usage = token_usage

        await self.session.flush()
        await self.session.refresh(agent)
        return agent

    async def fail_generation(
        self,
        organization_id: UUID,
        error_message: str
    ) -> Optional[SalesAgent]:
        """Mark generation as failed with error message."""
        agent = await self.get_by_organization_id(organization_id)
        if not agent:
            return None

        agent.generation_status = "failed"
        agent.generation_error_message = error_message
        agent.generation_completed_at = datetime.now(timezone.utc)

        await self.session.flush()
        await self.session.refresh(agent)
        return agent

    def get_generation_status_dict(self, agent: SalesAgent) -> Dict[str, Any]:
        """Get generation status as a dictionary (for API response)."""
        return {
            "status": agent.generation_status,
            "company_website_url": agent.generation_input_url,
            "error_message": agent.generation_error_message,
            "started_at": agent.generation_started_at.isoformat() if agent.generation_started_at else None,
            "completed_at": agent.generation_completed_at.isoformat() if agent.generation_completed_at else None,
        }
