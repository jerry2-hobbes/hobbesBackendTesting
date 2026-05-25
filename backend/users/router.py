"""
User management API router with JWT authentication.
"""

from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Query
from sqlalchemy.ext.asyncio import AsyncSession
from datetime import datetime
from typing import Optional
from auth.dependencies import get_current_user
from auth.session_dependency import get_session
from .schemas import UserResponse
from .services import UserService
from .schemas import (
    UserDocumentUpdateRequest, PasswordChangeRequest,
    PasswordChangeResponse, ProfilePictureUploadResponse, UserDeleteResponse,
    UserOrganizationsResponse, UserRoleResponse, MembershipStatusResponse
)

router = APIRouter(prefix="/api/users", tags=["Users"])

@router.get("/me", response_model=UserResponse)
async def get_current_user_profile(
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session)
):
    """Get current user's profile data."""
    user_service = UserService(session)
    user_data = await user_service.get_user_data(str(current_user.id))
    
    if not user_data:
        raise HTTPException(status_code=404, detail="User not found")
    
    return user_data


@router.put("/me", response_model=UserResponse)
async def update_current_user_profile(
    request: UserDocumentUpdateRequest,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session)
):
    """Update current user's profile data."""
    user_service = UserService(session)
    updated_user = await user_service.update_user_document(str(current_user.id), request)
    
    if not updated_user:
        raise HTTPException(status_code=404, detail="User not found")
    
    return updated_user


@router.post("/me/change-password", response_model=PasswordChangeResponse)
async def change_password(
    request: PasswordChangeRequest,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session)
):
    """Change current user's password."""
    user_service = UserService(session)
    
    try:
        result = await user_service.change_password(str(current_user.id), request)
        return result
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/me/upload-profile-picture", response_model=ProfilePictureUploadResponse)
async def upload_profile_picture(
    file: UploadFile = File(...),
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session)
):
    """Upload current user's profile picture."""
    # Validate file type
    if not file.content_type or not file.content_type.startswith("image/"):
        raise HTTPException(status_code=400, detail="File must be an image")
    
    # Validate file size (5MB limit)
    max_size = 5 * 1024 * 1024  # 5MB
    if file.size and file.size > max_size:
        raise HTTPException(status_code=400, detail="File too large. Maximum size is 5MB")
    
    user_service = UserService(session)
    
    try:
        result = await user_service.upload_profile_picture(str(current_user.id), file)
        return result
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.delete("/me", response_model=UserDeleteResponse)
async def delete_current_user(
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session)
):
    """Delete current user's account."""
    user_service = UserService(session)
    
    try:
        result = await user_service.delete_user_data(str(current_user.id))
        return result
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# Admin endpoints (optional - for user management by admins)
@router.get("/{user_id}", response_model=UserResponse)
async def get_user_by_id(
    user_id: str,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session)
):
    """Get user by ID (admin only)."""
    # TODO: Add admin role check
    user_service = UserService(session)
    user_data = await user_service.get_user_by_id(user_id)
    
    if not user_data:
        raise HTTPException(status_code=404, detail="User not found")
    
    return user_data


@router.get("/email/{email}", response_model=UserResponse)
async def get_user_by_email(
    email: str,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session)
):
    """Get user by email (admin only)."""
    # TODO: Add admin role check
    user_service = UserService(session)
    user_data = await user_service.get_user_by_email(email)
    
    if not user_data:
        raise HTTPException(status_code=404, detail="User not found")
    
    return user_data


# Organization membership endpoints
@router.get("/me/organizations", response_model=UserOrganizationsResponse)
async def get_user_organizations(
    limit: int = Query(50, description="Maximum number of organizations to return"),
    offset: int = Query(0, description="Number of organizations to skip"),
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session)
):
    """Get current user's organization memberships."""
    user_service = UserService(session)
    
    try:
        result = await user_service.get_user_organizations(str(current_user.id), limit, offset)
        return result
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/me/organizations/{organization_id}/role", response_model=UserRoleResponse)
async def get_user_role_in_organization(
    organization_id: str,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session)
):
    """Get current user's role in a specific organization."""
    user_service = UserService(session)
    
    try:
        result = await user_service.get_user_role_in_organization(str(current_user.id), organization_id)
        return result
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/me/organizations/{organization_id}/membership", response_model=MembershipStatusResponse)
async def check_membership_status(
    organization_id: str,
    current_user: UserResponse = Depends(get_current_user),
    session: AsyncSession = Depends(get_session)
):
    """Check if current user is a member of the organization."""
    user_service = UserService(session)
    
    try:
        result = await user_service.check_membership_status(str(current_user.id), organization_id)
        return result
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
