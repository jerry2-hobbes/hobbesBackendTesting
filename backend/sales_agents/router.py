"""
Sales Agent API router with JWT authentication.
"""

import logging
from typing import List, Optional
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Path, Query, status
from sqlalchemy import distinct, select
from sqlalchemy.ext.asyncio import AsyncSession

from auth.dependencies import get_current_user
from auth.session_dependency import get_session
from auth.schemas import UserResponse
from db.models.session_diagnostics import SessionDiagnostics
from db.repositories.sales_agent_repository import SalesAgentRepository
from organizations.custom_domain_service import CustomDomainService
from .service import SalesAgentService

logger = logging.getLogger(__name__)
from .schemas import (
    SalesAgentCreate,
    SalesAgentUpdate,
    SalesAgentResponse,
    SalesAgentDeleteResponse,
    StartConfigGenerationRequest,
    StartConfigGenerationResponse,
    ConfigGenerationStatusResponse
)
from .config_generation_service import SalesAgentConfigGeneratorService

router = APIRouter(prefix="/api/organizations", tags=["Sales Agents"])


async def _resolve_demo(
    session: AsyncSession,
    *,
    slug: Optional[str] = None,
    domain: Optional[str] = None,
) -> Optional[dict]:
    repo = SalesAgentRepository(session)

    if slug is not None:
        normalized_slug = slug.strip().lower()
        if not normalized_slug:
            raise ValueError("Invalid demo slug")

        agent = await repo.get_by_demo_slug(normalized_slug)
        if agent:
            return {
                "organization_id": str(agent.organization_id),
                "prompt_label": "production",
            }

        agent = await repo.get_by_staging_slug(normalized_slug)
        if agent:
            return {
                "organization_id": str(agent.organization_id),
                "prompt_label": "staging",
            }

    if domain is not None:
        custom_domain_service = CustomDomainService(session)
        organization_id = await custom_domain_service.resolve_organization_by_domain(domain)
        if organization_id:
            return {
                "organization_id": organization_id,
                "prompt_label": "production",
            }

    return None


# PUBLIC ENDPOINT - No authentication required
@router.get("/{org_id}/sales-agent/widget-config")
async def get_widget_config(
    org_id: str,
    session: AsyncSession = Depends(get_session)
):
    """
    PUBLIC ENDPOINT - No authentication required.
    Get widget customization config (entry modal, calendar, etc).
    Returns only non-sensitive branding fields.
    """
    service = SalesAgentService(session)

    try:
        org_uuid = UUID(org_id)
        config = await service.get_widget_config(org_uuid)

        if not config:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Widget config not found for this organization"
            )

        return config

    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid organization ID format"
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error fetching widget config: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to fetch widget config"
        )


@router.get("/demo/resolve")
async def resolve_demo(
    slug: Optional[str] = Query(None, description="Legacy live or staging demo slug"),
    domain: Optional[str] = Query(None, description="Customer-owned custom domain hostname"),
    session: AsyncSession = Depends(get_session),
):
    """
    PUBLIC ENDPOINT - No authentication required.
    Resolve an organization by either a legacy slug or a custom hostname.
    """
    if not slug and not domain:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Either slug or domain is required",
        )

    try:
        result = await _resolve_demo(session, slug=slug, domain=domain)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

    if result:
        return result

    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Demo not found")


# PUBLIC ENDPOINT - No authentication required
@router.get("/demo/{slug}")
async def get_demo_org_id(
    slug: str = Path(..., min_length=1, description="Public demo slug"),
    session: AsyncSession = Depends(get_session),
):
    """
    PUBLIC ENDPOINT - No authentication required.
    Look up an organization ID by its public demo slug.
    """
    try:
        result = await _resolve_demo(session, slug=slug)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

    if result:
        return result

    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Demo not found")


@router.get("/{org_id}/sales-agent", response_model=SalesAgentResponse)
async def get_sales_agent(
    org_id: str,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session)
):
    """
    Get the sales agent configuration for an organization.

    Returns the sales agent if it exists, 404 if not found.
    """
    service = SalesAgentService(session)

    try:
        org_uuid = UUID(org_id)
        agent = await service.get_agent_for_organization(
            organization_id=org_uuid,
            user_id=current_user.id
        )

        if not agent:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Sales agent not found for this organization"
            )

        return agent

    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(e)
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to fetch sales agent"
        )


@router.post("/{org_id}/sales-agent", response_model=SalesAgentResponse, status_code=status.HTTP_201_CREATED)
async def create_sales_agent(
    org_id: str,
    request: SalesAgentCreate,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session)
):
    """
    Create a sales agent for an organization.

    Only one agent per organization is allowed.
    """
    service = SalesAgentService(session)

    try:
        org_uuid = UUID(org_id)
        agent = await service.create_agent(
            organization_id=org_uuid,
            user_id=current_user.id,
            request=request
        )
        return agent

    except ValueError as e:
        logger.error(f"ValueError creating sales agent: {e}", exc_info=True)
        # Check if it's a "already exists" error
        if "already exists" in str(e).lower():
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=str(e)
            )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e)
        )
    except Exception as e:
        logger.error(f"Unexpected error creating sales agent: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to create sales agent: {str(e)}"
        )


@router.put("/{org_id}/sales-agent", response_model=SalesAgentResponse)
async def update_sales_agent(
    org_id: str,
    request: SalesAgentUpdate,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session)
):
    """
    Update the sales agent configuration for an organization.

    Only provided fields will be updated.
    """
    service = SalesAgentService(session)

    try:
        org_uuid = UUID(org_id)
        agent = await service.update_agent(
            organization_id=org_uuid,
            user_id=current_user.id,
            request=request
        )
        return agent

    except ValueError as e:
        if "not found" in str(e).lower():
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=str(e)
            )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(e)
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to update sales agent"
        )


@router.delete("/{org_id}/sales-agent", response_model=SalesAgentDeleteResponse)
async def delete_sales_agent(
    org_id: str,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session)
):
    """
    Delete the sales agent for an organization.
    """
    service = SalesAgentService(session)

    try:
        org_uuid = UUID(org_id)
        deleted = await service.delete_agent(
            organization_id=org_uuid,
            user_id=current_user.id
        )

        if not deleted:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Sales agent not found"
            )

        return SalesAgentDeleteResponse(
            success=True,
            message="Sales agent deleted successfully"
        )

    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(e)
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to delete sales agent"
        )


# Terminology / Localization Endpoints

@router.get("/{org_id}/sales-agent/terminology/countries", response_model=List[str])
async def list_terminology_countries(
    org_id: str,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """Return distinct geo_country values observed in this org's sessions."""
    try:
        org_uuid = UUID(org_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid organization ID")

    service = SalesAgentService(session)
    if not await service._verify_org_access(org_uuid, current_user.id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User does not have access to this organization",
        )

    result = await session.execute(
        select(distinct(SessionDiagnostics.geo_country))
        .where(SessionDiagnostics.organization_id == org_uuid)
        .where(SessionDiagnostics.geo_country.isnot(None))
        .order_by(SessionDiagnostics.geo_country)
    )
    countries: List[str] = [row[0] for row in result.all()]
    return countries


# Config Generation Endpoints

@router.post(
    "/{org_id}/sales-agent/generate-config",
    response_model=StartConfigGenerationResponse,
    status_code=status.HTTP_202_ACCEPTED
)
async def start_config_generation(
    org_id: str,
    request: StartConfigGenerationRequest,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session)
):
    """
    Start a background job to generate SalesAgent configuration.

    Uses Gemini 3 Pro with search grounding to research the company
    and generate a complete configuration. Poll the status endpoint
    to check for completion.
    """
    try:
        org_uuid = UUID(org_id)

        # Verify user has access to organization
        service = SalesAgentService(session)
        if not await service._verify_org_access(org_uuid, current_user.id):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="User does not have access to this organization"
            )

        # Start generation job
        gen_service = SalesAgentConfigGeneratorService()
        job_id = await gen_service.start_generation_job(
            organization_id=org_uuid,
            company_website_url=request.company_website_url,
            presentation_deck_id=request.presentation_deck_id,
            acting_user_id=current_user.id,
            db_session=session
        )
        await session.commit()

        return StartConfigGenerationResponse(
            job_id=job_id,
            status="pending"
        )

    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e)
        )
    except Exception as e:
        logger.error(f"Failed to start config generation: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to start config generation: {str(e)}"
        )


@router.get(
    "/{org_id}/sales-agent/generate-config/{job_id}",
    response_model=ConfigGenerationStatusResponse
)
async def get_config_generation_status(
    org_id: str,
    job_id: str,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session)
):
    """
    Get the status of a config generation job.

    Poll this endpoint to check if the generation is complete.
    """
    try:
        org_uuid = UUID(org_id)
        job_uuid = UUID(job_id)

        if job_uuid != org_uuid:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="job_id must match org_id for config generation status",
            )

        # Verify user has access to organization
        service = SalesAgentService(session)
        if not await service._verify_org_access(org_uuid, current_user.id):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="User does not have access to this organization"
            )

        # Get job status
        gen_service = SalesAgentConfigGeneratorService()
        status_data = await gen_service.get_job_status(org_uuid, session)

        if not status_data:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Config generation job not found"
            )

        return ConfigGenerationStatusResponse(**status_data)

    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e)
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to get config generation status: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to get config generation status"
        )
