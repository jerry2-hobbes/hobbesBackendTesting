"""
Context Pack API router with JWT authentication.
"""

import logging
from typing import List
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from auth.dependencies import get_current_user
from auth.session_dependency import get_session
from auth.schemas import UserResponse
from db.models.context_pack import ContextPack
from db.repositories.context_pack_repository import ContextPackRepository
from db.repositories.organization_member_repository import OrganizationMemberRepository

from .context_pack_schemas import (
    ContextPackCreate,
    ContextPackUpdate,
    ContextPackResponse,
    ContextPackPublicResponse,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/organizations", tags=["Context Packs"])


async def _verify_org_membership(
    org_id: str,
    current_user: UserResponse,
    session: AsyncSession,
) -> UUID:
    """Validate org_id format and verify user membership. Returns org UUID."""
    try:
        org_uuid = UUID(org_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid organization ID format",
        )
    repo = OrganizationMemberRepository(session)
    is_member = await repo.is_user_organization_member(
        user_id=str(current_user.id),
        organization_id=str(org_uuid),
    )
    if not is_member:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not a member of this organization",
        )
    return org_uuid


# ── Public endpoint (widget) ────────────────────────────────────────────────

@router.get(
    "/{org_id}/context-packs/{pack_id}/public",
    response_model=ContextPackPublicResponse,
)
async def get_context_pack_public(
    org_id: str,
    pack_id: str,
    session: AsyncSession = Depends(get_session),
):
    """
    PUBLIC ENDPOINT – No authentication required.
    Return the non-sensitive fields of an active context pack for the widget.
    """
    try:
        org_uuid = UUID(org_id)
        pack_uuid = UUID(pack_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid ID format",
        )

    repo = ContextPackRepository(session)
    pack = await repo.get_by_id_and_org(pack_uuid, org_uuid)

    if not pack or not pack.is_active:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Context pack not found",
        )

    return ContextPackPublicResponse(
        context_text=pack.context_text,
        prefill_name=pack.prefill_name,
        prefill_email=pack.prefill_email,
        prefill_phone=pack.prefill_phone,
    )


# ── Authenticated CRUD ──────────────────────────────────────────────────────

@router.get(
    "/{org_id}/context-packs",
    response_model=List[ContextPackResponse],
)
async def list_context_packs(
    org_id: str,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """List all context packs for an organization."""
    org_uuid = await _verify_org_membership(org_id, current_user, session)
    repo = ContextPackRepository(session)
    packs = await repo.list_by_organization(org_uuid)
    return packs


@router.get(
    "/{org_id}/context-packs/{pack_id}",
    response_model=ContextPackResponse,
)
async def get_context_pack(
    org_id: str,
    pack_id: str,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """Get a single context pack by ID."""
    org_uuid = await _verify_org_membership(org_id, current_user, session)

    try:
        pack_uuid = UUID(pack_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid context pack ID format",
        )

    repo = ContextPackRepository(session)
    pack = await repo.get_by_id_and_org(pack_uuid, org_uuid)
    if not pack:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Context pack not found",
        )
    return pack


@router.post(
    "/{org_id}/context-packs",
    response_model=ContextPackResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_context_pack(
    org_id: str,
    request: ContextPackCreate,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """Create a new context pack."""
    org_uuid = await _verify_org_membership(org_id, current_user, session)

    repo = ContextPackRepository(session)
    pack = ContextPack(
        organization_id=org_uuid,
        name=request.name,
        context_text=request.context_text,
        prefill_name=request.prefill_name,
        prefill_email=request.prefill_email,
        prefill_phone=request.prefill_phone,
        is_active=request.is_active,
    )
    pack = await repo.create(pack)
    await session.commit()
    await session.refresh(pack)
    return pack


@router.put(
    "/{org_id}/context-packs/{pack_id}",
    response_model=ContextPackResponse,
)
async def update_context_pack(
    org_id: str,
    pack_id: str,
    request: ContextPackUpdate,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """Update an existing context pack."""
    org_uuid = await _verify_org_membership(org_id, current_user, session)

    try:
        pack_uuid = UUID(pack_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid context pack ID format",
        )

    repo = ContextPackRepository(session)
    pack = await repo.get_by_id_and_org(pack_uuid, org_uuid)
    if not pack:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Context pack not found",
        )

    update_data = request.model_dump(exclude_unset=True)
    # Reject null for non-nullable columns
    if update_data.get("name") is None and "name" in update_data:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="name cannot be null",
        )
    if update_data.get("is_active") is None and "is_active" in update_data:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="is_active cannot be null",
        )
    for field, value in update_data.items():
        setattr(pack, field, value)

    await session.commit()
    await session.refresh(pack)
    return pack


@router.delete(
    "/{org_id}/context-packs/{pack_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_context_pack(
    org_id: str,
    pack_id: str,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """Delete a context pack."""
    org_uuid = await _verify_org_membership(org_id, current_user, session)

    try:
        pack_uuid = UUID(pack_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid context pack ID format",
        )

    repo = ContextPackRepository(session)
    pack = await repo.get_by_id_and_org(pack_uuid, org_uuid)
    if not pack:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Context pack not found",
        )

    await repo.delete(pack)
    await session.commit()
