"""Customer demo recipe draft/version routes."""

from __future__ import annotations

import contextlib
from typing import Callable

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from auth.schemas import UserResponse
from auth.session_dependency import get_session

from .customer_recipe_persistence import CustomerDemoRecipePersistenceService
from .response_builders import (
    customer_recipe_draft_to_response,
    customer_recipe_mutation_to_response,
    customer_recipe_version_to_response,
)
from .route_auth import ensure_org_access, get_daytona_demo_user
from .schemas import (
    CustomerDemoRecipeDraftCreateRequest,
    CustomerDemoRecipeDraftMutationResponse,
    CustomerDemoRecipeDraftResponse,
    CustomerDemoRecipeDraftUpdateRequest,
    CustomerDemoRecipeVersionCreateRequest,
    CustomerDemoRecipeVersionResponse,
)

router = APIRouter()
persistence_service_factory: Callable[[], CustomerDemoRecipePersistenceService] = (
    CustomerDemoRecipePersistenceService
)


@router.post(
    "/customer-demo/recipes/drafts",
    response_model=CustomerDemoRecipeDraftMutationResponse,
    status_code=status.HTTP_201_CREATED,
)
async def save_customer_demo_recipe_draft(
    create_request: CustomerDemoRecipeDraftCreateRequest,
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
    session: AsyncSession = Depends(get_session),
):
    ensure_org_access(current_user, create_request.organization_id)
    service = persistence_service_factory()
    try:
        result = await service.save_draft(
            organization_id=create_request.organization_id,
            recipe_key=create_request.recipe_key,
            customer_key=create_request.customer_key,
            display_name=create_request.display_name,
            status=create_request.status,
            metadata=create_request.metadata,
            recipe=create_request.recipe,
            version_metadata=create_request.version_metadata,
            source=create_request.source,
            change_summary=create_request.change_summary,
            updated_by_user_id=getattr(current_user, "id", None) if current_user else None,
            session=session,
        )
        await session.commit()
    except ValueError as exc:
        with contextlib.suppress(Exception):
            await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc

    return customer_recipe_mutation_to_response(result)


@router.get(
    "/customer-demo/recipes/drafts",
    response_model=list[CustomerDemoRecipeDraftResponse],
)
async def list_customer_demo_recipe_drafts(
    organization_id: str = Query(...),
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
    session: AsyncSession = Depends(get_session),
):
    ensure_org_access(current_user, organization_id)
    service = persistence_service_factory()
    recipes = await service.list_drafts(
        organization_id=organization_id,
        session=session,
    )
    return [customer_recipe_draft_to_response(recipe) for recipe in recipes]


@router.patch(
    "/customer-demo/recipes/drafts/{recipe_record_id}",
    response_model=CustomerDemoRecipeDraftResponse,
)
async def update_customer_demo_recipe_draft(
    recipe_record_id: str,
    update_request: CustomerDemoRecipeDraftUpdateRequest,
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
    session: AsyncSession = Depends(get_session),
):
    ensure_org_access(current_user, update_request.organization_id)
    service = persistence_service_factory()
    try:
        recipe = await service.update_draft_metadata(
            organization_id=update_request.organization_id,
            recipe_record_id=recipe_record_id,
            customer_key=update_request.customer_key,
            display_name=update_request.display_name,
            status=update_request.status,
            metadata=update_request.metadata,
            updated_by_user_id=getattr(current_user, "id", None) if current_user else None,
            session=session,
        )
        if recipe is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Customer demo recipe draft not found.",
            )
        await session.commit()
    except ValueError as exc:
        with contextlib.suppress(Exception):
            await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc

    return customer_recipe_draft_to_response(recipe)


@router.post(
    "/customer-demo/recipes/drafts/{recipe_record_id}/versions",
    response_model=CustomerDemoRecipeVersionResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_customer_demo_recipe_version(
    recipe_record_id: str,
    create_request: CustomerDemoRecipeVersionCreateRequest,
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
    session: AsyncSession = Depends(get_session),
):
    ensure_org_access(current_user, create_request.organization_id)
    service = persistence_service_factory()
    try:
        version = await service.create_version(
            organization_id=create_request.organization_id,
            recipe_record_id=recipe_record_id,
            recipe=create_request.recipe,
            metadata=create_request.metadata,
            source=create_request.source,
            change_summary=create_request.change_summary,
            created_by_user_id=getattr(current_user, "id", None) if current_user else None,
            session=session,
        )
        if version is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Customer demo recipe draft not found.",
            )
        await session.commit()
    except ValueError as exc:
        with contextlib.suppress(Exception):
            await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc

    return customer_recipe_version_to_response(version)


@router.get(
    "/customer-demo/recipes/drafts/{recipe_record_id}/versions",
    response_model=list[CustomerDemoRecipeVersionResponse],
)
async def list_customer_demo_recipe_versions(
    recipe_record_id: str,
    organization_id: str = Query(...),
    current_user: UserResponse | None = Depends(get_daytona_demo_user),
    session: AsyncSession = Depends(get_session),
):
    ensure_org_access(current_user, organization_id)
    service = persistence_service_factory()
    versions = await service.list_versions(
        organization_id=organization_id,
        recipe_record_id=recipe_record_id,
        session=session,
    )
    return [customer_recipe_version_to_response(version) for version in versions]
